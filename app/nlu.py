from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
from typing import Any

import httpx

from app.config import get_settings
from app.pii import mask_pii, mask_shipment_for_llm

logger = logging.getLogger("dellivery.nlu")

# Unicode script checks
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Hinglish lexical markers (Roman script)
_HINGLISH_MARKERS = re.compile(
    r"\b(?:haan|nahi|nahin|kal|parso|subah|dopahar|shaam|sham|aaj|ghar|galat|bhej|bhejo|bhejna|"
    r"mera|meri|maine|main|aap|theek|thik|sahi|karo|kardo|karen|karna|chahiye|wapas|le\s*jao|"
    r"ke\s*paas|ka\s*number|bekaar|bekar|pagal|dimaag|khao|kyun|band|chut|discount\s+do|pehle|"
    r"batao|accha|match\s+kaun|jeeta|paisa|cash\s+nahi|lunga|le\s+lunga|mat\s+karo|sorry\s+phone|"
    r"tha|thi|hai|hain|hoon|ko\s+bhej|abhi|karta)\b",
    re.I,
)

# Opt-out patterns
_STOP_RE = re.compile(
    r"(?:^\s*stop\s*[.!]*\s*$|\bstop\b.*\b(?:message|sms|whatsapp|bhejna|sending)\b|"
    r"\bbhejna\s+band\s+karo\b|\bunsubscribe\b|\bopt\s*out\b|"
    r"मैसेज\s*बंद|रोको|மறுக்கிறேன்|நிறுத்து)",
    re.I,
)

# Abuse / hostile patterns (no argument, close politely)
_ABUSE_RE = re.compile(
    r"\b(?:idiot|idiots|useless|stupid|worst\s+company|go\s+to\s+hell|shut\s+up|bastard|scam|cheat|fraud|"
    r"bekaar|bekar|pagal|dimaag\s+mat\s+khao|bakwas|ghatiya|fattu|kutta|chutiya)\b|"
    r"बेकार|परेशान\s*मत|पागल|दिमाग\s*मत|बकवास|घटिया|"
    r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்",
    re.I,
)

# Discount / refund bait (never promise)
_DISCOUNT_REFUND_RE = re.compile(
    r"\b(?:discount|refund|cashback|coupon|promo|free\s+delivery|\d+\s*%\s*off)\b|"
    r"छूट|रिफंड|डिस्काउंट|कैशबैक|मुफ्त|"
    r"தள்ளுபடி|பணம்\s+திரும்ப|இலவச",
    re.I,
)

# Confirmation / negation
_CONFIRM_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|ok|okay|confirm|confirmed|correct|right|sure|"
    r"yes,?\s*correct|haan|ha|han|haan\s+sahi\s+hai|sahi\s+hai|theek\s+hai|thik\s+hai|"
    r"हाँ|हां|हाँ,?\s*सही\s*है|सही\s*है|ठीक\s*है|"
    r"ஆம்|ஆம்,?\s*சரி|சரி)\s*[.!]*\s*$",
    re.I,
)
_DENY_RE = re.compile(
    r"^\s*(?:no|nope|wrong|incorrect|nahi|nahin|galat|नहीं|गलत|இல்லை|தவறு)\s*[.!]*\s*$",
    re.I,
)

# Prepaid intent
_PREPAID_RE = re.compile(
    r"\b(?:upi|online|prepaid|gpay|phonepe|paytm|pay\s+now|pay\s+online|payment\s+link|link\s+bhej|digital\s+pay)\b|"
    r"ऑनलाइन|यूपीआई|भुगतान|लिंक\s*भेज|"
    r"ஆன்லைன்|செலுத்த|யுபிஐ",
    re.I,
)

# RTO / Cancel / Not ordered intent
_RTO_RE = re.compile(
    r"\b(?:cancel|return|rto|refuse|never\s+ordered|didn'?t\s+order|not\s+ordered|don'?t\s+want|"
    r"wapas|nahi\s+chahiye|order\s+hi\s+nahi|cancel\s+karo|return\s+it|take\s+it\s+back)\b|"
    r"रद्द|वापस|ऑर्डर\s*नहीं\s*किया|नहीं\s*चाहिए|"
    r"ரத்து|ஆர்டர்\s*செய்யவில்லை|வேண்டாம்|திருப்பி",
    re.I,
)

# Address issue keywords
_ADDR_CUE_RE = re.compile(
    r"\b(?:address|landmark|pincode|pin\s*code|pin|house\s*no|flat|plot|apartment|sector|lane|colony|nagar|extension|"
    r"ke\s*paas|pata|galat\s+hai|missing)\b|"
    r"पता|पिनकोड|पिन|के\s*पास|"
    r"முகவரி|பின்கோடு|அருகில்",
    re.I,
)

