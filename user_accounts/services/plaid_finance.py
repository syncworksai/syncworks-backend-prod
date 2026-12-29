from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import date
from decimal import Decimal

import requests
from cryptography.fernet import Fernet
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone

from user_accounts.models.personal_finance import (
    FinanceAccount,
    FinanceConnection,
    FinanceLiability,
    FinanceTransaction,
)
from user_accounts.services.finance_payments import record_provider_payment_snapshot
from user_accounts.services.finance_spending import classify_flow


def _fernet() -> Fernet:
    raw = os.getenv("FINANCE_TOKEN_ENCRYPTION_KEY") or settings.SECRET_KEY
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_token(value: str) -> str:
    return _fernet().decrypt(value.encode("utf-8")).decode("utf-8")


# Deliberately sandbox-only until real pricing, account eligibility, production
# access, and OAuth/Link receipts are verified. Never infer environment from keys.
_LINK_SALT = "finance-plaid-sandbox-consent-v1"
_ALLOWED_PATHS = frozenset({
    "/link/token/create", "/link/token/get", "/item/public_token/exchange",
    "/transactions/sync", "/liabilities/get", "/item/remove",
})


def plaid_base_url() -> str:
    if (os.getenv("PLAID_ENV") or "").strip().lower() != "sandbox":
        raise FinanceConnectionUnavailable("Only the explicitly enabled sandbox is supported.")
    return "https://sandbox.plaid.com"


def plaid_is_configured(user=None) -> bool:
    # Isolated DB and synthetic user allowlist are intentional extra barriers.
    allowed = {part.strip() for part in os.getenv("FINANCE_PLAID_SANDBOX_USER_IDS", "").split(",") if part.strip()}
    database_name = os.getenv("FINANCE_PLAID_SANDBOX_DATABASE_NAME", "").strip()
    return bool(
        os.getenv("FINANCE_PLAID_SANDBOX_ENABLED", "").strip().lower() == "true"
        and (os.getenv("PLAID_ENV") or "").strip().lower() == "sandbox"
        and database_name and str(settings.DATABASES["default"]["NAME"]) == database_name
        and (os.getenv("FINANCE_TOKEN_ENCRYPTION_KEY") or "").strip()
        and (os.getenv("PLAID_CLIENT_ID") or "").strip()
        and (os.getenv("PLAID_SECRET") or "").strip()
        and allowed and (user is None or str(user.pk) in allowed)
    )


def _credentials() -> dict:
    if not plaid_is_configured():
        raise FinanceConnectionUnavailable("Bank connection is not configured for isolated sandbox testing.")
    return {"client_id": os.environ["PLAID_CLIENT_ID"], "secret": os.environ["PLAID_SECRET"]}


def plaid_post(path: str, payload: dict) -> dict:
    if path not in _ALLOWED_PATHS:
        raise FinanceConnectionUnavailable("Unsupported bank connection operation.")
    supplied_access = payload.get("access_token")
    if supplied_access is not None and (not isinstance(supplied_access, str) or not supplied_access.startswith("access-sandbox-")):
        raise FinanceConnectionUnavailable("Only verified sandbox access tokens are permitted.")
    data = {**payload, **_credentials()}
    response = requests.post(f"{plaid_base_url()}{path}", json=data, timeout=30, allow_redirects=False)
    response.raise_for_status()
    if not 200 <= response.status_code < 300:
        raise FinanceConnectionUnavailable("Bank connection response was not verified.")
    return response.json()


def create_link_token(user) -> dict:
    if not plaid_is_configured(user):
        raise FinanceConnectionUnavailable("Isolated sandbox connection is unavailable.")
    result = plaid_post("/link/token/create", {
        "user": {"client_user_id": str(user.pk)},
        "client_name": "SyncWorks Sandbox",
        "products": ["transactions"],
        "transactions": {"days_requested": 90},
        "country_codes": ["US"],
        "language": "en",
    })
    token = result.get("link_token")
    if not isinstance(token, str) or not token.startswith("link-sandbox-") or len(token) > 512:
        raise FinanceConnectionUnavailable("Sandbox Link token was not verified.")
    # The Link token is temporary and is already provided to this browser.
    # A signed owner-bound intent avoids storing it in a separate live table.
    intent = signing.dumps({"owner": str(user.pk), "link_token": token}, salt=_LINK_SALT)
    return {"link_token": token, "consent_intent": intent, "environment": "sandbox", "read_only": True}


