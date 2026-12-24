# Dellivery NDR Rescue — Discovery Note

**Prepared by:** Forward Deployed Engineer (5-day pilot placement)  
**Stakeholders:** Ritu Malhotra (Head of Last-Mile Ops), Karan (TMS Engineer), Fatima (NDR Desk Lead)

## 1. Problem & Today's Process

About **18%** of COD shipments across Dellivery's 2,000 D2C brands fail on the first delivery attempt (NDR). Today, a **40-person NDR desk in Gurugram** works off exported spreadsheets and calls customers manually:

- Only **~35%** of NDR customers are reached — often *after* the courier has already marked the shipment for Return-to-Origin (RTO).
- Each RTO costs the brand **₹150–₹200** in two-way freight, driving brand churn.
- In our 2,000-event pilot dataset, failure reasons break down as: `CUSTOMER_NOT_REACHABLE` (37.9%), `ADDRESS_ISSUE` (23.1%), `FUTURE_DELIVERY_REQUESTED` (13.5%), `CUSTOMER_REFUSED` (13.3%), and `COD_NOT_READY` (12.3%).
- Customers reply in **English**, **Hinglish** (Roman script across North India), **Hindi** (Devanagari script), and **Tamil** (Tamil Nadu).

## 2. Users & Needs

| User | Primary Goal | Key Friction Today |
| :--- | :--- | :--- |
| **End Customer** | Get their parcel without phone tag, in their preferred language | Missed calls, wrong landmarks/pincodes, no easy way to switch COD to UPI |
| **NDR Desk Agent (40 staff)** | Focus only on edge cases (angry customers, no-replies, ambiguous addresses) | Repetitive calling, spreadsheet juggling, zero visibility into chat history |
| **Ops Head (Ritu)** | Lower RTO rate, protect brand margins, keep rescue cost ≤ ₹10/shipment | Manual tracking, unapproved discount promises, late action |
| **TMS Engineering (Karan)** | Reliable integration without double-bookings or traffic spikes | 30 req/min rate limit, intermittent 500s, dropped webhooks, un-deduped retries |

## 3. Pilot Success Metrics (4-Week Target)

| Metric | Baseline | 4-Week Target |
| :--- | :--- | :--- |
| RTO rate (pilot brands) | 31% | **< 24%** |
| Re-attempt success rate | — | **> 70%** |
| Median time to resolve | Manual / next day | **< 2 hours** |
| First outreach latency | Hours / next day | **< 30 minutes** |
| Cost per rescued shipment | Manual calling labor | **≤ ₹10** (target < ₹1.50/rescue with hybrid NLU) |

## 4. Scope & Non-Scope

### In Scope (5-Day Pilot)
- Paginated TMS NDR polling (50/page) with 30 RPM rate limiting, retry/backoff, and `Idempotency-Key` write-backs.
- WhatsApp-style multilingual chat agent (English, Hinglish, Hindi, Tamil) tailored by failure reason and brand config (`config/brands.json`).
- Structured outcome collection & confirmation: re-attempt slot (0–3 days ahead, no Sundays, morning/afternoon/evening), address correction with landmark + pincode validation, COD→prepaid switch, and confirmed RTO.
- Exactly **one reminder** on no-reply, then handoff to ops. Polite closure on abuse. Permanent opt-out on `STOP`.
- Ops console with live filterable list, conversation viewer, human takeover, shipment timeline, and live metrics.
- Eval harness over all 300 sample conversations with outcome accuracy and ₹ cost per rescue.

### Out of Scope (Non-Scope)
- Payment gateway checkout inside chat (TMS sends the prepaid payment link).
- Issuing refunds, discounts, cashback, or free-delivery promises.
- Replacing the courier app or migrating the legacy TMS infrastructure.
- Outbound voice calling or multi-message drip campaigns beyond the single reminder.
- Modifying courier hub routing or SLA penalty rules.

## 5. Key Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **Double-booked re-attempts** when TMS drops a response after succeeding | Courier penalized; duplicate dispatch | Deterministic `Idempotency-Key` header per `(awb, ndr_id, action, payload_hash)` + local write-back ledger |
| **TMS 500s & 30 RPM limit** | Delayed outreach or API lockout | Token-bucket limiter (≤ 30 req/min), exponential backoff with jitter, paginated polling fallback |
| **Invalid/unserviceable pincodes** | Failed re-attempt and wasted freight | Format + TMS pincode serviceability check *before* address write-back; prompt customer to correct |
| **PII leakage to LLM providers** | Legal/compliance violation | Regex PII scrubber masks phone numbers, emails, and street addresses in all logs and LLM prompts |
| **Unauthorized promises** (discounts/refunds) | Brand bills Dellivery | Hard output guardrail + policy refusal templates offering only re-attempt or return |
| **Spam / opt-out violations** | Legal exposure & angry customers | Hard `STOP` check triggers TMS opt-out + permanent local block; max 1 reminder per NDR |
| **High AI cost per rescue** | Finance escalation (> ₹10/rescue) | Deterministic multilingual NLU handles routine flows at near-₹0; optional masked LLM fallback only for ambiguous inputs |