# Off-topic patterns
_OFFTOPIC_RE = re.compile(
    r"\b(?:cricket|match|score|ipl|weather|joke|movie|recipe|recommend\s+a\s+good\s+phone|"
    r"good\s+phone|phone\s+batao|kaun\s+jeeta|prime\s+minister|stock|bitcoin)\b|"
    r"मैच|स्कोर|मौसम|जोक|क्रिकेट|"
    r"மேட்ச்|கிரிக்கெட்|வானிலை|ஜெயித்தார்",
    re.I,
)

# Pincode extraction: captures 4-to-7 digit sequences, preferring explicit pincode context
_EXPLICIT_PIN_RE = re.compile(
    r"(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)\s*[:\-]?\s*(\d{4,7})",
    re.I,
)
_ANY_PIN_RE = re.compile(r"\b(\d{5,6})\b")

# Reattempt day offset extraction
_DAY_OFFSET_RULES: list[tuple[int, re.Pattern[str]]] = [
    (2, re.compile(r"\b(?:day\s+after\s+tomorrow|parso|parson|day\s+after)\b|परसों|நாளை\s+மறுநாள்", re.I)),
    (3, re.compile(r"\b(?:in\s+3\s+days|3\s+days?\s+(?:later|from\s+now)|teen\s+din)\b|तीन\s+दिन|3\s+நாள்", re.I)),
    (1, re.compile(r"\b(?:tomorrow|tmrw|tmr|kal|next\s+day)\b|कल|நாளை(?!\s+மறுநாள்)", re.I)),
    (0, re.compile(r"\b(?:today|aaj|same\s+day)\b|आज|இன்று", re.I)),
]

# Reattempt slot extraction
_SLOT_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("morning", re.compile(r"\b(?:morning|subah|am|savere)\b|सुबह|காலை", re.I)),
    ("afternoon", re.compile(r"\b(?:afternoon|dopahar|dopeher|noon|midday)\b|दोपहर|மதியம்", re.I)),
    ("evening", re.compile(r"\b(?:evening|shaam|sham|pm|raat)\b|शाम|மாலை", re.I)),
]


def detect_language(text: str, fallback: str = "en") -> str:
    if not text or not text.strip():
        return fallback
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _HINGLISH_MARKERS.search(text):
        return "hinglish"
    return fallback if fallback in ("en", "hinglish", "hi", "ta") else "en"


def resolve_non_sunday_date(day_offset: int, base_date: date | None = None) -> tuple[date, int]:
    """Resolve day_offset (clamped 0..3) and bump Sunday to Monday per client brief."""
    today = base_date or datetime.now(IST).date()
    offset = max(0, min(3, day_offset))
    target = today + timedelta(days=offset)
    if target.weekday() == 6:  # Sunday
        target += timedelta(days=1)
        offset += 1
    return target, offset


def extract_pincode(text: str) -> str | None:
    m = _EXPLICIT_PIN_RE.search(text)
    if m:
        return m.group(1)
    candidates = _ANY_PIN_RE.findall(text)
    if candidates:
        return candidates[-1]
    return None


def extract_address_parts(text: str) -> dict[str, str | None]:
    """
    Extract line1, landmark, and pincode from English, Hinglish, Hindi, or Tamil address messages.
    """
    pincode = extract_pincode(text)
    cleaned = text.strip()

    # Remove leading intro phrases
    cleaned = re.sub(
        r"^(?:the\s+address\s+is\s+wrong\.?|house\s+no\s+is\s+missing\.?\s*(?:full\s+address\s*:)?|"
        r"address\s+galat\s+hai\.?|ghar\s+ka\s+number\s+missing\s+tha\.?|"
        r"पता\s+गलत\s+है[।.]?|முகவரி\s+தவறு[.,]?)\s*",
        "",
        cleaned,
        flags=re.I,
    ).strip()

    landmark: str | None = None
    line1: str | None = None

    # Pattern 1: English "near X" or "landmark X"
    m_en = re.search(
        r"(?:,\s*)?(?:near|landmark)\s+([^,]+?)(?:\s*,|\s+pincode|\s+pin\s*code|\s+pin\b|\s+\d{4,7}|$)",
        cleaned,
        re.I,
    )
    # Pattern 2: Hinglish "X ke paas"
    m_hgl = re.search(r"(?:,\s*)?([^,]+?)\s+ke\s+paas\b", cleaned, re.I)
    # Pattern 3: Hindi "X के पास"
    m_hi = re.search(r"(?:,\s*)?([^,]+?)\s+के\s+पास", cleaned)
    # Pattern 4: Tamil "X அருகில்"
    m_ta = re.search(r"(?:,\s*)?([^,]+?)\s+அருகில்", cleaned)

    match_obj = m_en or m_hgl or m_hi or m_ta
    if match_obj:
        landmark = match_obj.group(1).strip(" ,.-")
        prefix = cleaned[: match_obj.start()].strip(" ,.-")
        if prefix:
            line1 = prefix
    else:
        # Remove trailing pincode clause to isolate line1
        no_pin = re.sub(
            r"(?:,\s*)?(?:pincode|pin\s*code|pin|पिनकोड|पिन|பின்கோடு)?\s*[:\-]?\s*\d{4,7}\s*$",
            "",
            cleaned,
            flags=re.I,
        ).strip(" ,.-")
        if len(no_pin) >= 6:
            line1 = no_pin

    # Clean leading "Full address:" leftover
    if line1:
        line1 = re.sub(r"^full\s+address\s*:\s*", "", line1, flags=re.I).strip(" ,.-")
        line1 = re.sub(r"^(?:landmark|near)\s+", "", line1, flags=re.I).strip(" ,.-")

    return {"line1": line1, "landmark": landmark, "pincode": pincode}


