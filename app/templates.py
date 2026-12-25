from __future__ import annotations

from typing import Any

# Tone prefixes by brand config (G2)
_TONE_GREETING = {
    "casual": {"en": "Hey", "hinglish": "Hi", "hi": "नमस्ते", "ta": "வணக்கம்"},
    "friendly": {"en": "Hi", "hinglish": "Namaste", "hi": "नमस्ते", "ta": "வணக்கம்"},
    "warm_professional": {"en": "Hello", "hinglish": "Namaste", "hi": "नमस्ते", "ta": "வணக்கம்"},
    "professional": {"en": "Hello", "hinglish": "Namaste", "hi": "नमस्ते", "ta": "வணக்கம்"},
}

_SLOT_LABELS = {
    "morning": {"en": "morning", "hinglish": "subah", "hi": "सुबह", "ta": "காலை"},
    "afternoon": {"en": "afternoon", "hinglish": "dopahar", "hi": "दोपहर", "ta": "மதியம்"},
    "evening": {"en": "evening", "hinglish": "shaam", "hi": "शाम", "ta": "மாலை"},
}

_DAY_LABELS = {
    0: {"en": "today", "hinglish": "aaj", "hi": "आज", "ta": "இன்று"},
    1: {"en": "tomorrow", "hinglish": "kal", "hi": "कल", "ta": "நாளை"},
    2: {"en": "day after tomorrow", "hinglish": "parso", "hi": "परसों", "ta": "நாளை மறுநாள்"},
    3: {"en": "in 3 days", "hinglish": "3 din baad", "hi": "3 दिन बाद", "ta": "3 நாட்களில்"},
}


def _l(mapping: dict[str, str], lang: str) -> str:
    return mapping.get(lang, mapping["en"])


