"""Configuration - saved provider defaults, env vars and defaults."""

import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

CONFIG_FILE = Path.home() / ".corecoder" / "config.json"


class ProviderConfigError(ValueError):
    """Saved provider defaults are unreadable or invalid."""


def _model_name(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value.strip()):
        raise ProviderConfigError("provider config model must be a non-empty name without whitespace")
    return value.strip()


def _provider_name(value: object) -> str:
    if not isinstance(value, str) or value not in {"openai", "litellm"}:
        raise ProviderConfigError("provider config provider must be 'openai' or 'litellm'")
    return value


def _base_url(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ProviderConfigError("provider config base URL must be an absolute http(s) URL or null")
    try:
        parts = urlsplit(value.strip())
        valid = (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
        )
        if valid:
            _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise ProviderConfigError(
            "provider config base URL must be absolute http(s) without credentials, query or fragment"
        )
    return value.strip()


def load_provider_defaults() -> dict:
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ProviderConfigError(f"cannot read provider config {CONFIG_FILE}: {exc}") from None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ProviderConfigError(f"provider config {CONFIG_FILE} is not valid JSON: {exc}") from None
    if not isinstance(raw, dict):
        raise ProviderConfigError(f"provider config {CONFIG_FILE} must contain a JSON object")
    unknown = set(raw) - {"model", "base_url", "provider"}
    if unknown:
        raise ProviderConfigError(f"provider config {CONFIG_FILE} has unsupported fields: {sorted(unknown)}")
    defaults = {}
    if "model" in raw:
        defaults["model"] = _model_name(raw["model"])
    if "base_url" in raw:
        defaults["base_url"] = _base_url(raw["base_url"])
    if "provider" in raw:
        defaults["provider"] = _provider_name(raw["provider"])
    return defaults


def save_provider_defaults(*, model: str, base_url: str | None, provider: str) -> None:
    load_provider_defaults()
    payload = {
        "model": _model_name(model),
        "base_url": _base_url(base_url),
        "provider": _provider_name(provider),
    }
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=CONFIG_FILE.parent, prefix=f".{CONFIG_FILE.name}.", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(json.dumps(payload, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, CONFIG_FILE)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


def clear_provider_defaults() -> None:
    load_provider_defaults()
    try:
        CONFIG_FILE.unlink()
    except FileNotFoundError:
        raise KeyError("No saved provider defaults") from None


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


def _max_rounds() -> int:
    raw = os.getenv("CORECODER_MAX_ROUNDS")
    if raw is None or not raw.strip():
        return 50
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("CORECODER_MAX_ROUNDS must be a positive integer") from exc
    if value < 1:
        raise ValueError("CORECODER_MAX_ROUNDS must be a positive integer")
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
    max_rounds: int = 50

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
        saved = load_provider_defaults()
        return cls(
            model=os.getenv("CORECODER_MODEL", saved.get("model", "gpt-5.5")),
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL") or os.getenv("CORECODER_BASE_URL") or saved.get("base_url"),
            max_tokens=int(os.getenv("CORECODER_MAX_TOKENS", "4096")),
            temperature=float(os.getenv("CORECODER_TEMPERATURE", "0")),
            max_context_tokens=int(os.getenv("CORECODER_MAX_CONTEXT", "128000")),
            provider=os.getenv("CORECODER_PROVIDER", saved.get("provider", "openai")),
            fallback_models=tuple(
                model.strip()
                for model in os.getenv("CORECODER_FALLBACK_MODELS", "").split(",")
                if model.strip()
            ),
            max_cost_usd=_optional_budget(),
            max_rounds=_max_rounds(),
        )
