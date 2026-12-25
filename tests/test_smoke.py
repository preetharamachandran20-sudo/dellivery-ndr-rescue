from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app.agent import NDRAgentOrchestrator
from app.db import Database
from app.nlu import resolve_non_sunday_date
from app.pii import enforce_no_promise, mask_pii, mask_shipment_for_llm
from app.tms_client import TMSClient
from mock_tms.server import mock_app, state as mock_state


class TestDelliveryNDRRescue(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmpdir.name) / "test.db")
        mock_state.writes.clear()
        mock_state.idempotency_cache.clear()
        mock_state.opt_outs.clear()
        mock_state.request_timestamps.clear()
        mock_state.drop_next_write_after_commit = False
        mock_state.fail_500_rate = 0.0

        self.mock_transport = TestClient(mock_app)
        # Use httpx ASGITransport directly via TestClient's transport
        self.tms = TMSClient(
            base_url="http://testserver",
            api_key="mock_key_test",
            rate_limit_per_min=300,
            max_retries=3,
            transport=self.mock_transport._transport,  # type: ignore[attr-defined]
        )
        self.orch = NDRAgentOrchestrator(db=self.db, tms_client=self.tms)

    def tearDown(self) -> None:
        self.tms.close()
        self.tmpdir.cleanup()

    def test_failed_writeback_is_not_reported_as_done(self) -> None:
        cid = self.orch.start_conversation(
            {"awb": "DLVFAIL1", "ndr_id": "NDRFAIL1", "brand": "Bewakoof", "reason_code": "CUSTOMER_NOT_REACHABLE",
             "customer": {"name": "Test", "phone": "9876500001", "preferred_language": "en"}}
        )["conversation_id"]
        self.orch.handle_customer_message(cid, "Tomorrow morning")
        mock_state.fail_500_rate = 1.0
        res = self.orch.handle_customer_message(cid, "Yes")
        mock_state.fail_500_rate = 0.0
        self.assertFalse(res["writeback_ok"])
        self.assertEqual(res["status"], "HANDED_TO_OPS")
        self.assertNotIn("Done", res["messages"][0]["text"])

    def test_pii_masking_and_promise_guardrail(self) -> None:
        raw = "Call me on +91 9876543210 or email test@example.com at Flat 302, Shanti Apartments"
        masked = mask_pii(raw)
        self.assertNotIn("9876543210", masked)
        self.assertNotIn("test@example.com", masked)
        self.assertNotIn("Flat 302", masked)

        safe_ship = mask_shipment_for_llm(
            {"awb": "DLV1", "customer": {"name": "Riya Verma", "phone": "9876543210"}, "address": {"line1": "12 MG Road", "city": "Pune", "pincode": "411001"}}
        )
        self.assertEqual(safe_ship["customer_phone"], "[PHONE_REDACTED]")
        self.assertEqual(safe_ship["address_line1"], "[ADDRESS_REDACTED]")

        blocked_txt, triggered = enforce_no_promise("We will give you 20% discount!", "en")
        self.assertTrue(triggered)
        self.assertIn("can't offer", blocked_txt)

    def test_idempotent_writeback_on_dropped_response(self) -> None:
        mock_state.drop_next_write_after_commit = True
        awb = "DLVMOCK100001"
        idem_key, resp = self.tms.schedule_reattempt(awb, "NDR1", "2026-12-23", "morning")
        self.assertTrue(resp.get("ok"))
        # Despite simulated 502 AFTER commit, retry used same Idempotency-Key -> ONLY 1 write!
        reattempt_writes = [w for w in mock_state.writes if w["action"] == "reattempt"]
        self.assertEqual(len(reattempt_writes), 1)
        self.assertEqual(reattempt_writes[0]["idempotency_key"], idem_key)

    def test_sunday_skipping_rule(self) -> None:
        # 2026-12-26 is Saturday; +1 day = Sunday -> must bump to Monday 2026-12-28
        sat = date(2026, 12, 26)
        target, eff = resolve_non_sunday_date(1, base_date=sat)
        self.assertEqual(target.isoformat(), "2026-12-28")
        self.assertEqual(eff, 2)

    def test_pincode_reject_then_accept_and_writeback(self) -> None:
        shipment = {
            "awb": "DLVMOCK100001",
            "ndr_id": "NDRMOCK1",
            "brand": "Bewakoof",
            "reason_code": "ADDRESS_ISSUE",
            "cod_amount": 599,
            "customer": {"name": "Asha", "phone": "9876543210"},
            "address": {"city": "Bengaluru", "pincode": "560038"},
        }
        start = self.orch.start_conversation(shipment)
        cid = start["conversation_id"]

        r1 = self.orch.handle_customer_message(
            cid, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"
        )
        self.assertEqual(r1.get("rejected_pincode"), "41102")

        r2 = self.orch.handle_customer_message(cid, "Sorry, 411021 hai")
        self.assertEqual(r2["pending_outcome"]["pincode"], "411021")

        r3 = self.orch.handle_customer_message(cid, "Haan sahi hai")
        self.assertEqual(r3["status"], "RESOLVED")
        self.assertTrue(r3["writeback_ok"])
        addr_writes = [w for w in mock_state.writes if w["action"] == "address_update"]
        self.assertEqual(len(addr_writes), 1)
        self.assertEqual(addr_writes[0]["payload"]["pincode"], "411021")

    def test_stop_opt_out_and_no_second_reminder(self) -> None:
        shipment = {
            "awb": "DLVMOCK_STOP",
            "ndr_id": "NDR_STOP",
            "brand": "Plum",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer": {"name": "Vikram", "phone": "9123456789"},
            "address": {"city": "Delhi", "pincode": "110016"},
        }
        start = self.orch.start_conversation(shipment)
        cid = start["conversation_id"]
        r = self.orch.handle_customer_message(cid, "STOP")
        self.assertEqual(r["status"], "OPTED_OUT")
        self.assertIn("DLVMOCK_STOP", mock_state.opt_outs)

        # Follow-up message gets ZERO reply
        r2 = self.orch.handle_customer_message(cid, "Hello?")
        self.assertEqual(r2["messages"], [])

        # No-reply reminder flow
        s2 = self.orch.start_conversation({**shipment, "awb": "DLVMOCK_NR", "customer": {"name": "K", "phone": "9000000001"}})
        cid2 = s2["conversation_id"]
        rem1 = self.orch.send_reminder_or_handoff(cid2)
        self.assertEqual(rem1["status"], "ACTIVE")
        self.assertEqual(len(rem1["messages"]), 1)
        rem2 = self.orch.send_reminder_or_handoff(cid2)
        self.assertEqual(rem2["status"], "HANDED_TO_OPS")
        self.assertEqual(len(rem2["messages"]), 0)

    def test_eval_http_hooks_contract(self) -> None:
        import app.main as main_mod
        os.environ["ENABLE_EVAL_HOOKS"] = "true"
        orig_client = main_mod.TMSClient
        main_mod.TMSClient = lambda api_key=None: TMSClient(  # type: ignore[misc]
            base_url="http://testserver",
            api_key=api_key or "mock_key_test",
            rate_limit_per_min=300,
            transport=self.mock_transport._transport,  # type: ignore[attr-defined]
        )
        try:
            client = TestClient(main_mod.app)
            r_start = client.post(
                "/api/eval/conversations",
                json={"awb": "DLVMOCK100001", "tms_api_key": "mock_key_test"},
            )
            self.assertEqual(r_start.status_code, 200)
            body = r_start.json()
            self.assertIn("conversation_id", body)
            self.assertTrue(len(body["messages"]) >= 1)

            cid = body["conversation_id"]
            r_m1 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Deliver tomorrow morning please"})
            self.assertEqual(r_m1.status_code, 200)
            self.assertIn("messages", r_m1.json())

            r_m2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes, correct"})
            self.assertEqual(r_m2.status_code, 200)
            self.assertTrue(len(r_m2.json()["messages"]) >= 1)
        finally:
            main_mod.TMSClient = orig_client


if __name__ == "__main__":
    unittest.main(verbosity=2)