def _verified_item(user, public_token: str, consent_intent: str) -> dict:
    if not plaid_is_configured(user):
        raise FinanceConnectionUnavailable("Isolated sandbox connection is unavailable.")
    if not isinstance(public_token, str) or len(public_token) > 512 or not public_token.startswith("public-sandbox-"):
        raise FinanceConnectionUnavailable("Sandbox public token was not verified.")
    if not isinstance(consent_intent, str) or len(consent_intent) > 4096:
        raise FinanceConnectionUnavailable("Link consent is missing.")
    intent = signing.loads(consent_intent, salt=_LINK_SALT, max_age=1800)
    if not isinstance(intent, dict) or intent.get("owner") != str(user.pk):
        raise FinanceConnectionUnavailable("Link consent belongs to a different account.")
    link_token = intent.get("link_token")
    if not isinstance(link_token, str) or not link_token.startswith("link-sandbox-"):
        raise FinanceConnectionUnavailable("Link consent is not sandbox.")
    receipt = plaid_post("/link/token/get", {"link_token": link_token})
    if receipt.get("link_token") != link_token or (receipt.get("metadata") or {}).get("initial_products") != ["transactions"]:
        raise FinanceConnectionUnavailable("Read-only Link receipt did not match consent.")
    # Plaid may require Link events enablement for embedded Link. Fail closed
    # instead of accepting a browser-supplied token without provider proof.
    matches = []
    for session in receipt.get("link_sessions") or []:
        if not session.get("finished_at"):
            continue
        for item in (session.get("results") or {}).get("item_add_results") or []:
            value = item.get("public_token")
            if isinstance(value, str) and hmac.compare_digest(value, public_token):
                matches.append(item)
    if len(matches) != 1:
        raise FinanceConnectionUnavailable("Completed Link receipt was not uniquely verified.")
    return matches[0]


def exchange_public_token(user, public_token: str, institution: dict | None = None, *, consent_intent: str = "") -> FinanceConnection:
    # Never trust browser institution metadata. Use only provider receipt.
    item = _verified_item(user, public_token, consent_intent)
    institution = item.get("institution") or {}
    result = plaid_post("/item/public_token/exchange", {"public_token": public_token})
    access_token = result["access_token"]
    item_id = result["item_id"]
    if not isinstance(access_token, str) or not access_token.startswith("access-sandbox-") or not item_id:
        raise FinanceConnectionUnavailable("Sandbox access was not verified.")
    if FinanceConnection.objects.filter(provider=FinanceConnection.Provider.PLAID, provider_item_id=item_id).exclude(user=user).exists():
        raise FinanceConnectionUnavailable("Provider item is already owned by another account.")
    connection, _ = FinanceConnection.objects.update_or_create(
        user=user, provider=FinanceConnection.Provider.PLAID, provider_item_id=item_id,
        defaults={
            "institution_id": str(institution.get("institution_id") or "")[:120],
            "institution_name": str(institution.get("name") or "")[:180],
            "encrypted_access_token": encrypt_token(access_token),
            "status": FinanceConnection.Status.ACTIVE,
            "last_error": "",
            "metadata": {"environment": "sandbox", "provider_products": ["transactions"], "read_only": True},
        },
    )
    return sync_connection(connection)


def _account_kind(account: dict) -> str:
    subtype = (account.get("subtype") or "").lower()
    mapping = {
        "checking": FinanceAccount.Kind.CHECKING,
        "savings": FinanceAccount.Kind.SAVINGS,
        "credit card": FinanceAccount.Kind.CREDIT_CARD,
        "mortgage": FinanceAccount.Kind.MORTGAGE,
        "student": FinanceAccount.Kind.STUDENT_LOAN,
        "auto": FinanceAccount.Kind.AUTO_LOAN,
    }
    return mapping.get(subtype, FinanceAccount.Kind.OTHER)


