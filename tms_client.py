from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import threading
import time
from typing import Any, Iterator

import httpx

from app.config import get_settings

logger = logging.getLogger("dellivery.tms")

_PINCODE_6_RE = re.compile(r"^[1-9]\d{5}$")


class TokenBucketRateLimiter:
    """Thread-safe token bucket limiter capping requests to e.g. 30 req/min."""

    def __init__(self, rate_per_min: int = 30) -> None:
        self.capacity = max(1, rate_per_min)
        self.tokens = float(self.capacity)
        self.refill_per_sec = self.capacity / 60.0
        self.last_refill = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self.last_refill
                self.last_refill = now
                self.tokens = min(float(self.capacity), self.tokens + elapsed * self.refill_per_sec)
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_sec = (1.0 - self.tokens) / self.refill_per_sec
            time.sleep(min(wait_sec, 1.0))


class TMSError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def make_idempotency_key(awb: str, ndr_id: str | None, action: str, payload: dict[str, Any]) -> str:
    """Deterministic Idempotency-Key so retries after dropped responses never double-book."""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(f"{awb}|{ndr_id or ''}|{action}|{canonical}".encode("utf-8")).hexdigest()[:20]
    return f"ndr-{awb}-{action}-{digest}"


def _parse_retry_after(header_val: str | None) -> float | None:
    if not header_val:
        return None
    try:
        return max(0.2, min(60.0, float(header_val.strip())))
    except ValueError:
        return None


