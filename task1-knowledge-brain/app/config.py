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


class BusinessSettings(BaseModel):
    name: str = "Brilliant Directories Tech Consulting"
    product_name: str = "Brilliant Directories"
    support_email: str = "support@bd-consulting.example"
    brand_voice: str = "Helpful, clear, concise, and professional."


class KnowledgeSourceSettings(BaseModel):
    name: str = "Brilliant Directories Solution Center"
    sitemap_url: str = "https://support.brilliantdirectories.com/support/sitemap.xml"
    allowed_url_prefix: str = "https://support.brilliantdirectories.com/support/solutions/articles/"
    daily_sync_hour_utc: int = 2
    crawl_delay_seconds: float = 0.5
    max_concurrency: int = 4
    max_retries: int = 3


class Settings(BaseModel):
    anthropic_api_key: str = Field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    groq_api_key: str = Field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    claude_fast_model: str = Field(
        default_factory=lambda: os.getenv("CLAUDE_FAST_MODEL", "claude-haiku-4-5-20251001")
    )
    claude_strong_model: str = Field(
        default_factory=lambda: os.getenv("CLAUDE_STRONG_MODEL", "claude-sonnet-4-5-20250929")
    )
    claude_vision_model: str = Field(
        default_factory=lambda: os.getenv("CLAUDE_VISION_MODEL", "claude-haiku-4-5-20251001")
    )
    groq_fast_model: str = Field(
        default_factory=lambda: os.getenv("GROQ_FAST_MODEL", "openai/gpt-oss-20b")
    )
    groq_strong_model: str = Field(
        default_factory=lambda: os.getenv("GROQ_STRONG_MODEL", "openai/gpt-oss-120b")
    )

    @property
    def active_provider(self) -> str:
        if self.anthropic_api_key:
            return "anthropic"
        if self.groq_api_key:
            return "groq"
        return "offline"

    @property
    def active_fast_model(self) -> str:
        return self.claude_fast_model if self.anthropic_api_key else self.groq_fast_model

    @property
    def active_strong_model(self) -> str:
        return self.claude_strong_model if self.anthropic_api_key else self.groq_strong_model
    api_key: str = Field(default_factory=lambda: os.getenv("KNOWLEDGE_BRAIN_API_KEY", "local-dev-token"))
    host: str = Field(default_factory=lambda: os.getenv("TASK1_HOST", "127.0.0.1"))
    port: int = Field(default_factory=lambda: int(os.getenv("TASK1_PORT", "8001")))
    db_path: Path = Field(
        default_factory=lambda: Path(os.getenv("TASK1_DB_PATH", str(TASK_ROOT / "data" / "knowledge_brain.db")))
    )
    crawl_delay_seconds: float = Field(
        default_factory=lambda: float(os.getenv("CRAWL_DELAY_SECONDS", "0.5"))
    )
    crawl_max_concurrency: int = Field(
        default_factory=lambda: int(os.getenv("CRAWL_MAX_CONCURRENCY", "4"))
    )
    usd_to_inr: float = Field(default_factory=lambda: float(os.getenv("USD_TO_INR", "84.0")))
    business: BusinessSettings = Field(default_factory=BusinessSettings)
    knowledge_source: KnowledgeSourceSettings = Field(default_factory=KnowledgeSourceSettings)


# Approximate per-million-token pricing (USD) for cost tracking and model comparison
MODEL_PRICING_USD_PER_MTOK: dict[str, dict[str, float]] = {
    "claude-haiku-4-5-20251001": {"input": 1.00, "output": 5.00},
    "claude-3-5-haiku-20241022": {"input": 0.80, "output": 4.00},
    "claude-sonnet-4-5-20250929": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-20250514": {"input": 3.00, "output": 15.00},
    "claude-3-7-sonnet-20250219": {"input": 3.00, "output": 15.00},
    "openai/gpt-oss-20b": {"input": 0.075, "output": 0.30},
    "openai/gpt-oss-120b": {"input": 0.15, "output": 0.60},
    "qwen/qwen3.8-27b": {"input": 0.20, "output": 0.60},
}


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pricing = MODEL_PRICING_USD_PER_MTOK.get(model)
    if pricing is None:
        if "haiku" in model.lower():
            pricing = {"input": 1.00, "output": 5.00}
        else:
            pricing = {"input": 3.00, "output": 15.00}
    return round(
        (input_tokens / 1_000_000) * pricing["input"]
        + (output_tokens / 1_000_000) * pricing["output"],
        6,
    )


def _load_yaml_config() -> dict[str, Any]:
    cfg_path = REPO_ROOT / "business_config.yaml"
    if not cfg_path.exists():
        return {}
    with cfg_path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    raw = _load_yaml_config()
    settings = Settings(
        business=BusinessSettings(**raw.get("business", {})),
        knowledge_source=KnowledgeSourceSettings(**raw.get("knowledge_source", {})),
    )
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    return settings
