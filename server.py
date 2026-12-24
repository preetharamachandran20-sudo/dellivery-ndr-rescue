"""
Local faithful mock TMS server matching the exact Dellivery TMS Sandbox API contract:
- Auth: Authorization: Bearer <key>
- 30 req/min rate limit (returns 429 + Retry-After)
- Random HTTP 500s
- Dropped responses AFTER a write succeeded (tests Idempotency-Key dedupe)
- GET /v1/ndr?status=open|closed&page=1&per_page=50 (next_page null at end; ?awb= for one)
- GET /v1/shipments/{awb}
- POST /v1/shipments/{awb}/reattempt, /address, /payment-mode, /rto, /opt-out
- GET /v1/pincodes/{pincode}
- POST /v1/webhooks, POST /v1/sandbox/ndr, POST /v1/sandbox/tenants
"""
from __future__ import annotations

import json
import random
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

mock_app = FastAPI(title="Mock Dellivery TMS Sandbox")

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "ndr_events.jsonl"
_PIN_RE = re.compile(r"^[1-9]\d{5}$")


class MockTMSState:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.by_awb: dict[str, dict[str, Any]] = {}
        self.writes: list[dict[str, Any]] = []
        self.idempotency_cache: dict[str, dict[str, Any]] = {}
        self.opt_outs: set[str] = set()
        self.webhooks: list[str] = []
        self.request_timestamps: dict[str, list[float]] = defaultdict(list)
        self.drop_next_write_after_commit: bool = False
        self.fail_500_rate: float = 0.0
        self.rate_limit_rpm: int = 30
        self.seed_default()

    def seed_default(self) -> None:
        if DATA_PATH.exists():
            with open(DATA_PATH, encoding="utf-8") as f:
                self.events = [json.loads(line) for line in f if line.strip()]
            self.by_awb = {e["awb"]: e for e in self.events}
        else:
            sample = {
                "ndr_id": "NDRMOCK00001",
                "awb": "DLVMOCK100001",
                "brand": "Bewakoof",
                "status": "open",
                "reason_code": "ADDRESS_ISSUE",
                "attempt_no": 1,
                "payment_mode": "COD",
                "cod_amount": 599,
                "customer": {"name": "Asha Nair", "phone": "9876543210", "preferred_language": None},
                "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
                "items": [{"sku": "SKU1", "name": "T-Shirt", "qty": 1}],
            }
            self.events = [sample]
            self.by_awb = {sample["awb"]: sample}


state = MockTMSState()


def _extract_key(authorization: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return "default"


def _check_limits(api_key: str) -> None:
    now = time.monotonic()
    bucket = [t for t in state.request_timestamps[api_key] if now - t < 60.0]
    if len(bucket) >= state.rate_limit_rpm:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded (30/min)",
            headers={"Retry-After": "2"},
        )
    bucket.append(now)
    state.request_timestamps[api_key] = bucket
    if state.fail_500_rate > 0 and random.random() < state.fail_500_rate:
        raise HTTPException(status_code=500, detail="Simulated random TMS 500")


@mock_app.post("/v1/sandbox/tenants")
async def create_tenant(request: Request) -> dict[str, Any]:
    body = await request.json() if await request.body() else {}
    return {"name": body.get("name", "sandbox"), "api_key": "mock_key_demo", "rate_limit_per_min": 30}