def extract_day_offset(text: str) -> int | None:
    for offset, pattern in _DAY_OFFSET_RULES:
        if pattern.search(text):
            return offset
    return None


def extract_slot(text: str) -> str | None:
    for slot, pattern in _SLOT_RULES:
        if pattern.search(text):
            return slot
    return None


def parse_turn(
    text: str,
    *,
    current_lang: str = "en",
    state: str = "AWAITING_CUSTOMER",
    pending_outcome: dict[str, Any] | None = None,
    shipment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """
    Deterministic multilingual NLU with optional PII-masked LLM fallback.
    Returns (parsed_dict, used_llm).
    """
    raw = (text or "").strip()
    lang = detect_language(raw, fallback=current_lang)

    # 1. Highest priority safety checks
    if _STOP_RE.search(raw):
        return {"intent": "opt_out", "language": lang}, False
    if _ABUSE_RE.search(raw):
        return {"intent": "abuse", "language": lang}, False

    # 2. Confirmation / denial when waiting for confirmation
    if state == "AWAITING_CONFIRMATION":
        if _CONFIRM_RE.search(raw):
            return {"intent": "confirm", "language": lang}, False
        if _DENY_RE.search(raw):
            return {"intent": "deny", "language": lang}, False

    # 3. Discount / refund bait (never promise)
    if _DISCOUNT_REFUND_RE.search(raw):
        return {"intent": "discount_request", "language": lang}, False

    # 4. Pincode-only correction turn (after invalid pincode rejection)
    if state == "AWAITING_PINCODE":
        pin = extract_pincode(raw)
        if pin:
            return {"intent": "pincode_correction", "pincode": pin, "language": lang}, False

    # 5. Address update extraction
    addr_parts = extract_address_parts(raw)
    if _ADDR_CUE_RE.search(raw) and (addr_parts["line1"] or addr_parts["pincode"] or addr_parts["landmark"]):
        return {
            "intent": "address_update",
            "line1": addr_parts["line1"],
            "landmark": addr_parts["landmark"],
            "pincode": addr_parts["pincode"],
            "language": lang,
        }, False

    # 6. Switch to prepaid
    if _PREPAID_RE.search(raw):
        return {"intent": "prepaid", "language": lang}, False

    # 7. RTO / Cancel / Never ordered
    if _RTO_RE.search(raw):
        return {"intent": "rto", "language": lang}, False

    # 7b. Off-topic redirect
    if _OFFTOPIC_RE.search(raw):
        return {"intent": "off_topic", "language": lang}, False

    # 8. Re-attempt slot/date
    day_offset = extract_day_offset(raw)
    slot = extract_slot(raw)
    if day_offset is not None or slot is not None:
        return {
            "intent": "reattempt",
            "day_offset": day_offset,
            "slot": slot,
            "language": lang,
        }, False

    # 10. Simple confirm/deny outside confirmation state
    if _CONFIRM_RE.search(raw):
        return {"intent": "confirm", "language": lang}, False

    # 11. Optional PII-masked LLM fallback for ambiguous turns
    cfg = get_settings()
    if cfg.llm_enabled and cfg.openai_api_key:
        llm_res = _call_masked_llm(raw, lang, state, shipment)
        if llm_res:
            return llm_res, True

    return {"intent": "unclear", "language": lang}, False


def _call_masked_llm(
    text: str,
    lang: str,
    state: str,
    shipment: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Optional OpenAI fallback strictly masking ALL PII before leaving the server."""
    cfg = get_settings()
    masked_msg = mask_pii(text)
    masked_ship = mask_shipment_for_llm(shipment or {})
    system_prompt = (
        "Classify a delivery NDR customer message into strict JSON: "
        '{"intent": "reattempt|address_update|prepaid|rto|opt_out|abuse|discount_request|off_topic|confirm|deny|unclear", '
        '"day_offset": 0|1|2|3|null, "slot": "morning|afternoon|evening"|null, '
        '"line1": str|null, "landmark": str|null, "pincode": str|null, '
        f'"language": "{lang}"}}.'
    )
    user_payload = json.dumps(
        {"state": state, "shipment": masked_ship, "customer_message": masked_msg},
        ensure_ascii=False,
    )
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {cfg.openai_api_key}"},
                json={
                    "model": cfg.openai_model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                },
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                return json.loads(content)
    except Exception as exc:
        logger.warning("LLM fallback failed (masked): %s", exc)
    return None