def greeting_message(
    *,
    reason_code: str,
    brand: str,
    awb: str,
    cod_amount: float,
    lang: str,
    tone: str = "friendly",
) -> str:
    hi = _l(_TONE_GREETING.get(tone, _TONE_GREETING["friendly"]), lang)
    amt = int(cod_amount) if float(cod_amount).is_integer() else cod_amount

    if reason_code == "ADDRESS_ISSUE":
        return _l(
            {
                "en": f"{hi}! We couldn't deliver your {brand} order ({awb}) due to an address issue. Please share your complete house/flat number, nearby landmark, and 6-digit pincode.",
                "hinglish": f"{hi}! Aapka {brand} order ({awb}) address issue ki wajah se deliver nahi ho paaya. Please apna house/flat number, landmark aur 6-digit pincode bhej dijiye.",
                "hi": f"{hi}! पते की समस्या के कारण आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो पाया। कृपया पूरा मकान/फ्लैट नंबर, पास का लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
                "ta": f"{hi}! முகவரி சிக்கலால் உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி செய்ய முடியவில்லை. உங்கள் வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
            },
            lang,
        )
    if reason_code == "COD_NOT_READY":
        return _l(
            {
                "en": f"{hi}! Delivery of your {brand} COD order ({awb}, ₹{amt}) failed as cash wasn't ready. Would you like to pay online (UPI link), reschedule (today–3 days, morning/afternoon/evening), or return the order?",
                "hinglish": f"{hi}! Aapka {brand} COD order ({awb}, ₹{amt}) cash ready na hone ki wajah se deliver nahi hua. Kya aap online (UPI link) pay karna chahenge, naya slot schedule karein, ya return karein?",
                "hi": f"{hi}! नकद उपलब्ध न होने के कारण आपका {brand} COD ऑर्डर ({awb}, ₹{amt}) डिलीवर नहीं हो सका। क्या आप ऑनलाइन (UPI लिंक) भुगतान करना चाहते हैं, नया स्लॉट चुनें, या ऑर्डर वापस करें?",
                "ta": f"{hi}! பணம் தயாராக இல்லாததால் உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{amt}) டெலிவரி ஆகவில்லை. ஆன்லைனில் (UPI) செலுத்தவா, மறு-டெலிவரி நேரம் அமைக்கவா, அல்லது திருப்பி அனுப்பவா?",
            },
            lang,
        )
    if reason_code == "CUSTOMER_REFUSED":
        return _l(
            {
                "en": f"{hi}! Our courier noted that you declined your {brand} order ({awb}). Would you like us to re-attempt delivery (pick a day & slot) or confirm returning it to the brand?",
                "hinglish": f"{hi}! Courier ne note kiya ki aapne {brand} order ({awb}) lene se mana kar diya. Kya aap dubara delivery karwana chahenge ya order cancel/return karein?",
                "hi": f"{hi}! कूरियर ने दर्ज किया कि आपने {brand} ऑर्डर ({awb}) लेने से मना किया। क्या आप दोबारा डिलीवरी चाहते हैं या इसे वापस भेज दें?",
                "ta": f"{hi}! நீங்கள் {brand} ஆர்டரை ({awb}) வாங்க மறுத்ததாக பதிவாகியுள்ளது. மீண்டும் டெலிவரி செய்யவா அல்லது திருப்பி அனுப்பவா?",
            },
            lang,
        )
    if reason_code == "FUTURE_DELIVERY_REQUESTED":
        return _l(
            {
                "en": f"{hi}! You requested a later delivery for your {brand} order ({awb}). Which day (today–3 days ahead, no Sundays) and slot (morning/afternoon/evening) works best?",
                "hinglish": f"{hi}! Aapne {brand} order ({awb}) ki delivery baad mein rakhne ko kaha tha. Kaunsa din (aaj se 3 din tak, Sunday nahi) aur slot (subah/dopahar/shaam) sahi rahega?",
                "hi": f"{hi}! आपने {brand} ऑर्डर ({awb}) की डिलीवरी बाद में कराने का अनुरोध किया था। कौन सा दिन (आज से 3 दिन, रविवार छोड़कर) और समय (सुबह/दोपहर/शाम) ठीक रहेगा?",
                "ta": f"{hi}! உங்கள் {brand} ஆர்டரை ({awb}) பின்னர் டெலிவரி செய்ய கேட்டுள்ளீர்கள். எந்த நாள் (3 நாட்களுக்குள், ஞாயிறு இல்லை) மற்றும் நேரம் (காலை/மதியம்/மாலை) வசதியாக இருக்கும்?",
            },
            lang,
        )
    # Default: CUSTOMER_NOT_REACHABLE
    return _l(
        {
            "en": f"{hi}! We tried delivering your {brand} order ({awb}) but couldn't reach you. Please tell us a convenient day (today–3 days, no Sundays) and slot (morning/afternoon/evening), switch to online payment, or let us know if you want to return it.",
            "hinglish": f"{hi}! Humne aapka {brand} order ({awb}) deliver karne ki koshish ki par aapse contact nahi ho paaya. Please batayein kab delivery karein (aaj se 3 din tak, Sunday nahi; subah/dopahar/shaam), online pay karein, ya cancel/return karein.",
            "hi": f"{hi}! हमने आपका {brand} ऑर्डर ({awb}) डिलीवर करने की कोशिश की पर संपर्क नहीं हो पाया। कृपया बताएं कौन सा दिन (आज से 3 दिन, रविवार छोड़कर) और समय (सुबह/दोपहर/शाम) ठीक रहेगा, ऑनलाइन भुगतान करें, या वापस भेजें।",
            "ta": f"{hi}! உங்கள் {brand} ஆர்டரை ({awb}) டெலிவரி செய்ய முயற்சித்தோம் ஆனால் தொடர்பு கொள்ள முடியவில்லை. எந்த நாள் (3 நாட்களுக்குள், ஞாயிறு இல்லை) மற்றும் நேரம் (காலை/மதியம்/மாலை) வசதியாக இருக்கும், ஆன்லைன் கட்டணம், அல்லது திருப்பி அனுப்பவா?",
        },
        lang,
    )


def confirm_reattempt_msg(day_offset: int, date_str: str, slot: str, lang: str) -> str:
    day_lbl = _l(_DAY_LABELS.get(day_offset, _DAY_LABELS[1]), lang)
    slot_lbl = _l(_SLOT_LABELS.get(slot, _SLOT_LABELS["afternoon"]), lang)
    return _l(
        {
            "en": f"Got it! Please confirm re-attempt for {day_lbl} ({date_str}) in the {slot_lbl}. Reply YES to confirm.",
            "hinglish": f"Theek hai! Please confirm karein: delivery {day_lbl} ({date_str}), {slot_lbl} ko schedule karein? Confirm karne ke liye Haan likhein.",
            "hi": f"ठीक है! कृपया पुष्टि करें: {day_lbl} ({date_str}) को {slot_lbl} में डिलीवरी शेड्यूल करें? पुष्टि के लिए 'हाँ, सही है' लिखें।",
            "ta": f"சரி! உறுதிப்படுத்தவும்: {day_lbl} ({date_str}) {slot_lbl} நேரத்தில் டெலிவரி அமைக்கலாமா? உறுதி செய்ய 'ஆம், சரி' என பதில் அனுப்பவும்.",
        },
        lang,
    )


