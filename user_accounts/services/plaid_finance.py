from __future__ import annotations

import base64
import hashlib
import os
from datetime import date
from decimal import Decimal

import requests
from cryptography.fernet import Fernet
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from user_accounts.models.personal_finance import (
    FinanceAccount,
    FinanceConnection,
    FinanceLiability,
    FinanceTransaction,
)
from user_accounts.services.finance_payments import record_provider_payment_snapshot


def _fernet() -> Fernet:
    raw = os.getenv("FINANCE_TOKEN_ENCRYPTION_KEY") or settings.SECRET_KEY
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_token(value: str) -> str:
    return _fernet().decrypt(value.encode("utf-8")).decode("utf-8")


def plaid_base_url() -> str:
    env = (os.getenv("PLAID_ENV") or "sandbox").lower()
    if env == "production":
        return "https://production.plaid.com"
    if env == "development":
        return "https://development.plaid.com"
    return "https://sandbox.plaid.com"


def plaid_is_configured() -> bool:
    return bool((os.getenv("PLAID_CLIENT_ID") or "").strip() and (os.getenv("PLAID_SECRET") or "").strip())


def _credentials() -> dict:
    client_id = os.getenv("PLAID_CLIENT_ID", "")
    secret = os.getenv("PLAID_SECRET", "")
    if not client_id or not secret:
        raise RuntimeError("Bank connection is not configured yet. Use Add manually or Import debt list for now.")
    return {"client_id": client_id, "secret": secret}


def plaid_post(path: str, payload: dict) -> dict:
    data = {**_credentials(), **payload}
    response = requests.post(f"{plaid_base_url()}{path}", json=data, timeout=30)
    response.raise_for_status()
    return response.json()


def create_link_token(user) -> dict:
    products = ["transactions", "liabilities"]
    return plaid_post(
        "/link/token/create",
        {
            "user": {"client_user_id": str(user.id)},
            "client_name": "SyncWorks",
            "products": products,
            "country_codes": ["US"],
            "language": "en",
            "webhook": os.getenv("PLAID_WEBHOOK_URL", "") or None,
        },
    )


def exchange_public_token(user, public_token: str, institution: dict | None = None) -> FinanceConnection:
    result = plaid_post("/item/public_token/exchange", {"public_token": public_token})
    access_token = result["access_token"]
    item_id = result["item_id"]
    institution = institution or {}
    connection, _ = FinanceConnection.objects.update_or_create(
        user=user,
        provider=FinanceConnection.Provider.PLAID,
        provider_item_id=item_id,
        defaults={
            "institution_id": institution.get("institution_id", ""),
            "institution_name": institution.get("name", ""),
            "encrypted_access_token": encrypt_token(access_token),
            "status": FinanceConnection.Status.ACTIVE,
            "last_error": "",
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
                "currency": balances.get("iso_currency_code") or "USD",
                "current_balance": _decimal(balances.get("current")),
                "available_balance": _decimal(balances.get("available")),
                "credit_limit": _decimal(balances.get("limit")),
                "is_manual": False,
                "metadata": {"type": item.get("type"), "subtype": item.get("subtype")},
            },
        )
        result[item.get("account_id", "")] = obj
    return result


def sync_transactions(connection: FinanceConnection) -> None:
    token = decrypt_token(connection.encrypted_access_token)
    cursor = connection.cursor or None
    has_more = True
    while has_more:
        payload = {"access_token": token, "count": 500}
        if cursor:
            payload["cursor"] = cursor
        result = plaid_post("/transactions/sync", payload)
        accounts = _upsert_accounts(connection, result.get("accounts") or [])
        for tx in result.get("added") or []:
            if not tx.get("transaction_id"):
                continue
            account = accounts.get(tx.get("account_id")) or FinanceAccount.objects.filter(
                user=connection.user, connection=connection, provider_account_id=tx.get("account_id", "")
            ).first()
            if not account:
                continue
            amount = _decimal(tx.get("amount")) or Decimal("0")
            category = tx.get("personal_finance_category") or {}
            if FinanceTransaction.objects.filter(user=connection.user, provider_transaction_id=tx["transaction_id"]).exclude(account__connection=connection).exists():
                continue
            FinanceTransaction.objects.update_or_create(
                user=connection.user,
                provider_transaction_id=tx.get("transaction_id", ""),
                defaults={
                    "account": account,
                    "merchant_name": tx.get("merchant_name") or "",
                    "description": tx.get("name") or "",
                    "amount": amount,
                    "date": _date(tx.get("date")) or timezone.localdate(),
                    "pending": bool(tx.get("pending")),
                    "category_primary": category.get("primary") or "",
                    "category_detailed": category.get("detailed") or "",
                    "is_income": amount < 0,
                    "metadata": {"payment_channel": tx.get("payment_channel")},
                },
            )
        for tx in result.get("modified") or []:
            if not tx.get("transaction_id"):
                continue
            FinanceTransaction.objects.filter(
                user=connection.user, account__connection=connection, provider_transaction_id=tx.get("transaction_id", "")
            ).update(
                merchant_name=tx.get("merchant_name") or "",
                description=tx.get("name") or "",
                amount=_decimal(tx.get("amount")) or Decimal("0"),
                pending=bool(tx.get("pending")),
            )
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
    if not plaid_is_configured() or connection.provider != FinanceConnection.Provider.PLAID or not connection.encrypted_access_token or connection.status == FinanceConnection.Status.DISCONNECTED:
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
