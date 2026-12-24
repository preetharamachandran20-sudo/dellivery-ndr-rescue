from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Settings:
    def __init__(self) -> None:
        self.tms_base_url: str = os.getenv(
            "TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
        ).rstrip("/")
        self.tms_api_key: str = os.getenv("TMS_API_KEY", "")
        self.tms_rate_limit_per_min: int = int(os.getenv("TMS_RATE_LIMIT_PER_MIN", "30"))
        self.tms_timeout_seconds: float = float(os.getenv("TMS_TIMEOUT_SECONDS", "12"))
        self.tms_max_retries: int = int(os.getenv("TMS_MAX_RETRIES", "4"))
        self.enable_eval_hooks: bool = os.getenv("ENABLE_EVAL_HOOKS", "true").lower() in (
            "1",
            "true",
            "yes",
        )
        db_raw = os.getenv("DATABASE_PATH", "data/ndr_rescue.db")
        self.database_path: Path = Path(db_raw) if os.path.isabs(db_raw) else (BASE_DIR / db_raw)
        self.llm_enabled: bool = os.getenv("LLM_ENABLED", "false").lower() in (
            "1",
            "true",
            "yes",
        )
        self.openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
        self.openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.brands_config_path: Path = BASE_DIR / "config" / "brands.json"
        # WhatsApp Business utility message cost estimate in INR (India session avg)
        self.whatsapp_msg_cost_inr: float = float(os.getenv("WHATSAPP_MSG_COST_INR", "0.35"))
        # Average LLM call cost in INR when LLM fallback is invoked (gpt-4o-mini)
        self.llm_call_cost_inr: float = float(os.getenv("LLM_CALL_COST_INR", "0.04"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def _load_brands() -> dict[str, dict[str, Any]]:
    path = get_settings().brands_config_path
    if not path.exists():
        return {
            "default": {
                "tone": "friendly",
                "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
                "languages": ["en", "hinglish", "hi", "ta"],
                "ops_contact": "+91-1800-DEL-HELP",
                "max_reminders": 1,
            }
        }
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def get_brand_config(brand: str | None) -> dict[str, Any]:
    brands = _load_brands()
    default_cfg = dict(brands.get("default", {}))
    if brand and brand in brands:
        merged = dict(default_cfg)
        merged.update(brands[brand])
        return merged
    return default_cfg


def list_brand_configs() -> dict[str, dict[str, Any]]:
    return _load_brands()