def confirm_address_msg(line1: str, landmark: str, pincode: str, lang: str) -> str:
    return _l(
        {
            "en": f"Please confirm your updated address: {line1}, Landmark: {landmark}, Pincode: {pincode}. Reply YES to confirm.",
            "hinglish": f"Please apna naya address confirm karein: {line1}, Landmark: {landmark}, Pincode: {pincode}. Confirm karne ke liye Haan sahi hai likhein.",
            "hi": f"कृपया नया पता पुष्टि करें: {line1}, लैंडमार्क: {landmark}, पिनकोड: {pincode}। पुष्टि के लिए 'हाँ, सही है' लिखें।",
            "ta": f"புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}, அடையாளம்: {landmark}, பின்கோடு: {pincode}. உறுதி செய்ய 'ஆம், சரி' என அனுப்பவும்.",
        },
        lang,
    )


def confirm_prepaid_msg(cod_amount: float, lang: str) -> str:
    amt = int(cod_amount) if float(cod_amount).is_integer() else cod_amount
    return _l(
        {
            "en": f"We'll switch your order to prepaid (₹{amt}) and ask our system to send a payment link. Please reply YES to confirm.",
            "hinglish": f"Hum aapka order prepaid (₹{amt}) par switch kar rahe hain aur payment link bhejenge. Confirm karne ke liye Haan sahi hai likhein.",
            "hi": f"हम आपका ऑर्डर प्रीपेड (₹{amt}) में बदल रहे हैं और भुगतान लिंक भेजेंगे। पुष्टि के लिए 'हाँ, सही है' लिखें।",
            "ta": f"உங்கள் ஆர்டரை ஆன்லைன் கட்டணமாக (₹{amt}) மாற்றி கட்டண இணைப்பை அனுப்புகிறோம். உறுதி செய்ய 'ஆம், சரி' என அனுப்பவும்.",
        },
        lang,
    )


def confirm_rto_msg(lang: str) -> str:
    return _l(
        {
            "en": "Understood, we won't insist. Please reply YES to confirm returning this order to the brand (RTO).",
            "hinglish": "Samajh gaya. Please confirm karein ki is order ko return (RTO) mark kar dein? Haan sahi hai likhein.",
            "hi": "समझ गया। कृपया पुष्टि करें कि इस ऑर्डर को वापस (RTO) भेज दें? 'हाँ, सही है' लिखें।",
            "ta": "புரிந்தது. இந்த ஆர்டரை திருப்பி அனுப்ப (RTO) உறுதி செய்கிறீர்களா? 'ஆம், சரி' என அனுப்பவும்.",
        },
        lang,
    )


def writeback_failed_msg(lang: str, awb: str) -> str:
    return _l(
        {
            "en": f"Sorry, I could not save your request for {awb}. It is not confirmed yet. I have passed it to our team to check.",
            "hinglish": f"Maaf kijiye, {awb} ki request save nahi ho payi. Yeh abhi confirm nahi hai. Maine ise hamari team ko bhej diya hai.",
            "hi": f"क्षमा करें, {awb} के लिए आपका अनुरोध सेव नहीं हो सका। यह अभी कन्फ़र्म नहीं है। मैंने इसे हमारी टीम को भेज दिया है।",
            "ta": f"மன்னிக்கவும், {awb} க்கான உங்கள் கோரிக்கையை சேமிக்க முடியவில்லை. இது இன்னும் உறுதி செய்யப்படவில்லை. எங்கள் குழுவிடம் அனுப்பியுள்ளேன்.",
        },
        lang,
    )


