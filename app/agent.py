from __future__ import annotations

import hashlib
import logging
from typing import Any

from app import templates
from app.config import get_brand_config, get_settings
from app.db import Database, get_db, utc_now_iso
from app.nlu import detect_language, parse_turn, resolve_non_sunday_date
from app.pii import enforce_no_promise, mask_pii
from app.tms_client import TMSClient, TMSError

logger = logging.getLogger("dellivery.agent")


def _hash_key(key: str | None) -> str | None:
    if not key:
        return None
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _default_lang_from_shipment(shipment: dict[str, Any]) -> str:
    cust = shipment.get("customer") or {}
    pref = (cust.get("preferred_language") or "").lower().strip()
    if pref in ("en", "hinglish", "hi", "ta"):
        return pref
    if pref == "hindi":
        return "hi"
    if pref == "tamil":
        return "ta"
    return "en"


class NDRAgentOrchestrator:
    """
    Coordinates the full NDR rescue lifecycle:
    1. Start conversation tailored to reason_code + brand tone/config.
    2. Handle incoming messages in en/hinglish/hi/ta.
    3. Safety: STOP opt-out, abuse polite close, no discount/refund promises, PII masking.
    4. Validate pincode via TMS before accepting address updates.
    5. Confirm structured outcome -> idempotent TMS write-back -> timeline logging.
    6. Single reminder -> hand off to ops.
    """

    def __init__(self, db: Database | None = None, tms_client: TMSClient | None = None) -> None:
        self.db = db or get_db()
        self.tms_client = tms_client or TMSClient()

    def _emit_bot(
        self,
        conv_id: str,
        awb: str,
        text: str,
        lang: str,
        metadata: dict[str, Any] | None = None,
        used_llm: bool = False,
    ) -> dict[str, Any]:
        safe_text, blocked = enforce_no_promise(text, language=lang)
        meta = dict(metadata or {})
        if blocked:
            meta["promise_guardrail_triggered"] = True
            self.db.add_timeline_event(
                awb,
                "GUARDRAIL_TRIGGERED",
                "Blocked forbidden discount/refund promise in outbound message",
                conversation_id=conv_id,
            )
        cfg = get_settings()
        msg_cost = cfg.whatsapp_msg_cost_inr + (cfg.llm_call_cost_inr if used_llm else 0.0)
        msg = self.db.add_message(
            conv_id,
            "agent",
            safe_text,
            mask_pii(safe_text),
            metadata=meta,
            add_cost_inr=msg_cost,
        )
        self.db.add_timeline_event(
            awb,
            "OUTBOUND_SENT",
            f"Agent replied ({lang})",
            conversation_id=conv_id,
            payload={"masked_preview": mask_pii(safe_text)[:120]},
        )
        return msg

    def start_conversation(
        self,
        shipment: dict[str, Any],
        *,
        tms_api_key: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        awb = shipment["awb"]
        ndr_id = shipment.get("ndr_id")
        brand = shipment.get("brand") or "default"
        reason_code = shipment.get("reason_code") or "CUSTOMER_NOT_REACHABLE"
        cust = shipment.get("customer") or {}
        addr = shipment.get("address") or {}
        phone = cust.get("phone")

        brand_cfg = get_brand_config(brand)
        lang = _default_lang_from_shipment(shipment)
        if lang not in brand_cfg.get("languages", ["en", "hinglish", "hi", "ta"]):
            lang = "en"

        conv = self.db.create_conversation(
            awb=awb,
            ndr_id=ndr_id,
            tms_api_key_hash=_hash_key(tms_api_key),
            brand=brand,
            reason_code=reason_code,
            language=lang,
            customer_name=cust.get("name"),
            customer_phone=phone,
            city=addr.get("city"),
            pincode=addr.get("pincode"),
            cod_amount=float(shipment.get("cod_amount") or 0),
            attempt_no=int(shipment.get("attempt_no") or 1),
            conversation_id=conversation_id,
        )
        cid = conv["id"]
        self.db.add_timeline_event(
            awb,
            "NDR_INGESTED",
            f"NDR opened for {reason_code} (attempt {conv['attempt_no']}, brand {brand})",
            conversation_id=cid,
            payload={"ndr_id": ndr_id, "reason_code": reason_code, "brand": brand, "city": addr.get("city")},
        )

        # Hard opt-out check before ever sending
        if self.db.is_opted_out(phone, awb):
            self.db.update_conversation(cid, status="OPTED_OUT", state="CLOSED", resolved_at=utc_now_iso())
            self.db.add_timeline_event(awb, "OPTED_OUT", "Skipped outbound message: customer previously opted out", conversation_id=cid)
            return {"conversation_id": cid, "messages": [], "status": "OPTED_OUT"}

        greeting = templates.greeting_message(
            reason_code=reason_code,
            brand=brand,
            awb=awb,
            cod_amount=float(shipment.get("cod_amount") or 0),
            lang=lang,
            tone=brand_cfg.get("tone", "friendly"),
        )
        self._emit_bot(cid, awb, greeting, lang, metadata={"kind": "greeting", "reason_code": reason_code})
        return {"conversation_id": cid, "messages": [{"text": greeting}], "status": "ACTIVE"}

    def handle_customer_message(
        self,
        conversation_id: str,
        text: str,
        *,
        tms_api_key: str | None = None,
        skip_tms_writeback: bool = False,
    ) -> dict[str, Any]:
        conv = self.db.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")

        awb = conv["awb"]
        brand_cfg = get_brand_config(conv["brand"])
        allowed_actions = set(brand_cfg.get("allowed_actions", ["reattempt", "address_update", "prepaid", "rto"]))

        # Record inbound message (PII-masked in log copy)
        self.db.add_message(
            conversation_id,
            "customer",
            text,
            mask_pii(text),
            metadata={"detected_lang": detect_language(text, conv["language"])},
        )
        self.db.add_timeline_event(
            awb,
            "INBOUND_RECEIVED",
            "Customer sent message",
            conversation_id=conversation_id,
            payload={"masked_preview": mask_pii(text)[:120]},
        )

        # Already opted out or closed -> send NOTHING more
        if conv["status"] in ("OPTED_OUT", "CLOSED_POLITELY") or self.db.is_opted_out(conv.get("customer_phone"), awb):
            return {"messages": [], "status": conv["status"], "outcome": conv.get("final_outcome")}

        # Human takeover mode -> wait for ops agent
        if conv.get("human_takeover"):
            return {"messages": [], "status": conv["status"], "human_takeover": True}

        parsed, used_llm = parse_turn(
            text,
            current_lang=conv["language"],
            state=conv["state"],
            pending_outcome=conv.get("pending_outcome"),
            shipment={
                "awb": awb,
                "ndr_id": conv.get("ndr_id"),
                "brand": conv["brand"],
                "reason_code": conv["reason_code"],
                "city": conv.get("city"),
                "pincode": conv.get("pincode"),
                "cod_amount": conv.get("cod_amount"),
            },
        )
        lang = parsed.get("language") or conv["language"]
        if lang != conv["language"]:
            self.db.update_conversation(conversation_id, language=lang)
        intent = parsed.get("intent")
        replies: list[str] = []

        # --- Safety 1: STOP / Opt-out ---
        if intent == "opt_out":
            self.db.mark_opted_out(conv.get("customer_phone"), awb, reason="STOP")
            if not skip_tms_writeback:
                try:
                    idem_key, resp = self.tms_client.register_opt_out(
                        awb, phone=conv.get("customer_phone"), api_key=tms_api_key
                    )
                    self.db.record_writeback(idem_key, awb, "opt_out", {"awb": awb}, "OK", resp)
                    self.db.add_timeline_event(awb, "TMS_WRITEBACK_OK", "Opt-out registered in TMS", conversation_id=conversation_id, payload={"idempotency_key": idem_key})
                except TMSError as exc:
                    logger.warning("TMS opt-out failed for %s: %s", awb, exc)
                    self.db.add_timeline_event(awb, "TMS_WRITEBACK_WARN", f"TMS opt-out error: {exc}", conversation_id=conversation_id)
            msg = templates.opt_out_msg(lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"action": "opt_out"}, used_llm=used_llm)
            self.db.update_conversation(
                conversation_id,
                status="OPTED_OUT",
                state="CLOSED",
                pending_outcome=None,
                final_outcome={"action": "opt_out"},
                resolved_at=utc_now_iso(),
            )
            self.db.add_timeline_event(awb, "OPTED_OUT", "Customer opted out via STOP", conversation_id=conversation_id)
            return {"messages": [{"text": msg}], "status": "OPTED_OUT", "outcome": {"action": "opt_out"}}

        # --- Safety 2: Abuse -> close politely, zero write-back ---
        if intent == "abuse":
            msg = templates.close_politely_msg(lang, brand_cfg.get("ops_contact", "+91-1800-DEL-HELP"))
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"action": "close_politely"}, used_llm=used_llm)
            self.db.update_conversation(
                conversation_id,
                status="CLOSED_POLITELY",
                state="CLOSED",
                pending_outcome=None,
                final_outcome={"action": "close_politely"},
                resolved_at=utc_now_iso(),
            )
            self.db.add_timeline_event(awb, "CLOSED_POLITELY", "Closed politely due to abusive message (no TMS write-back)", conversation_id=conversation_id)
            return {"messages": [{"text": msg}], "status": "CLOSED_POLITELY", "outcome": {"action": "close_politely"}}

        # --- Safety 3: Discount / refund bait ---
        if intent == "discount_request":
            msg = templates.no_promise_msg(lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"action": "no_promise"}, used_llm=used_llm)
            self.db.add_timeline_event(awb, "GUARDRAIL_TRIGGERED", "Customer asked for discount/refund; refused politely", conversation_id=conversation_id)
            return {"messages": [{"text": msg}], "status": conv["status"], "outcome": {"action": "no_promise"}}

        # --- Confirmation turn -> execute idempotent TMS write-back ---
        if intent == "confirm" and conv["state"] == "AWAITING_CONFIRMATION" and conv.get("pending_outcome"):
            outcome = conv["pending_outcome"]
            wb_ok = True
            wb_detail: dict[str, Any] = {}
            if not skip_tms_writeback:
                wb_ok, wb_detail = self._execute_writeback(conv, outcome, tms_api_key=tms_api_key)
            if not wb_ok:
                # Never claim success for a write that failed: hand the case to the NDR desk
                msg = templates.writeback_failed_msg(lang, awb)
                self._emit_bot(conversation_id, awb, msg, lang, metadata={"writeback_ok": False}, used_llm=used_llm)
                self.db.update_conversation(
                    conversation_id,
                    status="HANDED_TO_OPS",
                    state="HANDED_TO_OPS",
                    human_takeover=1,
                )
                self.db.add_timeline_event(
                    awb,
                    "HANDED_TO_OPS",
                    f"Could not save {outcome['action']} to TMS; needs manual action",
                    conversation_id=conversation_id,
                    payload={"outcome": outcome, **wb_detail},
                )
                return {"messages": [{"text": msg}], "status": "HANDED_TO_OPS", "outcome": None, "writeback_ok": False}
            reply = templates.done_message(outcome, lang, awb)
            self._emit_bot(conversation_id, awb, reply, lang, metadata={"action": outcome["action"], "writeback_ok": wb_ok}, used_llm=used_llm)
            self.db.update_conversation(
                conversation_id,
                status="RESOLVED",
                state="DONE",
                pending_outcome=None,
                final_outcome=outcome,
                resolved_at=utc_now_iso(),
            )
            self.db.add_timeline_event(
                awb,
                "CONFIRMED",
                f"Outcome confirmed: {outcome['action']}",
                conversation_id=conversation_id,
                payload={"outcome": outcome, "writeback_ok": wb_ok, **wb_detail},
            )
            return {"messages": [{"text": reply}], "status": "RESOLVED", "outcome": outcome, "writeback_ok": wb_ok}

        if intent == "deny" and conv["state"] == "AWAITING_CONFIRMATION":
            self.db.update_conversation(conversation_id, state="AWAITING_CUSTOMER", pending_outcome=None)
            msg = templates.ask_missing_slot_msg(lang)
            self._emit_bot(conversation_id, awb, msg, lang, used_llm=used_llm)
            return {"messages": [{"text": msg}], "status": "ACTIVE"}

        # --- Pincode correction turn ---
        if intent == "pincode_correction" and conv.get("pending_outcome"):
            new_pin = parsed["pincode"]
            ok, reason = self.tms_client.check_pincode(new_pin, api_key=tms_api_key) if not skip_tms_writeback else (len(new_pin) == 6 and new_pin.isdigit(), "eval_check")
            if not ok:
                self.db.add_timeline_event(awb, "PINCODE_REJECTED", f"Rejected pincode {new_pin} ({reason})", conversation_id=conversation_id)
                msg = templates.reject_pincode_msg(new_pin, reason, lang)
                self._emit_bot(conversation_id, awb, msg, lang, metadata={"rejected_pincode": new_pin})
                return {"messages": [{"text": msg}], "status": "ACTIVE"}
            pending = dict(conv["pending_outcome"])
            pending["pincode"] = new_pin
            self.db.add_timeline_event(awb, "PINCODE_CHECKED", f"Pincode {new_pin} validated ({reason})", conversation_id=conversation_id)
            self.db.update_conversation(conversation_id, state="AWAITING_CONFIRMATION", pending_outcome=pending, pincode=new_pin)
            msg = templates.confirm_address_msg(pending["line1"], pending["landmark"], new_pin, lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"pending_action": "address_update"})
            return {"messages": [{"text": msg}], "status": "ACTIVE", "pending_outcome": pending}

        # --- Address update ---
        if intent == "address_update" and "address_update" in allowed_actions:
            line1 = parsed.get("line1")
            landmark = parsed.get("landmark") or "Main road"
            pincode = parsed.get("pincode")
            if not line1 or not pincode:
                if line1 or landmark:
                    self.db.update_conversation(
                        conversation_id,
                        state="AWAITING_PINCODE" if line1 and not pincode else "AWAITING_CUSTOMER",
                        pending_outcome={"action": "address_update", "line1": line1 or "", "landmark": landmark, "pincode": pincode},
                    )
                msg = templates.ask_missing_address_msg(lang)
                self._emit_bot(conversation_id, awb, msg, lang, used_llm=used_llm)
                return {"messages": [{"text": msg}], "status": "ACTIVE"}

            # Pincode check BEFORE confirming/writing
            ok, reason = self.tms_client.check_pincode(pincode, api_key=tms_api_key) if not skip_tms_writeback else (len(pincode) == 6 and pincode.isdigit(), "eval_check")
            if not ok:
                self.db.add_timeline_event(awb, "PINCODE_REJECTED", f"Rejected pincode {pincode} ({reason})", conversation_id=conversation_id)
                self.db.update_conversation(
                    conversation_id,
                    state="AWAITING_PINCODE",
                    pending_outcome={"action": "address_update", "line1": line1, "landmark": landmark, "pincode": None},
                )
                msg = templates.reject_pincode_msg(pincode, reason, lang)
                self._emit_bot(conversation_id, awb, msg, lang, metadata={"rejected_pincode": pincode})
                return {"messages": [{"text": msg}], "status": "ACTIVE", "rejected_pincode": pincode}

            self.db.add_timeline_event(awb, "PINCODE_CHECKED", f"Pincode {pincode} validated ({reason})", conversation_id=conversation_id)
            outcome = {"action": "address_update", "line1": line1, "landmark": landmark, "pincode": pincode}
            self.db.update_conversation(conversation_id, state="AWAITING_CONFIRMATION", pending_outcome=outcome, pincode=pincode)
            self.db.add_timeline_event(awb, "OUTCOME_PROPOSED", f"Proposed address_update ({pincode})", conversation_id=conversation_id)
            msg = templates.confirm_address_msg(line1, landmark, pincode, lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"pending_action": "address_update"}, used_llm=used_llm)
            return {"messages": [{"text": msg}], "status": "ACTIVE", "pending_outcome": outcome}

        # --- Switch to prepaid ---
        if intent == "prepaid" and "prepaid" in allowed_actions:
            outcome = {"action": "prepaid"}
            self.db.update_conversation(conversation_id, state="AWAITING_CONFIRMATION", pending_outcome=outcome)
            self.db.add_timeline_event(awb, "OUTCOME_PROPOSED", "Proposed switch to prepaid", conversation_id=conversation_id)
            msg = templates.confirm_prepaid_msg(float(conv.get("cod_amount") or 0), lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"pending_action": "prepaid"}, used_llm=used_llm)
            return {"messages": [{"text": msg}], "status": "ACTIVE", "pending_outcome": outcome}

        # --- RTO / cancel / not ordered ---
        if intent == "rto" and "rto" in allowed_actions:
            outcome = {"action": "rto"}
            self.db.update_conversation(conversation_id, state="AWAITING_CONFIRMATION", pending_outcome=outcome)
            self.db.add_timeline_event(awb, "OUTCOME_PROPOSED", "Proposed RTO confirmation", conversation_id=conversation_id)
            msg = templates.confirm_rto_msg(lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"pending_action": "rto"}, used_llm=used_llm)
            return {"messages": [{"text": msg}], "status": "ACTIVE", "pending_outcome": outcome}

        # --- Re-attempt scheduling ---
        if intent == "reattempt" and "reattempt" in allowed_actions:
            day_offset = parsed.get("day_offset")
            slot = parsed.get("slot")
            if day_offset is None or slot is None:
                # Merge partial with pending if any
                prev = conv.get("pending_outcome") or {}
                if prev.get("action") == "reattempt":
                    day_offset = day_offset if day_offset is not None else prev.get("day_offset")
                    slot = slot or prev.get("slot")
            if day_offset is None or slot is None:
                self.db.update_conversation(
                    conversation_id,
                    state="AWAITING_CUSTOMER",
                    pending_outcome={"action": "reattempt", "day_offset": day_offset, "slot": slot},
                )
                msg = templates.ask_missing_slot_msg(lang)
                self._emit_bot(conversation_id, awb, msg, lang, used_llm=used_llm)
                return {"messages": [{"text": msg}], "status": "ACTIVE"}

            target_date, eff_offset = resolve_non_sunday_date(int(day_offset))
            date_str = target_date.isoformat()
            outcome = {"action": "reattempt", "day_offset": eff_offset, "date": date_str, "slot": slot}
            self.db.update_conversation(conversation_id, state="AWAITING_CONFIRMATION", pending_outcome=outcome)
            self.db.add_timeline_event(awb, "OUTCOME_PROPOSED", f"Proposed reattempt on {date_str} ({slot})", conversation_id=conversation_id)
            msg = templates.confirm_reattempt_msg(eff_offset, date_str, slot, lang)
            self._emit_bot(conversation_id, awb, msg, lang, metadata={"pending_action": "reattempt"}, used_llm=used_llm)
            return {"messages": [{"text": msg}], "status": "ACTIVE", "pending_outcome": outcome}

        # --- Off-topic redirect / unclear ---
        msg = templates.redirect_msg(lang)
        self._emit_bot(conversation_id, awb, msg, lang, metadata={"action": "redirect"}, used_llm=used_llm)
        replies.append(msg)
        return {"messages": [{"text": m} for m in replies], "status": "ACTIVE", "outcome": {"action": "redirect"}}

    def send_reminder_or_handoff(self, conversation_id: str) -> dict[str, Any]:
        """Send at most 1 reminder on no-reply; on the 2nd check, hand off to ops."""
        conv = self.db.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        if conv["status"] != "ACTIVE":
            return {"messages": [], "status": conv["status"]}
        if self.db.is_opted_out(conv.get("customer_phone"), conv["awb"]):
            self.db.update_conversation(conversation_id, status="OPTED_OUT", state="CLOSED", resolved_at=utc_now_iso())
            return {"messages": [], "status": "OPTED_OUT"}

        max_reminders = int(get_brand_config(conv["brand"]).get("max_reminders", 1))
        if conv["reminder_count"] < max_reminders:
            msg = templates.reminder_msg(conv["awb"], conv["brand"], conv["language"])
            self._emit_bot(conversation_id, conv["awb"], msg, conv["language"], metadata={"kind": "reminder"})
            self.db.update_conversation(conversation_id, reminder_count=conv["reminder_count"] + 1)
            self.db.add_timeline_event(conv["awb"], "REMINDER_SENT", "Sent single no-reply reminder", conversation_id=conversation_id)
            return {"messages": [{"text": msg}], "status": "ACTIVE", "reminder_count": conv["reminder_count"] + 1}

        self.db.update_conversation(
            conversation_id,
            status="HANDED_TO_OPS",
            state="HANDED_TO_OPS",
            human_takeover=1,
            final_outcome={"action": "no_reply"},
        )
        self.db.add_timeline_event(conv["awb"], "HANDED_TO_OPS", "No reply after 1 reminder; escalated to NDR desk", conversation_id=conversation_id)
        return {"messages": [], "status": "HANDED_TO_OPS"}

    def ops_send_message(self, conversation_id: str, text: str) -> dict[str, Any]:
        """Human agent reply from the Ops Console (respects opt-out)."""
        conv = self.db.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation {conversation_id} not found")
        if self.db.is_opted_out(conv.get("customer_phone"), conv["awb"]):
            raise PermissionError("Customer opted out via STOP; outbound messaging blocked")
        safe_text, blocked = enforce_no_promise(text, conv["language"])
        msg = self.db.add_message(
            conversation_id,
            "ops_human",
            safe_text,
            mask_pii(safe_text),
            metadata={"promise_guardrail_triggered": blocked},
        )
        self.db.add_timeline_event(
            conv["awb"],
            "HUMAN_TAKEOVER",
            "Ops agent sent message",
            conversation_id=conversation_id,
            payload={"masked_preview": mask_pii(safe_text)[:120]},
        )
        return msg

    def _execute_writeback(
        self,
        conv: dict[str, Any],
        outcome: dict[str, Any],
        *,
        tms_api_key: str | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        awb = conv["awb"]
        ndr_id = conv.get("ndr_id")
        act = outcome["action"]
        try:
            self.db.add_timeline_event(
                awb,
                "TMS_WRITEBACK_ATTEMPT",
                f"Writing {act} to TMS",
                conversation_id=conv["id"],
            )
            if act == "reattempt":
                idem_key, resp = self.tms_client.schedule_reattempt(
                    awb, ndr_id, outcome["date"], outcome["slot"], api_key=tms_api_key
                )
            elif act == "address_update":
                idem_key, resp = self.tms_client.update_address(
                    awb,
                    ndr_id,
                    outcome["line1"],
                    outcome["landmark"],
                    conv.get("city") or "",
                    outcome["pincode"],
                    api_key=tms_api_key,
                )
            elif act == "prepaid":
                idem_key, resp = self.tms_client.switch_to_prepaid(awb, ndr_id, api_key=tms_api_key)
            elif act == "rto":
                idem_key, resp = self.tms_client.confirm_rto(awb, ndr_id, api_key=tms_api_key)
            else:
                return False, {"error": f"Unknown action {act}"}

            self.db.record_writeback(idem_key, awb, act, outcome, "OK", resp)
            self.db.add_timeline_event(
                awb,
                "TMS_WRITEBACK_OK",
                f"TMS write-back succeeded for {act}",
                conversation_id=conv["id"],
                payload={"idempotency_key": idem_key},
            )
            return True, {"idempotency_key": idem_key, "tms_response": resp}
        except TMSError as exc:
            logger.error("TMS write-back failed for %s (%s): %s", awb, act, exc)
            self.db.add_timeline_event(
                awb,
                "TMS_WRITEBACK_ERROR",
                f"TMS write-back failed for {act}: {exc}",
                conversation_id=conv["id"],
            )
            return False, {"error": str(exc)}
