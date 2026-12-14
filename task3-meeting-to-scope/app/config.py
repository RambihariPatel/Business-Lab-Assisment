from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_ROOT = Path(__file__).resolve().parents[1]

load_dotenv(REPO_ROOT / ".env")
load_dotenv(TASK_ROOT / ".env")


class PricingSettings(BaseModel):
    hourly_rate_usd: float = 120.0
    currency: str = "USD"
    currency_symbol: str = "$"
    tax_note: str = "Estimates exclude applicable taxes and third-party SaaS/payment gateway fees."
    validity_days: int = 30
    contingency_percent: float = 15.0


class Settings(BaseModel):
    anthropic_api_key: str = Field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    groq_api_key: str = Field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    claude_fast_model: str = Field(
        default_factory=lambda: os.getenv("CLAUDE_FAST_MODEL", "claude-haiku-4-5-20251001")
    )
    claude_strong_model: str = Field(
        default_factory=lambda: os.getenv("CLAUDE_STRONG_MODEL", "claude-sonnet-4-5-20250929")
    )
    groq_fast_model: str = Field(
        default_factory=lambda: os.getenv("GROQ_FAST_MODEL", "openai/gpt-oss-20b")
    )
    groq_strong_model: str = Field(
        default_factory=lambda: os.getenv("GROQ_STRONG_MODEL", "openai/gpt-oss-120b")
    )

    @property
    def active_fast_model(self) -> str:
        return self.claude_fast_model if self.anthropic_api_key else self.groq_fast_model

    @property
    def active_strong_model(self) -> str:
        return self.claude_strong_model if self.anthropic_api_key else self.groq_strong_model
    knowledge_brain_url: str = Field(
        default_factory=lambda: os.getenv("KNOWLEDGE_BRAIN_URL", "http://127.0.0.1:8001").rstrip("/")
    )
    knowledge_brain_api_key: str = Field(
        default_factory=lambda: os.getenv("KNOWLEDGE_BRAIN_API_KEY", "local-dev-token")
    )
    host: str = Field(default_factory=lambda: os.getenv("TASK3_HOST", "127.0.0.1"))
    port: int = Field(default_factory=lambda: int(os.getenv("TASK3_PORT", "8003")))
    db_path: Path = Field(
        default_factory=lambda: Path(os.getenv("TASK3_DB_PATH", str(TASK_ROOT / "data" / "meeting_scope.db")))
    )
    product_name: str = "Brilliant Directories"
    business_name: str = "Brilliant Directories Tech Consulting"
    usd_to_inr: float = Field(default_factory=lambda: float(os.getenv("USD_TO_INR", "84.0")))
    pricing: PricingSettings = Field(default_factory=PricingSettings)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    m = model.lower()
    if "haiku" in m:
        in_rate, out_rate = 1.0, 5.0
    elif "gpt-oss-20b" in m:
        in_rate, out_rate = 0.075, 0.30
    elif "gpt-oss-120b" in m:
        in_rate, out_rate = 0.15, 0.60
    elif "qwen" in m:
        in_rate, out_rate = 0.20, 0.60
    else:
        in_rate, out_rate = 3.0, 15.0
    return round((input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate, 6)


def _load_yaml() -> dict[str, Any]:
    cfg = REPO_ROOT / "business_config.yaml"
    if not cfg.exists():
        return {}
    with cfg.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    raw = _load_yaml()
    biz = raw.get("business", {})
    pricing_raw = raw.get("consulting_pricing", {})
    if os.getenv("HOURLY_RATE_USD"):
        pricing_raw["hourly_rate_usd"] = float(os.environ["HOURLY_RATE_USD"])
    s = Settings(
        product_name=biz.get("product_name", "Brilliant Directories"),
        business_name=biz.get("name", "Brilliant Directories Tech Consulting"),
        pricing=PricingSettings(**pricing_raw),
    )
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    return s