class TMSClient:
    """
    Resilient client matched exactly to the Dellivery TMS Sandbox API:
    - Auth: Authorization: Bearer <key>
    - Rate limit: 30 req/min token bucket + respects 429 Retry-After header
    - Retries: exponential backoff with jitter on 5xx, timeouts, and dropped responses
    - Pagination: GET /v1/ndr?status=open&page=1&per_page=50 (next_page null at end)
    - Idempotency-Key header on all mutation writes
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        rate_limit_per_min: int | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        cfg = get_settings()
        self.base_url = (base_url or cfg.tms_base_url).rstrip("/")
        self.api_key = api_key if api_key is not None else cfg.tms_api_key
        self.timeout = timeout if timeout is not None else cfg.tms_timeout_seconds
        self.max_retries = max_retries if max_retries is not None else cfg.tms_max_retries
        self.limiter = TokenBucketRateLimiter(rate_limit_per_min or cfg.tms_rate_limit_per_min)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _headers(self, api_key: str | None = None, idempotency_key: str | None = None) -> dict[str, str]:
        key = api_key or self.api_key
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        api_key: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.acquire()
            try:
                resp = self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=self._headers(api_key=api_key, idempotency_key=idempotency_key),
                )
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_exc = TMSError(
                        f"TMS {method} {path} returned {resp.status_code}",
                        status_code=resp.status_code,
                        body=resp.text[:300],
                    )
                    if attempt < self.max_retries:
                        if resp.status_code == 429:
                            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                            backoff = retry_after if retry_after is not None else 2.5
                        else:
                            backoff = (0.35 * (2**attempt)) + random.uniform(0.05, 0.25)
                        logger.warning(
                            "TMS transient %s on %s %s (attempt %d/%d), retrying in %.2fs",
                            resp.status_code,
                            method,
                            path,
                            attempt + 1,
                            self.max_retries + 1,
                            backoff,
                        )
                        time.sleep(backoff)
                        continue
                    raise last_exc
                if resp.status_code >= 400:
                    raise TMSError(
                        f"TMS {method} {path} failed with {resp.status_code}",
                        status_code=resp.status_code,
                        body=resp.text[:300],
                    )
                if not resp.text:
                    return {}
                return resp.json()
            except (httpx.TimeoutException, httpx.TransportError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    backoff = (0.35 * (2**attempt)) + random.uniform(0.05, 0.25)
                    logger.warning(
                        "TMS transport/dropped-response error on %s %s (attempt %d/%d, idem=%s), retrying in %.2fs",
                        method,
                        path,
                        attempt + 1,
                        self.max_retries + 1,
                        bool(idempotency_key),
                        backoff,
                    )
                    time.sleep(backoff)
                    continue
                raise TMSError(f"TMS request exhausted retries: {exc}") from exc
        raise TMSError(f"TMS request failed: {last_exc}")

    # --- Sandbox & webhook helpers ---

    def create_sandbox_tenant(self, name: str = "dellivery-ndr-rescue") -> dict[str, Any]:
        return self._request("POST", "/v1/sandbox/tenants", json_body={"name": name})

    def create_sandbox_ndr(
        self,
        reason_code: str,
        language: str = "en",
        customer_name: str = "Test Customer",
        *,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/sandbox/ndr",
            api_key=api_key,
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
        )

    def register_webhook(self, url: str, *, api_key: str | None = None) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/webhooks",
            api_key=api_key,
            json_body={"url": url},
        )

    # --- Read endpoints ---

    def get_ndr_page(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        api_key: str | None = None,
    ) -> dict[str, Any]:
        data = self._request(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": status, "page": page, "per_page": per_page},
        )
        if isinstance(data, list):
            return {"items": data, "next_page": page + 1 if len(data) == per_page else None, "page": page}
        items = data.get("items") or data.get("data") or data.get("ndrs") or []
        next_page = data.get("next_page")
        return {"items": items, "next_page": next_page, "page": page}

    def iter_ndrs(
        self,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: int = 40,
        api_key: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        page: int | None = 1
        seen_pages = 0
        while page is not None and seen_pages < max_pages:
            res = self.get_ndr_page(status=status, page=page, per_page=per_page, api_key=api_key)
            items = res["items"]
            if not items:
                break
            yield from items
            page = res["next_page"]
            seen_pages += 1

    def get_shipment(self, awb: str, *, api_key: str | None = None) -> dict[str, Any]:
        return self._request("GET", f"/v1/shipments/{awb}", api_key=api_key)

    def get_ndr_by_awb(self, awb: str, *, api_key: str | None = None) -> dict[str, Any]:
        """Fetch NDR for an AWB via GET /v1/ndr?awb=<awb>, enriching from GET /v1/shipments/{awb} if needed."""
        ndr_data = self._request("GET", "/v1/ndr", api_key=api_key, params={"awb": awb})
        item: dict[str, Any] | None = None
        if isinstance(ndr_data, list):
            item = next((x for x in ndr_data if x.get("awb") == awb), ndr_data[0] if ndr_data else None)
        elif isinstance(ndr_data, dict):
            items = ndr_data.get("items") or ndr_data.get("data") or ndr_data.get("ndrs")
            if isinstance(items, list) and items:
                item = next((x for x in items if x.get("awb") == awb), items[0])
            elif ndr_data.get("awb") or ndr_data.get("reason_code"):
                item = ndr_data

        if item:
            return item

        # Fallback: direct shipment lookup
        ship = self.get_shipment(awb, api_key=api_key)
        if isinstance(ship, dict):
            if isinstance(ship.get("ndr"), dict):
                merged = dict(ship)
                merged.update(ship["ndr"])
                return merged
            return ship
        raise TMSError(f"NDR not found for AWB {awb}", status_code=404)

    def check_pincode(self, pincode: str, *, api_key: str | None = None) -> tuple[bool, str]:
        """Validate 6-digit Indian pincode format and GET /v1/pincodes/{pincode} serviceability."""
        pin = (pincode or "").strip()
        if not _PINCODE_6_RE.match(pin):
            return False, "invalid_format"
        try:
            res = self._request("GET", f"/v1/pincodes/{pin}", api_key=api_key)
            if isinstance(res, dict):
                if "serviceable" in res:
                    return bool(res["serviceable"]), "tms_checked" if res["serviceable"] else "unserviceable"
                if "valid" in res:
                    return bool(res["valid"]), "tms_checked" if res["valid"] else "unserviceable"
            return True, "tms_checked"
        except TMSError as exc:
            if exc.status_code == 404:
                return False, "unserviceable"
            logger.warning("Pincode check unavailable for %s (%s); accepting format", pin, exc)
            return True, "format_only"

    # --- Mutation endpoints (always Idempotency-Key protected) ---

    def schedule_reattempt(
        self,
        awb: str,
        ndr_id: str | None,
        date_str: str,
        slot: str,
        note: str = "Scheduled via NDR rescue WhatsApp agent",
        *,
        api_key: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {"date": date_str, "slot": slot, "note": note}
        idem_key = make_idempotency_key(awb, ndr_id, "reattempt", payload)
        resp = self._request(
            "POST",
            f"/v1/shipments/{awb}/reattempt",
            api_key=api_key,
            json_body=payload,
            idempotency_key=idem_key,
        )
        return idem_key, resp if isinstance(resp, dict) else {"result": resp}

    def update_address(
        self,
        awb: str,
        ndr_id: str | None,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        *,
        api_key: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        idem_key = make_idempotency_key(awb, ndr_id, "address_update", payload)
        resp = self._request(
            "POST",
            f"/v1/shipments/{awb}/address",
            api_key=api_key,
            json_body=payload,
            idempotency_key=idem_key,
        )
        return idem_key, resp if isinstance(resp, dict) else {"result": resp}

    def switch_to_prepaid(
        self,
        awb: str,
        ndr_id: str | None,
        *,
        api_key: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {"mode": "prepaid"}
        idem_key = make_idempotency_key(awb, ndr_id, "payment-mode", payload)
        resp = self._request(
            "POST",
            f"/v1/shipments/{awb}/payment-mode",
            api_key=api_key,
            json_body=payload,
            idempotency_key=idem_key,
        )
        return idem_key, resp if isinstance(resp, dict) else {"result": resp}

    def confirm_rto(
        self,
        awb: str,
        ndr_id: str | None,
        reason: str = "customer_confirmed_rto",
        *,
        api_key: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload = {"reason": reason}
        idem_key = make_idempotency_key(awb, ndr_id, "rto", payload)
        resp = self._request(
            "POST",
            f"/v1/shipments/{awb}/rto",
            api_key=api_key,
            json_body=payload,
            idempotency_key=idem_key,
        )
        return idem_key, resp if isinstance(resp, dict) else {"result": resp}

    def register_opt_out(
        self,
        awb: str,
        phone: str | None = None,
        *,
        api_key: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        payload: dict[str, Any] = {}
        idem_key = make_idempotency_key(awb, None, "opt-out", {"awb": awb})
        resp = self._request(
            "POST",
            f"/v1/shipments/{awb}/opt-out",
            api_key=api_key,
            json_body=payload,
            idempotency_key=idem_key,
        )
        return idem_key, resp if isinstance(resp, dict) else {"result": resp}
