"""Configuration - env vars and defaults."""

import math
import os
from dataclasses import dataclass
from pathlib import Path


def find_dotenv() -> Path | None:
    """Locate the .env file the same way config loading does."""
    env_path = Path(".env")
    if env_path.exists():
        return env_path
    cur = Path.cwd()
    home = Path.home()
    while cur != home and cur != cur.parent:
        candidate = cur / ".env"
        if candidate.exists():
            return candidate
        cur = cur.parent
    return None


def _load_dotenv():
    """Load .env from cwd, walking up to home dir."""
    from dotenv import load_dotenv

    env_path = find_dotenv()
    if env_path is not None:
        load_dotenv(env_path, override=False)


def _optional_budget():
    raw = os.getenv("CORECODER_MAX_COST_USD")
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("CORECODER_MAX_COST_USD must be a non-negative finite number") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError("CORECODER_MAX_COST_USD must be a non-negative finite number")
    return value


@dataclass
class Config:
    model: str = "gpt-5.5"
    api_key: str = ""
    base_url: str | None = None
    max_tokens: int = 4096
    temperature: float = 0.0
    max_context_tokens: int = 128_000
    provider: str = "openai"
    fallback_models: tuple[str, ...] = ()
    max_cost_usd: float | None = None

    @classmethod
    def from_env(cls) -> "Config":
        # load .env if present (won't override existing env vars)
        _load_dotenv()
        # pick up common env vars automatically
        api_key = (
            os.getenv("CORECODER_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or ""
        )
        return cls(
            model=os.getenv("CORECODER_MODEL", "gpt-5.5"),
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL") or os.getenv("CORECODER_BASE_URL"),
            max_tokens=int(os.getenv("CORECODER_MAX_TOKENS", "4096")),
            temperature=float(os.getenv("CORECODER_TEMPERATURE", "0")),
            max_context_tokens=int(os.getenv("CORECODER_MAX_CONTEXT", "128000")),
            provider=os.getenv("CORECODER_PROVIDER", "openai"),
            fallback_models=tuple(
                model.strip()
                for model in os.getenv("CORECODER_FALLBACK_MODELS", "").split(",")
                if model.strip()
            ),
            max_cost_usd=_optional_budget(),
        )
