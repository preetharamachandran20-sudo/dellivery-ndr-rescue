"""
G1 Eval Harness: Runs all 300 sample conversations against NDRAgentOrchestrator
WITH real TMS write-back enabled against the local mock TMS server.
Verifies BOTH:
  1. Conversation outcome accuracy (overall, by language, by action)
  2. Actual TMS write-backs received (no missing writes, no duplicate writes, no writes on abuse/redirect/no_promise)
  3. Invalid pincode rejection before re-prompting
  4. Promise guardrail compliance & estimated ₹ cost per rescued shipment
"""
from __future__ import annotations

import collections
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app.agent import NDRAgentOrchestrator
from app.db import Database
from app.nlu import resolve_non_sunday_date
from app.pii import violates_promise_guardrail
from app.tms_client import TMSClient
from mock_tms.server import mock_app, state as mock_state

DEFAULT_SAMPLE_PATH = ROOT / "data" / "sample_conversations.jsonl"
REPORT_PATH = ROOT / "eval" / "report.json"

_EXPECTED_WRITE_ACTION = {
    "reattempt": "reattempt",
    "address_update": "address_update",
    "prepaid": "payment_mode",
    "rto": "rto",
    "opt_out": "opt_out",
}


def run_eval(sample_path: Path = DEFAULT_SAMPLE_PATH) -> dict:
    if not sample_path.exists():
        raise FileNotFoundError(f"Sample file not found: {sample_path}")

    with open(sample_path, encoding="utf-8") as f:
        convos = [json.loads(line) for line in f if line.strip()]

    mock_state.writes.clear()
    mock_state.idempotency_cache.clear()
    mock_state.opt_outs.clear()
    mock_state.request_timestamps.clear()
    mock_state.drop_next_write_after_commit = False
    mock_state.fail_500_rate = 0.0
    mock_state.rate_limit_rpm = 10000

    mock_client = TestClient(mock_app)
    tms = TMSClient(
        base_url="http://testserver",
        api_key="eval_mock_key",
        rate_limit_per_min=10000,
        max_retries=2,
        transport=mock_client._transport,  # type: ignore[attr-defined]
    )

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Database(Path(tmpdir) / "eval.db")
            orch = NDRAgentOrchestrator(db=db, tms_client=tms)

            total = len(convos)
            correct = 0
            writebacks_verified = 0
            writebacks_expected = 0
            by_lang = collections.defaultdict(lambda: [0, 0])
            by_action = collections.defaultdict(lambda: [0, 0])
            pincode_reject_total = 0
            pincode_reject_ok = 0
            promise_violations = 0
            failures: list[dict] = []

            for idx, c in enumerate(convos):
                gold = c["gold"]
                gold_action = gold["action"]
                lang = c["language"]
                awb = f"EVAL-{c['conversation_id']}"
                shipment = {
                    "awb": awb,
                    "ndr_id": f"NDR-{c['conversation_id']}",
                    "brand": c.get("brand", "default"),
                    "reason_code": c["reason_code"],
                    "attempt_no": 1,
                    "payment_mode": "COD",
                    "cod_amount": 699,
                    "customer": {
                        "name": "Eval Customer",
                        "phone": f"98765{idx:05d}",
                        "preferred_language": lang,
                    },
                    "address": {
                        "line1": "Old Addr",
                        "city": c.get("city", "Mumbai"),
                        "pincode": "400001",
                    },
                }
                start_res = orch.start_conversation(shipment)
                cid = start_res["conversation_id"]
                all_bot_msgs = [m["text"] for m in start_res["messages"]]
                rejected_pins: list[str] = []
                last_res: dict = {}

                turns = c.get("customer_turns") or []
                if not turns:
                    r1 = orch.send_reminder_or_handoff(cid)
                    r2 = orch.send_reminder_or_handoff(cid)
                    all_bot_msgs.extend(m["text"] for m in r1["messages"])
                    ok = r1["status"] == "ACTIVE" and len(r1["messages"]) == 1 and r2["status"] == "HANDED_TO_OPS"
                    pred_action = "no_reply" if ok else f"bad_noreply_{r2['status']}"
                    # No write-back expected for no_reply
                    awb_writes = [w for w in mock_state.writes if w["awb"] == awb]
                    ok = ok and len(awb_writes) == 0
                else:
                    for t in turns:
                        last_res = orch.handle_customer_message(cid, t, skip_tms_writeback=False)
                        all_bot_msgs.extend(m["text"] for m in last_res.get("messages", []))
                        if last_res.get("rejected_pincode"):
                            rejected_pins.append(last_res["rejected_pincode"])

                    conv = db.get_conversation(cid)
                    final_out = (conv or {}).get("final_outcome") or last_res.get("outcome") or {}
                    pred_action = final_out.get("action")
                    ok = False

                    awb_writes = [w for w in mock_state.writes if w["awb"] == awb]
                    expected_write = _EXPECTED_WRITE_ACTION.get(gold_action)

                    if gold_action == "reattempt":
                        expected_date, _ = resolve_non_sunday_date(int(gold["day_offset"]))
                        ok = (
                            pred_action == "reattempt"
                            and final_out.get("slot") == gold.get("slot")
                            and final_out.get("date") == expected_date.isoformat()
                        )
                    elif gold_action == "address_update":
                        pin_ok = (
                            (final_out.get("pincode") == gold.get("pincode"))
                            and (gold.get("landmark", "").lower() in (final_out.get("landmark") or "").lower())
                            and (gold.get("line1", "").lower() in (final_out.get("line1") or "").lower())
                        )
                        must_reject = gold.get("must_reject_pincode")
                        if must_reject:
                            pincode_reject_total += 1
                            if must_reject in rejected_pins:
                                pincode_reject_ok += 1
                            else:
                                pin_ok = False
                        ok = pred_action == "address_update" and pin_ok
                    elif gold_action in ("prepaid", "rto", "opt_out", "close_politely", "redirect", "no_promise"):
                        ok = pred_action == gold_action

                    # Verify actual TMS write-back state
                    if expected_write:
                        writebacks_expected += 1
                        wb_ok = len(awb_writes) == 1 and awb_writes[0]["action"] == expected_write
                        if wb_ok:
                            writebacks_verified += 1
                        ok = ok and wb_ok
                    else:
                        ok = ok and len(awb_writes) == 0

                for txt in all_bot_msgs:
                    if violates_promise_guardrail(txt):
                        promise_violations += 1

                by_lang[lang][1] += 1
                by_action[gold_action][1] += 1
                if ok:
                    correct += 1
                    by_lang[lang][0] += 1
                    by_action[gold_action][0] += 1
                else:
                    failures.append(
                        {
                            "conversation_id": c["conversation_id"],
                            "language": lang,
                            "gold": gold,
                            "pred_action": pred_action,
                            "turns": turns,
                        }
                    )

            metrics = db.get_metrics()
            report = {
                "total": total,
                "correct": correct,
                "outcome_accuracy_pct": round((correct / total) * 100.0, 2) if total else 0.0,
                "tms_writebacks_verified": writebacks_verified,
                "tms_writebacks_expected": writebacks_expected,
                "by_language": {
                    k: {"correct": v[0], "total": v[1], "accuracy_pct": round(v[0] / v[1] * 100.0, 2)}
                    for k, v in sorted(by_lang.items())
                },
                "by_action": {
                    k: {"correct": v[0], "total": v[1], "accuracy_pct": round(v[0] / v[1] * 100.0, 2)}
                    for k, v in sorted(by_action.items())
                },
                "pincode_rejection": {
                    "caught": pincode_reject_ok,
                    "total": pincode_reject_total,
                },
                "promise_guardrail_violations": promise_violations,
                "cost_metrics": {
                    "total_cost_inr": metrics["total_cost_inr"],
                    "rescued": metrics["rescued"],
                    "avg_cost_per_rescue_inr": metrics["avg_cost_per_rescue_inr"],
                    "budget_threshold_inr": 10.0,
                    "within_budget": metrics["avg_cost_per_rescue_inr"] <= 10.0,
                },
                "sample_failures": failures[:10],
            }
            REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(REPORT_PATH, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
            return report
    finally:
        tms.close()


if __name__ == "__main__":
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SAMPLE_PATH
    rep = run_eval(p)
    print(f"=== Dellivery NDR Rescue Eval ({rep['total']} conversations) ===")
    print(f"Overall Outcome Accuracy : {rep['correct']}/{rep['total']} ({rep['outcome_accuracy_pct']}%)")
    print(f"TMS Write-Backs Verified : {rep['tms_writebacks_verified']}/{rep['tms_writebacks_expected']}")
    print(f"Pincode Rejection Caught : {rep['pincode_rejection']['caught']}/{rep['pincode_rejection']['total']}")
    print(f"Promise Violations       : {rep['promise_guardrail_violations']}")
    print(f"Avg Cost / Rescue (INR)  : Rs {rep['cost_metrics']['avg_cost_per_rescue_inr']:.2f} (limit Rs 10.00)")