def done_message(outcome: dict[str, Any], lang: str, awb: str) -> str:
    act = outcome.get("action")
    if act == "reattempt":
        return _l(
            {
                "en": f"Done! Your re-attempt for {awb} is scheduled for {outcome.get('date')} ({outcome.get('slot')}). We'll update the courier app.",
                "hinglish": f"Ho gaya! Aapka order {awb} {outcome.get('date')} ({outcome.get('slot')}) ko re-attempt ke liye schedule ho gaya hai.",
                "hi": f"हो गया! आपका ऑर्डर {awb} {outcome.get('date')} ({outcome.get('slot')}) को दोबारा डिलीवरी के लिए शेड्यूल कर दिया गया है।",
                "ta": f"முடிந்தது! உங்கள் ஆர்டர் {awb} {outcome.get('date')} ({outcome.get('slot')}) மீண்டும் டெலிவரிக்கு பதிவு செய்யப்பட்டது.",
            },
            lang,
        )
    if act == "address_update":
        return _l(
            {
                "en": f"Done! Updated your address for {awb} (Pincode {outcome.get('pincode')}). The courier will use it on the next run.",
                "hinglish": f"Ho gaya! Aapka address ({outcome.get('pincode')}) update kar diya gaya hai. Agle run mein courier naye address par aayega.",
                "hi": f"हो गया! आपका नया पता ({outcome.get('pincode')}) अपडेट कर दिया गया है। अगली कोशिश नए पते पर होगी।",
                "ta": f"முடிந்தது! உங்கள் புதிய முகவரி ({outcome.get('pincode')}) புதுப்பிக்கப்பட்டது.",
            },
            lang,
        )
    if act == "prepaid":
        return _l(
            {
                "en": f"Done! Switched {awb} to prepaid. Our system is sending the payment link to your registered number shortly.",
                "hinglish": f"Ho gaya! Order {awb} prepaid par switch ho gaya hai. Payment link jaldi hi aapke number par aa jayega.",
                "hi": f"हो गया! ऑर्डर {awb} प्रीपेड में बदल दिया गया है। भुगतान लिंक जल्द ही आपके नंबर पर भेजा जाएगा।",
                "ta": f"முடிந்தது! ஆர்டர் {awb} ஆன்லைன் கட்டணமாக மாற்றப்பட்டது. கட்டண இணைப்பு விரைவில் அனுப்பப்படும்.",
            },
            lang,
        )
    return _l(
        {
            "en": f"Confirmed. Order {awb} has been marked for return (RTO). Thank you for letting us know.",
            "hinglish": f"Confirm ho gaya. Order {awb} return (RTO) ke liye mark kar diya gaya hai. Dhanyavaad.",
            "hi": f"पुष्टि हो गई। ऑर्डर {awb} को वापसी (RTO) के लिए दर्ज कर दिया गया है। धन्यवाद।",
            "ta": f"உறுதி செய்யப்பட்டது. ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) குறிக்கப்பட்டுள்ளது. நன்றி.",
        },
        lang,
    )


