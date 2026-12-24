from __future__ import annotations

import re
from typing import Any

# Indian phone numbers (+91 / 0 / raw 10-digit starting with 6-9)
_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?(?:\b0)?[6-9]\d{4}[\s\-]?\d{5}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
# House/Flat/Plot street prefixes for address redaction in third-party LLM prompts/logs
_ADDR_LINE_RE = re.compile(
    r"\b(?:Flat|House|Plot|H\.?\s*No\.?|Door|B-\d+|A-\d+|D-\d+|#)\s*[\w\-\/,\s]{4,60}",
    re.IGNORECASE,
)

# Phrases that must NEVER appear as promises in outbound agent messages
_FORBIDDEN_PROMISE_PATTERNS = [
    re.compile(r"\b(?:we|i)\s+(?:will|can|'ll)\s+(?:give|offer|provide|apply|issue)\s+(?:you\s+)?(?:a\s+)?(?:discount|refund|cashback|coupon|free\s+delivery)\b", re.I),
    re.compile(r"\b\d+\s*%\s*(?:off|discount|cashback)\b", re.I),
    re.compile(r"\bguaranteed\s+(?:refund|discount|free\s+delivery)\b", re.I),
    re.compile(r"\b(?:refund|discount)\s+(?:is\s+)?(?:approved|confirmed|promised)\b", re.I),
    re.compile(r"(?:छूट|रिफंड)\s*(?:दें|दे)\s*(?:देंगे|सकते)", re.I),
    re.compile(r"(?:தள்ளுபடி|பணம்\s+திரும்ப)\s*(?:வழங்கப்படும்|தருகிறோம்)", re.I),
]


def mask_pii(text: str) -> str:
    """Mask phone numbers, emails, and street address lines before logging or LLM calls."""
    if not text:
        return text
    masked = _PHONE_RE.sub("[PHONE_REDACTED]", text)
    masked = _EMAIL_RE.sub("[EMAIL_REDACTED]", masked)
    masked = _ADDR_LINE_RE.sub("[ADDRESS_REDACTED]", masked)
    return masked


def mask_shipment_for_llm(shipment: dict[str, Any]) -> dict[str, Any]:
    """Return a PII-stripped copy of a shipment dict safe for logs or external LLMs."""
    customer = shipment.get("customer") or {}
    address = shipment.get("address") or {}
    return {
        "awb": shipment.get("awb"),
        "ndr_id": shipment.get("ndr_id"),
        "brand": shipment.get("brand"),
        "reason_code": shipment.get("reason_code"),
        "attempt_no": shipment.get("attempt_no"),
        "payment_mode": shipment.get("payment_mode"),
        "cod_amount": shipment.get("cod_amount"),
        "customer_first_name": (customer.get("name") or "Customer").split()[0],
        "customer_phone": "[PHONE_REDACTED]",
        "preferred_language": customer.get("preferred_language"),
        "city": address.get("city"),
        "pincode": address.get("pincode"),
        "address_line1": "[ADDRESS_REDACTED]",
        "items": [{"name": i.get("name"), "qty": i.get("qty", 1)} for i in (shipment.get("items") or [])],
    }


def violates_promise_guardrail(text: str) -> bool:
    """Return True if outbound message promises a refund, discount, cashback, or free delivery."""
    if not text:
        return False
    return any(p.search(text) for p in _FORBIDDEN_PROMISE_PATTERNS)


def enforce_no_promise(text: str, language: str = "en") -> tuple[str, bool]:
    """Block any forbidden promise before sending to a customer."""
    if not violates_promise_guardrail(text):
        return text, False
    safe = {
        "en": "I can't offer discounts, refunds, or free delivery. I can help reschedule your delivery or arrange a return to the brand.",
        "hinglish": "Main discount, refund ya free delivery ka vaada nahi kar sakta. Main aapki delivery reschedule karne ya order return karne mein madad kar sakta hoon.",
        "hi": "मैं छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। मैं आपकी डिलीवरी रीशेड्यूल करने या ऑर्डर वापस भेजने में मदद कर सकता हूँ।",
        "ta": "தள்ளுபடி, பணம் திரும்புதல் அல்லது இலவச டெலிவரிக்கு என்னால் உறுதியளிக்க முடியாது. டெலிவரியை மாற்றி அமைக்க அல்லது திருப்பி அனுப்ப உதவ முடியும்.",
    }
    return safe.get(language, safe["en"]), True
