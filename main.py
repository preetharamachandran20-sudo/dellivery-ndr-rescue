from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app.agent import NDRAgentOrchestrator
from app.config import get_settings, list_brand_configs
from app.db import get_db
from app.tms_client import TMSClient, TMSError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("dellivery.api")

app = FastAPI(
    title="Dellivery NDR Rescue",
    description="Multilingual WhatsApp-style NDR rescue agent with resilient TMS integration and Ops Console.",
    version="1.0.0",
)

# Keep ephemeral in-memory mapping of conversation_id -> tms_api_key for eval hook write-backs
# (NEVER logged or stored in plaintext in SQLite!)
_eval_api_keys: dict[str, str] = {}

STATIC_DIR = Path(__file__).resolve().parent / "static"


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str


class DemoStartRequest(BaseModel):
    awb: str | None = None
    brand: str = "Bewakoof"
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    customer_name: str = "Customer"
    customer_phone: str = "9876543210"
    city: str = "Bengaluru"
    pincode: str = "560038"
    cod_amount: float = 799.0
    preferred_language: str | None = None


class OpsReplyRequest(BaseModel):
    text: str


class TakeoverRequest(BaseModel):
    enabled: bool


class PollRequest(BaseModel):
    tms_api_key: str | None = None
    max_pages: int = 1
    page_size: int = 50


def _orchestrator() -> NDRAgentOrchestrator:
    return NDRAgentOrchestrator(db=get_db(), tms_client=TMSClient())


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "status": "ok",
        "eval_hooks_enabled": cfg.enable_eval_hooks,
        "tms_base_url": cfg.tms_base_url,
        "rate_limit_per_min": cfg.tms_rate_limit_per_min,
    }


@app.get("/")
def serve_console() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Ops console UI not found")
    return FileResponse(index_path)


# ---------------------------------------------------------------------------
# Exact Automated Test Hooks (enabled via ENABLE_EVAL_HOOKS=true)
# ---------------------------------------------------------------------------

@app.post("/api/eval/conversations")
def eval_start_conversation(req: EvalStartRequest) -> dict[str, Any]:
    cfg = get_settings()
    if not cfg.enable_eval_hooks:
        raise HTTPException(status_code=403, detail="Eval hooks are disabled")

    tms = TMSClient(api_key=req.tms_api_key)
    try:
        shipment = tms.get_ndr_by_awb(req.awb, api_key=req.tms_api_key)
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to read NDR from TMS: {exc}") from exc
    finally:
        tms.close()

    # Ensure required fields
    shipment.setdefault("awb", req.awb)
    orch = _orchestrator()
    res = orch.start_conversation(shipment, tms_api_key=req.tms_api_key)
    _eval_api_keys[res["conversation_id"]] = req.tms_api_key
    return {
        "conversation_id": res["conversation_id"],
        "messages": res["messages"],
    }


