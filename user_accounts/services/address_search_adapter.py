"""Fixed-endpoint server adapter; never call without a committed reservation."""
import http.client
import json
import time
from urllib.parse import urlencode
from uuid import UUID

from .address_search_policy import ATTRIBUTION, ATTRIBUTION_URL, normalized_addresses, reviewed_request
from .address_search_quota import LookupUnavailable, reserve

HOST = "api.geoapify.com"
PATH = "/v1/geocode/autocomplete"
MAX_BODY_BYTES = 128 * 1024
HTTP_TIMEOUT = 5


def _parameters(data, key):
    # Explicit user-entered locality only; no saved profile/geolocation/context.
    parts = [data["query"]]
    if data["city"]:
        parts.append(data["city"])
    if data["state"]:
        parts.append(data["state"])
    if data["postal_code"]:
        parts.append(data["postal_code"])
    return {"text": ", ".join(parts), "filter":"countrycode:us", "format":"json",
            "limit":"5", "lang":"en", "apiKey":key}


def _transport(params, deadline):
    """No requests retries/redirects, no URL/header/body logging, no proxies."""
    if time.monotonic() >= deadline:
        raise LookupUnavailable()
    conn = None
    try:
        conn = http.client.HTTPSConnection(HOST, port=443, timeout=HTTP_TIMEOUT)
        conn.set_debuglevel(0)
        if time.monotonic() >= deadline:
            raise LookupUnavailable()
        conn.request("GET", PATH + "?" + urlencode(params), headers={"Accept":"application/json", "Accept-Encoding":"identity", "User-Agent":"SyncWorks address suggestions"})
        response = conn.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
            raise LookupUnavailable()
        if "application/json" not in response.getheader("Content-Type", "").lower():
            raise LookupUnavailable()
        # Bound response bytes and elapsed read time; known delays never retry.
        read_deadline = time.monotonic() + HTTP_TIMEOUT
        body = bytearray()
        while True:
            remaining = read_deadline - time.monotonic()
            if remaining <= 0:
                raise LookupUnavailable()
            if conn.sock is not None:
                conn.sock.settimeout(min(HTTP_TIMEOUT, remaining))
            chunk = response.read1(min(8192, MAX_BODY_BYTES + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                raise LookupUnavailable()
        return json.loads(body)
    except Exception:
        # In particular, never stringify an HTTP exception containing the URI.
        raise LookupUnavailable() from None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def lookup(request, data, *, transport=None):
    clean = reviewed_request(data)
    reservation = reserve(request, UUID(clean["request_id"]))
    if time.monotonic() >= reservation.deadline:
        raise LookupUnavailable()
    # A failed/refused/uncertain transport and every crash leave the durable
    # reservation charged. There is no settlement/refund nor automatic retry.
    try:
        payload = (transport or _transport)(_parameters(clean, reservation.runtime.credential), reservation.deadline)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise LookupUnavailable()
        return {"request_id": clean["request_id"], "results": normalized_addresses(payload),
                "attribution": ATTRIBUTION, "attribution_url": ATTRIBUTION_URL}
    except Exception:
        raise LookupUnavailable() from None
