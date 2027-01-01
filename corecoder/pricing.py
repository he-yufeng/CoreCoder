"""Inspect and edit the user's per-model price overrides.

Prices are USD per million tokens, the same shape the cost estimator reads:
``~/.corecoder/pricing.json`` maps a model name to ``[input, output]``.
These helpers only touch that overlay file; they never change the built-in
table or contact a provider.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

from . import llm


class PricingFileError(ValueError):
    """The pricing override file cannot be read or contains an invalid entry."""


def pricing_path() -> Path:
    return llm.PRICING_FILE


def normalize_model(name: str) -> str:
    model = name.strip()
    if not model or any(ch.isspace() for ch in model):
        raise ValueError("MODEL must be a non-empty name without whitespace")
    return model


def parse_rate(value: str, *, label: str) -> float:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a non-negative number") from None
    if not math.isfinite(rate) or rate < 0:
        raise ValueError(f"{label} must be a non-negative number")
    return rate


def _coerce_existing_rate(value: object, model: str, label: str) -> float:
    if isinstance(value, bool):
        raise PricingFileError(f"invalid {label} price for {model!r}: expected a number")
    try:
        rate = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        raise PricingFileError(f"invalid {label} price for {model!r}: expected a finite number") from None
    if not math.isfinite(rate) or rate < 0:
        raise PricingFileError(f"invalid {label} price for {model!r}: expected a finite non-negative number")
    return rate


def load_overrides(path: Path | None = None) -> dict[str, tuple[float, float]]:
    target = path or pricing_path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as exc:
        raise PricingFileError(f"cannot read pricing file {target}: {exc}") from None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise PricingFileError(f"pricing file {target} is not valid JSON: {exc}") from None
    if not isinstance(raw, dict):
        raise PricingFileError(f"pricing file {target} must contain a JSON object mapping models to [input, output]")
    overrides: dict[str, tuple[float, float]] = {}
    for model, pair in raw.items():
        if not isinstance(model, str) or not model.strip():
            raise PricingFileError(f"pricing file {target} has an empty model name")
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise PricingFileError(f"pricing entry for {model!r} in {target} must be [input, output]")
        try:
            overrides[model] = (
                _coerce_existing_rate(pair[0], model, "input"),
                _coerce_existing_rate(pair[1], model, "output"),
            )
        except PricingFileError as exc:
            raise PricingFileError(f"pricing file {target}: {exc}") from None
    return overrides


def _write_overrides(path: Path, overrides: dict[str, tuple[float, float]]) -> None:
    payload = {model: [rates[0], rates[1]] for model, rates in sorted(overrides.items())}
    text = json.dumps(payload, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


def effective_rows() -> list[dict]:
    overrides = load_overrides()
    rows = []
    for model, (input_rate, output_rate) in llm._PRICING.items():
        rows.append({
            "model": model,
            "input": float(input_rate),
            "output": float(output_rate),
            "source": "builtin",
        })
    for row in rows:
        if row["model"] in overrides:
            row["input"], row["output"] = overrides[row["model"]]
            row["source"] = "override"
    for model, (input_rate, output_rate) in overrides.items():
        if model not in llm._PRICING:
            rows.append({
                "model": model,
                "input": input_rate,
                "output": output_rate,
                "source": "override",
            })
    rows.sort(key=lambda row: (row["model"].lower(), row["model"]))
    return rows


def pricing_payload() -> dict:
    return {"path": str(pricing_path()), "models": effective_rows()}


def set_override(model: str, input_rate: float, output_rate: float) -> None:
    model = normalize_model(model)
    if not math.isfinite(input_rate) or input_rate < 0 or not math.isfinite(output_rate) or output_rate < 0:
        raise ValueError("prices must be finite non-negative numbers")
    overrides = load_overrides()
    overrides[model] = (float(input_rate), float(output_rate))
    _write_overrides(pricing_path(), overrides)


def remove_override(model: str) -> None:
    model = normalize_model(model)
    overrides = load_overrides()
    if model not in overrides:
        raise KeyError(model)
    del overrides[model]
    _write_overrides(pricing_path(), overrides)