def _decimal(value):
    if value is None:
        return None
    return Decimal(str(value))


def _date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _upsert_accounts(connection: FinanceConnection, accounts: list[dict]) -> dict[str, FinanceAccount]:
    result = {}
    for item in accounts:
        if not item.get("account_id"):
            continue
        balances = item.get("balances") or {}
        if FinanceAccount.objects.filter(user=connection.user, provider_account_id=item["account_id"]).exclude(connection=connection).exists():
            continue
        obj, _ = FinanceAccount.objects.update_or_create(
            user=connection.user,
            provider_account_id=item.get("account_id", ""),
            defaults={
                "connection": connection,
                "name": item.get("name") or item.get("official_name") or "Connected account",
                "official_name": item.get("official_name") or "",
                "kind": _account_kind(item),
                "mask": item.get("mask") or "",
                "currency": balances.get("iso_currency_code") or balances.get("unofficial_currency_code") or "UNKNOWN",
                "current_balance": _decimal(balances.get("current")),
                "available_balance": _decimal(balances.get("available")),
                "credit_limit": _decimal(balances.get("limit")),
                "is_manual": False,
                "metadata": {"type": item.get("type"), "subtype": item.get("subtype")},
            },
        )
        result[item.get("account_id", "")] = obj
    return result


def _upsert_transaction(connection, accounts, item):
    tx_id = item.get("transaction_id")
    account_id = item.get("account_id")
    if not tx_id or not account_id:
        return
    account = accounts.get(account_id) or FinanceAccount.objects.filter(
        user=connection.user, connection=connection, provider_account_id=account_id,
    ).first()
    if not account or FinanceTransaction.objects.filter(user=connection.user, provider_transaction_id=tx_id).exclude(account__connection=connection).exists():
        return
    amount = _decimal(item.get("amount"))
    tx_date = _date(item.get("date"))
    if amount is None or not amount.is_finite() or not tx_date:
        raise FinanceConnectionUnavailable("Invalid transaction amount or date.")
    category = item.get("personal_finance_category") or {}
    primary, detail = category.get("primary") or "", category.get("detailed") or ""
    flow = classify_flow(amount, primary, detail)
    currency = item.get("iso_currency_code") or item.get("unofficial_currency_code") or None
    FinanceTransaction.objects.update_or_create(
        user=connection.user, provider_transaction_id=tx_id,
        defaults={
            "account": account, "merchant_name": item.get("merchant_name") or "",
            "description": item.get("name") or "", "amount": amount, "date": tx_date,
            "pending": bool(item.get("pending")), "category_primary": primary,
            "category_detailed": detail, "is_income": flow == "income",
            "is_transfer": flow == "transfer",
            "metadata": {"payment_channel": item.get("payment_channel"), "currency": currency,
                         "pending_transaction_id": item.get("pending_transaction_id")},
        },
    )
    pending_id = item.get("pending_transaction_id")
    if pending_id and pending_id != tx_id and not item.get("pending"):
        FinanceTransaction.objects.filter(
            user=connection.user, account=account, provider_transaction_id=pending_id, pending=True,
        ).delete()


def sync_transactions(connection: FinanceConnection) -> None:
    token = decrypt_token(connection.encrypted_access_token)
    cursor = connection.cursor or None
    has_more = True
    seen = set()
    while has_more:
        if cursor in seen or len(seen) >= 100:
            raise FinanceConnectionUnavailable("Bank sync cursor did not advance.")
        seen.add(cursor)
        payload = {"access_token": token, "count": 500}
        if cursor:
            payload["cursor"] = cursor
        result = plaid_post("/transactions/sync", payload)
        accounts = _upsert_accounts(connection, result.get("accounts") or [])
        for item in (result.get("added") or []) + (result.get("modified") or []):
            _upsert_transaction(connection, accounts, item)
        removed_ids = [x.get("transaction_id") for x in result.get("removed") or [] if x.get("transaction_id")]
        if removed_ids:
            FinanceTransaction.objects.filter(user=connection.user, account__connection=connection, provider_transaction_id__in=removed_ids).delete()
        next_cursor = result.get("next_cursor") or cursor
        has_more = bool(result.get("has_more"))
        if has_more and next_cursor == cursor:
            raise FinanceConnectionUnavailable("Bank sync cursor did not advance.")
        cursor = next_cursor
    connection.cursor = cursor or ""
    connection.save(update_fields=["cursor", "updated_at"])