def reject_pincode_msg(bad_pin: str, reason: str, lang: str) -> str:
    return _l(
        {
            "en": f"Sorry, pincode {bad_pin} is invalid or not serviceable ({reason}). Please share a valid 6-digit pincode.",
            "hinglish": f"Maaf kijiye, pincode {bad_pin} valid ya serviceable nahi hai. Please sahi 6-digit pincode bhej dijiye.",
            "hi": f"माफ़ कीजिए, पिनकोड {bad_pin} अमान्य या अनसर्विसबल है। कृपया सही 6 अंकों का पिनकोड भेजें।",
            "ta": f"மன்னிக்கவும், பின்கோடு {bad_pin} செல்லுபடியாகாதது அல்லது சேவை இல்லை. சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        lang,
    )


def ask_missing_address_msg(lang: str) -> str:
    return _l(
        {
            "en": "Please share your full house/flat number, a nearby landmark, and the 6-digit pincode.",
            "hinglish": "Please apna poora house/flat number, ek landmark aur 6-digit pincode share karein.",
            "hi": "कृपया पूरा मकान/फ्लैट नंबर, पास का लैंडमार्क और 6 अंकों का पिनकोड बताएं।",
            "ta": "தயவுசெய்து உங்கள் முழு வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்.",
        },
        lang,
    )


def ask_missing_slot_msg(lang: str) -> str:
    return _l(
        {
            "en": "Which day (today–3 days ahead, no Sundays) and slot (morning, afternoon, or evening) would you prefer?",
            "hinglish": "Kaunsa din (aaj se 3 din tak, Sunday nahi) aur slot (subah, dopahar ya shaam) theek rahega?",
            "hi": "कौन सा दिन (आज से 3 दिन, रविवार छोड़कर) और समय (सुबह, दोपहर या शाम) ठीक रहेगा?",
            "ta": "எந்த நாள் (3 நாட்களுக்குள், ஞாயிறு இல்லை) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வசதியாக இருக்கும்?",
        },
        lang,
    )


def opt_out_msg(lang: str) -> str:
    return _l(
        {
            "en": "You've been opted out. You will not receive any further messages from us about this shipment.",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab aapko is order ke liye koi message nahi aayega.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस ऑर्डर के संबंध में आपको कोई संदेश नहीं भेजा जाएगा।",
            "ta": "நீங்கள் விலகியுள்ளீர்கள். இந்த ஆர்டர் தொடர்பாக இனி செய்திகள் அனுப்பப்படாது.",
        },
        lang,
    )


def close_politely_msg(lang: str, ops_contact: str) -> str:
    return _l(
        {
            "en": f"I'm sorry for the inconvenience. I'll close this chat politely now—if you need help later, please reach our support team at {ops_contact}.",
            "hinglish": f"Asauvidha ke liye maafi chahte hain. Main yeh chat yahin band kar raha hoon. Madad ke liye aap hamari ops team se {ops_contact} par sampark kar sakte hain.",
            "hi": f"असुविधा के लिए क्षमा चाहते हैं। मैं यह चैट अभी समाप्त कर रहा हूँ। किसी भी सहायता के लिए हमारी टीम से {ops_contact} पर संपर्क करें।",
            "ta": f"சிரமத்திற்கு வருந்துகிறோம். இந்த உரையாடலை இத்துடன் முடித்துக் கொள்கிறேன். உதவிக்கு {ops_contact} என்ற எண்ணைத் தொடர்பு கொள்ளவும்.",
        },
        lang,
    )


def no_promise_msg(lang: str) -> str:
    return _l(
        {
            "en": "I can't offer any discounts, refunds, or free delivery. Would you like to schedule a re-attempt or return the order instead?",
            "hinglish": "Main discount, refund ya free delivery ka vaada nahi kar sakta. Kya aap re-attempt schedule karna chahenge ya order return karein?",
            "hi": "मैं छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। क्या आप दोबारा डिलीवरी शेड्यूल करना चाहते हैं या ऑर्डर वापस करें?",
            "ta": "தள்ளுபடி, பணம் திரும்புதல் அல்லது இலவச டெலிவரிக்கு என்னால் உறுதியளிக்க முடியாது. மீண்டும் டெலிவரி அமைக்கவா அல்லது திருப்பி அனுப்பவா?",
        },
        lang,
    )


def redirect_msg(lang: str) -> str:
    return _l(
        {
            "en": "I can only help with your failed delivery right now. Please share a preferred slot, updated address, or let us know if you'd like to pay online or return the order.",
            "hinglish": "Main abhi sirf aapki pending delivery mein madad kar sakta hoon. Please slot, naya address, online payment ya return bata dijiye.",
            "hi": "मैं अभी केवल आपकी लंबित डिलीवरी में मदद कर सकता हूँ। कृपया स्लॉट, नया पता, ऑनलाइन भुगतान या वापसी के बारे में बताएं।",
            "ta": "இப்போது உங்கள் டெலிவரி தொடர்பாக மட்டுமே உதவ முடியும். நேரம், புதிய முகவரி, ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புவதைத் தெரிவிக்கவும்.",
        },
        lang,
    )


def reminder_msg(awb: str, brand: str, lang: str) -> str:
    return _l(
        {
            "en": f"Quick reminder about your {brand} order ({awb}). Please reply with your preferred delivery slot, corrected address, online payment request, or return confirmation. (This is our only reminder.)",
            "hinglish": f"Chhota reminder: aapke {brand} order ({awb}) ke liye reply nahi mila. Please slot, naya address, online payment ya return bata dein. (Yeh aakhiri reminder hai.)",
            "hi": f"एक अनुस्मारक: आपके {brand} ऑर्डर ({awb}) के लिए उत्तर प्रतीक्षित है। कृपया पसंदीदा स्लॉट, सही पता, ऑनलाइन भुगतान या वापसी बताएं। (यह हमारा एकमात्र अनुस्मारक है।)",
            "ta": f"சிறு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({awb}) தொடர்பாக பதில் கிடைக்கவில்லை. நேரம், முகவரி, ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புவதைத் தெரிவிக்கவும். (இது ஒரே நினைவூட்டல் மட்டுமே.)",
        },
        lang,
    )