@app.post("/api/eval/conversations/{conversation_id}/messages")
def eval_send_message(conversation_id: str, req: EvalMessageRequest) -> dict[str, Any]:
    cfg = get_settings()
    if not cfg.enable_eval_hooks:
        raise HTTPException(status_code=403, detail="Eval hooks are disabled")

    tms_key = _eval_api_keys.get(conversation_id) or cfg.tms_api_key or None
    orch = _orchestrator()
    try:
        res = orch.handle_customer_message(
            conversation_id,
            req.text,
            tms_api_key=tms_key,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {"messages": res["messages"]}


# ---------------------------------------------------------------------------
# Ops Console & Interactive WhatsApp Simulator APIs (M4 + M5 + G2)
# ---------------------------------------------------------------------------

@app.get("/api/metrics")
def api_metrics() -> dict[str, Any]:
    return get_db().get_metrics()


@app.get("/api/brands")
def api_brands() -> dict[str, Any]:
    return list_brand_configs()


@app.get("/api/conversations")
def api_list_conversations(
    status: str | None = Query(None),
    reason_code: str | None = Query(None),
    language: str | None = Query(None),
    brand: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> list[dict[str, Any]]:
    return get_db().list_conversations(
        status=status or None,
        reason_code=reason_code or None,
        language=language or None,
        brand=brand or None,
        q=q or None,
        limit=limit,
    )


@app.get("/api/conversations/{conversation_id}")
def api_get_conversation(conversation_id: str) -> dict[str, Any]:
    db = get_db()
    conv = db.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {
        "conversation": conv,
        "messages": db.get_messages(conversation_id),
        "timeline": db.get_timeline(conv["awb"]),
    }


@app.post("/api/conversations/demo")
def api_create_demo_conversation(req: DemoStartRequest) -> dict[str, Any]:
    import uuid
    awb = req.awb or f"DLVDEMO{uuid.uuid4().hex[:6].upper()}"
    shipment = {
        "awb": awb,
        "ndr_id": f"NDRDEMO{uuid.uuid4().hex[:6].upper()}",
        "brand": req.brand,
        "reason_code": req.reason_code,
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": req.cod_amount,
        "customer": {
            "name": req.customer_name,
            "phone": req.customer_phone,
            "preferred_language": req.preferred_language,
        },
        "address": {
            "line1": "Demo Address",
            "city": req.city,
            "pincode": req.pincode,
        },
    }
    return _orchestrator().start_conversation(shipment)


@app.post("/api/conversations/{conversation_id}/customer-message")
def api_customer_message(conversation_id: str, req: EvalMessageRequest) -> dict[str, Any]:
    try:
        return _orchestrator().handle_customer_message(
            conversation_id,
            req.text,
            tms_api_key=_eval_api_keys.get(conversation_id) or get_settings().tms_api_key or None,
            skip_tms_writeback=not bool(_eval_api_keys.get(conversation_id) or get_settings().tms_api_key),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/conversations/{conversation_id}/ops-reply")
def api_ops_reply(conversation_id: str, req: OpsReplyRequest) -> dict[str, Any]:
    try:
        msg = _orchestrator().ops_send_message(conversation_id, req.text)
        return {"message": msg}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.post("/api/conversations/{conversation_id}/takeover")
def api_toggle_takeover(conversation_id: str, req: TakeoverRequest) -> dict[str, Any]:
    db = get_db()
    conv = db.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    updated = db.update_conversation(conversation_id, human_takeover=1 if req.enabled else 0)
    db.add_timeline_event(
        conv["awb"],
        "HUMAN_TAKEOVER",
        f"Human takeover {'enabled' if req.enabled else 'released'} by ops",
        conversation_id=conversation_id,
    )
    return {"conversation": updated}


@app.post("/api/conversations/{conversation_id}/remind")
def api_remind(conversation_id: str) -> dict[str, Any]:
    try:
        return _orchestrator().send_reminder_or_handoff(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/shipments/{awb}/timeline")
def api_shipment_timeline(awb: str) -> dict[str, Any]:
    return {"awb": awb, "events": get_db().get_timeline(awb)}


@app.post("/api/tms/poll")
def api_poll_tms(req: PollRequest) -> dict[str, Any]:
    """Poll paginated NDR feed from TMS and start conversations for new AWBs."""
    cfg = get_settings()
    key = req.tms_api_key or cfg.tms_api_key
    if not key:
        return JSONResponse(
            status_code=400,
            content={"detail": "Provide tms_api_key or set TMS_API_KEY in .env"},
        )
    tms = TMSClient(api_key=key)
    orch = _orchestrator()
    db = get_db()
    existing_awbs = {c["awb"] for c in db.list_conversations(limit=500)}
    started = 0
    seen = 0
    try:
        for ndr in tms.iter_ndrs(per_page=req.page_size, max_pages=req.max_pages, api_key=key):
            seen += 1
            awb = ndr.get("awb")
            if awb and awb not in existing_awbs:
                res = orch.start_conversation(ndr, tms_api_key=key)
                _eval_api_keys[res["conversation_id"]] = key
                existing_awbs.add(awb)
                started += 1
    except TMSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        tms.close()
    return {"polled": seen, "started": started}