def sync_liabilities(connection: FinanceConnection) -> None:
    token = decrypt_token(connection.encrypted_access_token)
    result = plaid_post("/liabilities/get", {"access_token": token})
    accounts = _upsert_accounts(connection, result.get("accounts") or [])
    liabilities = result.get("liabilities") or {}

    for card in liabilities.get("credit") or []:
        account = accounts.get(card.get("account_id"))
        if not account:
            continue
        liability, _ = FinanceLiability.objects.update_or_create(
            user=connection.user,
            account=account,
            defaults={
                "name": account.name,
                "kind": FinanceLiability.Kind.CREDIT_CARD,
                "outstanding_balance": account.current_balance,
                "minimum_payment": _decimal(card.get("minimum_payment_amount")),
                "next_payment_amount": _decimal(card.get("minimum_payment_amount")),
                "next_payment_date": _date(card.get("next_payment_due_date")),
                "apr": _decimal(((card.get("aprs") or [{}])[0]).get("apr_percentage")),
                "last_payment_amount": _decimal(card.get("last_payment_amount")),
                "last_payment_date": _date(card.get("last_payment_date")),
                "is_manual": False,
                "metadata": card,
            },
        )
        record_provider_payment_snapshot(
            liability=liability,
            amount=card.get("last_payment_amount"),
            payment_date=_date(card.get("last_payment_date")),
            provider_reference=f"PLAID-CREDIT:{card.get('account_id','')}:{card.get('last_payment_date','')}:{card.get('last_payment_amount','')}",
        )

    for mortgage in liabilities.get("mortgage") or []:
        account = accounts.get(mortgage.get("account_id"))
        if not account:
            continue
        liability, _ = FinanceLiability.objects.update_or_create(
            user=connection.user,
            account=account,
            defaults={
                "name": account.name,
                "kind": FinanceLiability.Kind.MORTGAGE,
                "lender": mortgage.get("loan_type_description") or "",
                "outstanding_balance": account.current_balance,
                "original_principal": _decimal(mortgage.get("origination_principal_amount")),
                "next_payment_amount": _decimal(mortgage.get("next_monthly_payment")),
                "next_payment_date": _date(mortgage.get("next_payment_due_date")),
                "interest_rate": _decimal((mortgage.get("interest_rate") or {}).get("percentage")),
                "origination_date": _date(mortgage.get("origination_date")),
                "maturity_date": _date(mortgage.get("maturity_date")),
                "last_payment_amount": _decimal(mortgage.get("last_payment_amount")),
                "last_payment_date": _date(mortgage.get("last_payment_date")),
                "property_address": ", ".join(filter(None, [
                    (mortgage.get("property_address") or {}).get("street"),
                    (mortgage.get("property_address") or {}).get("city"),
                    (mortgage.get("property_address") or {}).get("region"),
                    (mortgage.get("property_address") or {}).get("postal_code"),
                ])),
                "escrow_balance": _decimal(mortgage.get("escrow_balance")),
                "is_manual": False,
                "metadata": mortgage,
            },
        )
        record_provider_payment_snapshot(
            liability=liability,
            amount=mortgage.get("last_payment_amount"),
            payment_date=_date(mortgage.get("last_payment_date")),
            provider_reference=f"PLAID-MORTGAGE:{mortgage.get('account_id','')}:{mortgage.get('last_payment_date','')}:{mortgage.get('last_payment_amount','')}",
        )

    for student in liabilities.get("student") or []:
        account = accounts.get(student.get("account_id"))
        if not account:
            continue
        liability, _ = FinanceLiability.objects.update_or_create(
            user=connection.user,
            account=account,
            defaults={
                "name": account.name,
                "kind": FinanceLiability.Kind.STUDENT_LOAN,
                "lender": student.get("guarantor") or "",
                "outstanding_balance": account.current_balance,
                "original_principal": _decimal(student.get("origination_principal_amount")),
                "minimum_payment": _decimal(student.get("minimum_payment_amount")),
                "next_payment_amount": _decimal(student.get("minimum_payment_amount")),
                "next_payment_date": _date(student.get("next_payment_due_date")),
                "interest_rate": _decimal(student.get("interest_rate_percentage")),
                "origination_date": _date(student.get("origination_date")),
                "last_payment_amount": _decimal(student.get("last_payment_amount")),
                "last_payment_date": _date(student.get("last_payment_date")),
                "is_manual": False,
                "metadata": student,
            },
        )
        record_provider_payment_snapshot(
            liability=liability,
            amount=student.get("last_payment_amount"),
            payment_date=_date(student.get("last_payment_date")),
            provider_reference=f"PLAID-STUDENT:{student.get('account_id','')}:{student.get('last_payment_date','')}:{student.get('last_payment_amount','')}",
        )


