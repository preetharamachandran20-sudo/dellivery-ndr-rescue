"""
G1 Eval Harness: Runs all 300 sample conversations against NDRAgentOrchestrator,
computes outcome accuracy (overall, by language, by action), pincode rejection accuracy,
guardrail compliance, and estimated ₹ cost per rescued shipment.
"""
from __future__ import annotations

import collections
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent import NDRAgentOrchestrator
from app.db import Database
from app.nlu import resolve_non_sunday_date
from app.pii import violates_promise_guardrail

DEFAULT_SAMPLE_PATH = ROOT / "data" / "sample_conversations.jsonl"
REPORT_PATH = ROOT / "eval" / "report.json"


def run_eval(sample_path: Path = DEFAULT_SAMPLE_PATH) -> dict:
    if not sample_path.exists():
        raise FileNotFoundError(f"Sample file not found: {sample_path}")

    with open(sample_path, encoding="utf-8") as f:
        convos = [json.loads(line) for line in f if line.strip()]

    with tempfile.TemporaryDirectory() as tmpdir:
        db = Database(Path(tmpdir) / "eval.db")
        orch = NDRAgentOrchestrator(db=db)

        total = len(convos)
        correct = 0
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
                "customer": {"name": "Eval Customer", "phone": f"98765{idx:05d}", "preferred_language": lang},
                "address": {"line1": "Old Addr", "city": c.get("city", "Mumbai"), "pincode": "400001"},
            }
            start_res = orch.start_conversation(shipment)
            cid = start_res["conversation_id"]
            all_bot_msgs = [m["text"] for m in start_res["messages"]]
            rejected_pins: list[str] = []
            last_res: dict = {}

            turns = c.get("customer_turns") or []
            if not turns:
                # No-reply flow: expect 1 reminder -> HANDED_TO_OPS on 2nd check
                r1 = orch.send_reminder_or_handoff(cid)
                r2 = orch.send_reminder_or_handoff(cid)
                all_bot_msgs.extend(m["text"] for m in r1["messages"])
                ok = r1["status"] == "ACTIVE" and len(r1["messages"]) == 1 and r2["status"] == "HANDED_TO_OPS"
                pred_action = "no_reply" if ok else f"bad_noreply_{r2['status']}"
            else:
                for t in turns:
                    last_res = orch.handle_customer_message(cid, t, skip_tms_writeback=True)
                    all_bot_msgs.extend(m["text"] for m in last_res.get("messages", []))
                    if last_res.get("rejected_pincode"):
                        rejected_pins.append(last_res["rejected_pincode"])

                conv = db.get_conversation(cid)
                final_out = (conv or {}).get("final_outcome") or last_res.get("outcome") or {}
                pred_action = final_out.get("action")
                ok = False

                if gold_action == "reattempt":
                    expected_date, eff_offset = resolve_non_sunday_date(int(gold["day_offset"]))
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


if __name__ == "__main__":
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SAMPLE_PATH
    rep = run_eval(p)
    print(f"=== Dellivery NDR Rescue Eval ({rep['total']} conversations) ===")
    print(f"Overall Outcome Accuracy : {rep['correct']}/{rep['total']} ({rep['outcome_accuracy_pct']}%)")
    print(f"Pincode Rejection Caught : {rep['pincode_rejection']['caught']}/{rep['pincode_rejection']['total']}")
    print(f"Promise Violations       : {rep['promise_guardrail_violations']}")
    print(f"Avg Cost / Rescue (INR)  : Rs {rep['cost_metrics']['avg_cost_per_rescue_inr']:.2f} (limit Rs 10.00)")
    print("\nBy Language:")
    for k, v in rep["by_language"].items():
        print(f"  {k:10s}: {v['correct']:3d}/{v['total']:3d} ({v['accuracy_pct']}%)")
    print("\nBy Action:")
    for k, v in rep["by_action"].items():
        print(f"  {k:16s}: {v['correct']:3d}/{v['total']:3d} ({v['accuracy_pct']}%)")
    if rep["sample_failures"]:
        print(f"\nSample Failures ({len(rep['sample_failures'])}):")
        for fail in rep["sample_failures"][:5]:
            print(" ", fail["conversation_id"], fail["language"], fail["gold"]["action"], "->", fail["pred_action"], fail["turns"])