@mock_app.post("/v1/sandbox/ndr")
async def create_sandbox_ndr(
    request: Request,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    _check_limits(_extract_key(authorization))
    body = await request.json()
    awb = f"DLVMOCK{uuid.uuid4().hex[:6].upper()}"
    ndr = {
        "ndr_id": f"NDR{uuid.uuid4().hex[:6].upper()}",
        "awb": awb,
        "brand": "Bewakoof",
        "status": "open",
        "reason_code": body.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 699,
        "customer": {
            "name": body.get("customer_name", "Test User"),
            "phone": "9876543210",
            "preferred_language": body.get("language"),
        },
        "address": {"line1": "12 MG Road", "city": "Bengaluru", "pincode": "560038"},
        "items": [{"sku": "SKU1", "name": "Demo Item", "qty": 1}],
    }
    state.events.insert(0, ndr)
    state.by_awb[awb] = ndr
    return ndr


@mock_app.post("/v1/webhooks")
async def register_webhook(
    request: Request,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    _check_limits(_extract_key(authorization))
    body = await request.json()
    url = body.get("url", "")
    state.webhooks.append(url)
    return {"ok": True, "url": url}


@mock_app.get("/v1/ndr")
def list_ndrs(
    status: str = Query("open"),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=50),
    awb: str | None = Query(None),
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    _check_limits(_extract_key(authorization))
    if awb:
        item = state.by_awb.get(awb)
        return {"items": [item] if item else [], "page": 1, "per_page": per_page, "next_page": None}
    filtered = [e for e in state.events if e.get("status", "open") == status] if status else state.events
    start = (page - 1) * per_page
    end = start + per_page
    items = filtered[start:end]
    next_page = page + 1 if end < len(filtered) else None
    return {"items": items, "page": page, "per_page": per_page, "next_page": next_page}


@mock_app.get("/v1/shipments/{awb}")
def get_shipment(awb: str, authorization: str | None = Header(None)) -> dict[str, Any]:
    _check_limits(_extract_key(authorization))
    item = state.by_awb.get(awb)
    if not item:
        raise HTTPException(status_code=404, detail="AWB not found")
    return {
        **item,
        "timeline": [w for w in state.writes if w["awb"] == awb],
    }


@mock_app.get("/v1/pincodes/{pincode}")
def check_pincode(pincode: str, authorization: str | None = Header(None)) -> dict[str, Any]:
    _check_limits(_extract_key(authorization))
    serviceable = bool(_PIN_RE.match(pincode)) and pincode not in {"000000", "999999"}
    return {"pincode": pincode, "serviceable": serviceable}


async def _handle_mutation(
    awb: str,
    action: str,
    request: Request,
    idempotency_key: str | None,
    authorization: str | None,
) -> Any:
    _check_limits(_extract_key(authorization))
    raw_body = await request.body()
    body = json.loads(raw_body) if raw_body else {}
    if idempotency_key and idempotency_key in state.idempotency_cache:
        return state.idempotency_cache[idempotency_key]

    record = {"awb": awb, "action": action, "payload": body, "idempotency_key": idempotency_key}
    state.writes.append(record)
    if action == "opt_out":
        state.opt_outs.add(awb)

    resp = {"ok": True, "awb": awb, "action": action, "write_index": len(state.writes)}
    if idempotency_key:
        state.idempotency_cache[idempotency_key] = resp

    if state.drop_next_write_after_commit:
        state.drop_next_write_after_commit = False
        return JSONResponse(status_code=502, content={"detail": "Simulated lost response after commit"})
    return resp


@mock_app.post("/v1/shipments/{awb}/reattempt")
async def reattempt(
    awb: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    authorization: str | None = Header(None),
) -> Any:
    return await _handle_mutation(awb, "reattempt", request, idempotency_key, authorization)


@mock_app.post("/v1/shipments/{awb}/address")
async def update_address(
    awb: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    authorization: str | None = Header(None),
) -> Any:
    return await _handle_mutation(awb, "address_update", request, idempotency_key, authorization)


@mock_app.post("/v1/shipments/{awb}/payment-mode")
async def payment_mode(
    awb: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    authorization: str | None = Header(None),
) -> Any:
    return await _handle_mutation(awb, "payment_mode", request, idempotency_key, authorization)


@mock_app.post("/v1/shipments/{awb}/rto")
async def rto(
    awb: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    authorization: str | None = Header(None),
) -> Any:
    return await _handle_mutation(awb, "rto", request, idempotency_key, authorization)


@mock_app.post("/v1/shipments/{awb}/opt-out")
async def opt_out(
    awb: str,
    request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    authorization: str | None = Header(None),
) -> Any:
    return await _handle_mutation(awb, "opt_out", request, idempotency_key, authorization)