class FinanceConnectionUnavailable(RuntimeError):
    """Connection may not be used for a provider request."""


def _require_link(connection):
    if not plaid_is_configured(connection.user) or connection.provider != FinanceConnection.Provider.PLAID or not connection.encrypted_access_token or connection.status == FinanceConnection.Status.DISCONNECTED:
        raise FinanceConnectionUnavailable("Bank connection is unavailable.")


def sync_connection(connection: FinanceConnection) -> FinanceConnection:
    # Serialize cursor updates for this item, and roll back incomplete imports
    # in a savepoint. Persist the safe error receipt outside that savepoint.
    failure = None
    with transaction.atomic():
        locked = FinanceConnection.objects.select_for_update().get(pk=connection.pk, user_id=connection.user_id)
        _require_link(locked)
        try:
            with transaction.atomic():
                sync_transactions(locked)
                # Transactions-only consent must never request extra products.
                if (locked.metadata or {}).get("provider_products") != ["transactions"]:
                    sync_liabilities(locked)
        except Exception as exc:
            failure = exc
            locked.refresh_from_db()
            locked.status = FinanceConnection.Status.NEEDS_ATTENTION
            locked.last_error = "Bank sync needs attention. Previous verified records were retained."
            locked.save(update_fields=["status", "last_error", "updated_at"])
        else:
            locked.status = FinanceConnection.Status.ACTIVE
            locked.last_error = ""
            locked.last_synced_at = timezone.now()
            locked.save(update_fields=["status", "last_error", "last_synced_at", "updated_at"])
    if failure is not None:
        raise FinanceConnectionUnavailable("Bank sync needs attention. Previous verified records were retained.") from failure
    return locked


def create_reconnect_token(connection: FinanceConnection) -> dict:
    with transaction.atomic():
        locked = FinanceConnection.objects.select_for_update().get(pk=connection.pk, user_id=connection.user_id)
        _require_link(locked)
        # Update mode reuses the existing Item with no new token exchange/product.
        return plaid_post("/link/token/create", {
            "user": {"client_user_id": str(locked.user_id)},
            "client_name": "SyncWorks",
            "access_token": decrypt_token(locked.encrypted_access_token),
            "country_codes": ["US"],
            "language": "en",
        })


def disconnect_connection(connection: FinanceConnection) -> FinanceConnection:
    with transaction.atomic():
        locked = FinanceConnection.objects.select_for_update().get(pk=connection.pk, user_id=connection.user_id)
        if locked.status == FinanceConnection.Status.DISCONNECTED:
            return locked
        _require_link(locked)
        result = plaid_post("/item/remove", {"access_token": decrypt_token(locked.encrypted_access_token)})
        if result.get("removed") is not True:
            raise FinanceConnectionUnavailable("Bank connection removal was not confirmed.")
        locked.status = FinanceConnection.Status.DISCONNECTED
        locked.encrypted_access_token = ""
        locked.cursor = ""
        locked.last_error = ""
        locked.save(update_fields=["status", "encrypted_access_token", "cursor", "last_error", "updated_at"])
        # Imported financial history is retained. Disconnect only stops access.
        return locked
