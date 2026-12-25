# Dellivery NDR Rescue

Multilingual WhatsApp-style AI agent that rescues failed COD deliveries (NDRs) for Dellivery's D2C brands, writes structured outcomes back to the legacy TMS safely, and gives the Gurugram NDR desk a live Ops Console.

## Architecture

```
TMS NDR Feed (poll 50/page, 30 RPM, random 500s)
        │
        ▼
   TMSClient (token bucket + backoff + Idempotency-Key + pincode check)
        │
        ▼
NDRAgentOrchestrator (reason-specific greeting, en/hinglish/hi/ta NLU,
                      confirm-before-write, 1 reminder, STOP opt-out,
                      abuse polite close, no-discount guardrail, PII masking)
        │
        ├──► WhatsApp-style Web Chat & Ops Console (/)
        ├──► SQLite Audit Timeline & Metrics (/api/metrics, /api/shipments/{awb}/timeline)
        └──► Automated Eval Test Hooks (/api/eval/conversations...)
```

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your TMS_API_KEY from POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants

# Run the app + Ops Console at http://localhost:8000
uvicorn app.main:app --reload --port 8000
```

## Automated Test Hooks (`ENABLE_EVAL_HOOKS=true`)

- `POST /api/eval/conversations`  
  Body: `{"awb": "...", "tms_api_key": "..."}` → Returns: `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{id}/messages`  
  Body: `{"text": "..."}` → Returns: `{"messages": [{"text": "..."}]}`

All write-backs carry a deterministic `Idempotency-Key` header (`ndr-{awb}-{action}-{sha256[:20]}`) so dropped responses after a successful TMS write never cause duplicate re-attempts.

## Evaluation & Smoke Tests

```bash
# Run G1 eval harness on all 300 sample conversations
python3 -m eval.run_eval

# Run end-to-end smoke tests against local mock TMS (including lost-response idempotency test)
python3 -m unittest tests.test_smoke -v
```

## Checklist Coverage

- **M1** `docs/discovery.md` — Concise 2-page discovery note (users, process, metrics, scope/non-scope, risks).
- **M2** `app/tms_client.py` — 30 RPM token bucket, retry/backoff with jitter, paginated NDR feed polling, `Idempotency-Key`, pincode check, opt-out.
- **M3** `app/nlu.py`, `app/templates.py`, `app/agent.py` — English, Hinglish, Hindi, Tamil; structured outcome collection + confirmation; Sunday-skipping rule; 1 reminder then hand off to ops; polite close on abuse.
- **M4** `app/db.py` — TMS write-back ledger + per-shipment event timeline (`GET /api/shipments/{awb}/timeline`).
- **M5** `app/static/index.html` — Live Ops Console with filters, WhatsApp chat view, customer simulator, human takeover, timeline, and rescue/cost metrics.
- **M6** `app/pii.py` — PII masking for logs/LLM prompts, forbidden discount/refund promise guardrail, hard `STOP` opt-out.
- **G1** `eval/run_eval.py` — Outcome accuracy across 300 conversations + ₹ cost per rescued shipment.
- **G2** `config/brands.json` — Per-brand tone, allowed actions, and languages.

## Live Demo

https://dellivery-ndr-rescue-black.vercel.app (health check: `/health`)

See [ARCHITECTURE.md](ARCHITECTURE.md) for the diagram, data model, trade-offs and limitations.

## Test Logins

There are no user accounts. The dashboard's security PIN for the demo is `2026`. The server routes have no login.

## Feature Status

| Feature | Status |
|---|---|
| Server agent in English, Hinglish, Hindi and Tamil | Working, covered by tests and sample conversations |
| Write-back with retries and idempotency | Working against the mock TMS in tests |
| Failed write-back handed to ops, not reported as done | Server: tested. Dashboard: implemented for live TMS mode |
| Ops console: chat, takeover, timeline, metrics, CSV export | Working in the browser; not connected to the Python server |
| Pincode serviceability check (bonus) | Server: working against the mock TMS. Dashboard: not verified |
| Hindi and Tamil script replies (bonus) | Working |
| Outbound voice call (bonus) | Not built |

## Test Results

25 Dec 2026, GitHub Actions, mock TMS: 7 of 7 smoke tests passed; 300 of 300 sample conversations correct.

## AI Usage Log

| Date | Tool | Used for |
|---|---|---|
| 25 Dec 2026 | Claude | Restoring the folder structure, test workflow, `ARCHITECTURE.md`, fix for failed write-backs (server, dashboard, test), these README sections |
| | 22–24 Dec 2026 | Gemini, claude | Writing the original application code and documents | | Writing the original application code and documents |
