# Architecture

Dellivery NDR Rescue is an agent that follows up on failed cash-on-delivery shipments in English, Hinglish, Hindi and Tamil, and records the agreed outcome in the delivery system (TMS).

## Diagram

The project currently has **two separate paths**. The dashboard is not connected to the Python server.

```mermaid
flowchart TD
    subgraph Browser
        UI[Dashboard: app/static/index.html<br/>own JavaScript conversation logic]
        LS[(localStorage)]
        UI --> LS
    end

    subgraph Server[FastAPI server: app/main.py]
        API[Eval hooks and /api routes]
        AG[agent.py<br/>conversation states]
        NLU[nlu.py<br/>rules, optional LLM fallback]
        SAFE[pii.py<br/>masking, no-promise check]
        CL[tms_client.py<br/>retries, rate limit, idempotency]
        DB[(SQLite)]
        API --> AG
        AG --> NLU
        AG --> SAFE
        AG --> DB
        AG --> CL
    end

    TMS[Dellivery TMS sandbox]
    UI -->|direct calls| TMS
    CL --> TMS
```

## Conversation flow (server)

1. A conversation starts from an NDR with a greeting based on the failure reason.
2. Each customer message is checked in this order: STOP, abuse, confirmation, discount or refund request, address, prepaid, return, new delivery slot.
3. A new slot, address, prepaid switch or return is **confirmed with the customer before it is written** to the TMS. A STOP request is written at once.
4. Delivery dates that fall on a Sunday are moved. Pincodes are checked before an address is confirmed.
5. With no reply, one reminder is sent, then the case goes to the ops team.

## Data model (SQLite)

| Table | Holds |
|---|---|
| `conversations` | shipment (AWB), brand, reason, language, status, state, customer details, pending and final outcome, cost |
| `messages` | sender, original text, masked copy |
| `timeline_events` | audit trail for each shipment |
| `opt_outs` | customers who sent STOP |
| `writeback_ledger` | idempotency key, action, payload, TMS response |

The TMS API key is stored in SQLite only as a hash. Keys supplied through the eval hooks are kept in server memory.

## TMS integration

- Token-bucket limit of 30 requests per minute, and `Retry-After` is honoured on 429.
- Retries with exponential backoff on 429, 500, 502, 503, 504, timeouts and dropped connections.
- Each write carries an `Idempotency-Key` built from the shipment, action and payload, so a retry does not book twice.
- The open NDR list is read page by page.

## Safety

- Phone numbers, emails and common address prefixes are masked in log copies and before any LLM call.
- Discount and refund requests are refused; ops replies are checked for such promises.
- After STOP, no further messages are sent.

## Trade-offs

| Choice | Benefit | Cost |
|---|---|---|
| Rule-based language understanding, LLM off by default | cheap, predictable, testable | may miss phrasing not covered by the rules |
| SQLite | no setup | on Vercel it lives in `/tmp` and can be lost at any time |
| Dashboard logic in the browser | works without the server | duplicates the server logic and does not share its data |

## Known limitations

- The dashboard is not connected to the server, so its conversations do not appear in `/api/metrics`.
- If a TMS write fails after all retries, the conversation is still marked resolved and the customer gets the success message.
- The rate limit applies to each TMS client instance, and the server creates a new one per request, so it is not a global limit.
- The ops console and `/api` routes have no login.
- Conversation keys held in memory do not survive a restart.

## Test results (25 Dec 2026, GitHub Actions, mock TMS)

- Smoke tests: 6 of 6 passed.
- Sample conversations: 300 of 300 correct; 224 of 224 write-backs verified; 11 of 11 invalid pincodes rejected; 0 promise violations.

These samples were available during development, so results on unseen conversations may be lower. The tests cover the Python server, not the dashboard's JavaScript.
