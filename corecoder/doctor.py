"""Offline setup checks behind `corecoder --doctor`.

Nothing here starts a model, hook or MCP server. The goal is to explain how
this checkout and machine are configured without ever printing credentials.
"""

from __future__ import annotations

import json
import platform
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import __version__, checkpoints, hooks, mcp, session, skills
from .config import Config, find_dotenv
from .instructions import (
    INSTRUCTIONS_FILE,
    ProjectInstructionsError,
    load_project_instructions,
)


def _issue(level: str, component: str, message: str) -> dict:
    return {"level": level, "component": component, "message": message}


def _safe_base_url(raw: str | None) -> str | None:
    """Keep the endpoint visible while dropping credentials, query and fragment."""
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw.split("?", 1)[0].split("#", 1)[0]
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port is not None:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<invalid>"


def _is_str_map(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    )


def _read_json(path: Path, component: str, issues: list[dict]) -> tuple[str, object]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "absent", None
    except OSError as exc:
        issues.append(_issue("error", component, f"could not read {path}: {exc}"))
        return "unreadable", None
    try:
        return "ok", json.loads(raw)
    except json.JSONDecodeError as exc:
        issues.append(_issue("error", component, f"{path} is not valid JSON: {exc}"))
        return "invalid", None


def _inspect_config(issues: list[dict]) -> dict:
    dotenv = find_dotenv()
    settings = {"dotenv": str(dotenv.resolve()) if dotenv is not None else None}
    try:
        config = Config.from_env()
    except (OSError, ValueError) as exc:
        issues.append(_issue("error", "config", str(exc)))
        return {**settings, "error": str(exc)}
    if not config.api_key:
        issues.append(_issue(
            "warning", "config",
            "No API key found; set CORECODER_API_KEY, OPENAI_API_KEY or DEEPSEEK_API_KEY",
        ))
    return {
        **settings,
        "model": config.model,
        "provider": config.provider,
        "api_key": bool(config.api_key),
        "base_url": _safe_base_url(config.base_url),
        "max_tokens": config.max_tokens,
        "max_context_tokens": config.max_context_tokens,
        "temperature": config.temperature,
        "fallback_models": list(config.fallback_models),
        "max_cost_usd": config.max_cost_usd,
        "max_rounds": config.max_rounds,
    }


def _inspect_instructions(cwd: Path, issues: list[dict]) -> dict:
    path = cwd / INSTRUCTIONS_FILE
    try:
        text = load_project_instructions(cwd)
    except ProjectInstructionsError as exc:
        issues.append(_issue("error", "instructions", str(exc)))
        return {"path": str(path), "status": "error", "bytes": 0, "error": str(exc)}
    if text is None:
        return {"path": str(path), "status": "absent", "bytes": 0}
    return {"path": str(path), "status": "loaded", "bytes": len(text.encode("utf-8"))}


def _inspect_hooks(issues: list[dict]) -> dict:
    path = hooks.HOOKS_FILE
    status, data = _read_json(path, "hooks", issues)
    info = {"path": str(path), "status": status, "pre": 0, "post": 0, "invalid_entries": 0}
    if status != "ok":
        return info
    if not isinstance(data, dict):
        issues.append(_issue("error", "hooks", f"{path} must contain a JSON object"))
        info["status"] = "invalid"
        return info
    invalid = 0
    for key, field in (("PreToolUse", "pre"), ("PostToolUse", "post")):
        entries = data.get(key)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            issues.append(_issue("error", "hooks", f"{path}: {key} must be a list"))
            invalid += 1
            continue
        valid = hooks._valid_hooks(entries)
        info[field] = len(valid)
        invalid += len(entries) - len(valid)
    if invalid:
        issues.append(_issue("error", "hooks", f"{invalid} invalid hook entry(s) would be ignored"))
        info.update(status="invalid", invalid_entries=invalid)
    return info


def _mcp_server_spec(spec: object) -> tuple[str, list[str]]:
    if not isinstance(spec, dict):
        return "invalid", ["server entry must be an object"]
    errors: list[str] = []
    if "url" in spec:
        transport = "http"
        url = spec.get("url")
        valid_url = False
        if isinstance(url, str):
            try:
                parts = urlsplit(url)
                valid_url = (
                    parts.scheme in {"http", "https"}
                    and bool(parts.hostname)
                    and parts.username is None
                    and not parts.fragment
                )
                if valid_url:
                    _ = parts.port
            except ValueError:
                valid_url = False
        if not valid_url:
            errors.append("url must be an absolute http or https URL without credentials or fragment")
        if spec.get("headers") is not None and not _is_str_map(spec["headers"]):
            errors.append("headers must map strings to strings")
        return transport, errors

    if not isinstance(spec.get("command"), str) or not spec["command"].strip():
        errors.append("command must be a non-empty string")
    if not isinstance(spec.get("args", []), list) or not all(
        isinstance(arg, str) for arg in spec.get("args", [])
    ):
        errors.append("args must be a list of strings")
    if spec.get("env") is not None and not _is_str_map(spec["env"]):
        errors.append("env must map strings to strings")
    return "stdio", errors


def _inspect_mcp(issues: list[dict]) -> dict:
    path = mcp.CONFIG_FILE
    status, data = _read_json(path, "mcp", issues)
    info = {"path": str(path), "status": status, "servers": []}
    if status != "ok":
        return info
    if not isinstance(data, dict):
        issues.append(_issue("error", "mcp", f"{path} must contain a JSON object"))
        info["status"] = "invalid"
        return info
    configured = data.get("mcpServers")
    if configured is None:
        configured = {}
    if not isinstance(configured, dict):
        issues.append(_issue("error", "mcp", "mcpServers must be an object"))
        info["status"] = "invalid"
        return info
    invalid = 0
    for name, spec in sorted(configured.items()):
        transport, errors = _mcp_server_spec(spec)
        info["servers"].append({"name": name, "transport": transport, "valid": not errors})
        if errors:
            invalid += 1
            issues.append(_issue("error", "mcp", f"server {name!r}: " + "; ".join(errors)))
    if invalid:
        info["status"] = "invalid"
    return info


def _inspect_skills(cwd: Path, issues: list[dict]) -> dict:
    path = cwd / ".corecoder" / "skills"
    try:
        names = skills.list_skills(cwd)
    except OSError as exc:
        issues.append(_issue("error", "skills", f"could not inspect {path}: {exc}"))
        return {"path": str(path), "status": "unreadable", "names": []}
    return {"path": str(path), "status": "ok" if names else "none", "names": names}


def _inspect_sessions(issues: list[dict]) -> dict:
    directory = session.SESSIONS_DIR
    try:
        if not directory.exists():
            return {"path": str(directory), "status": "absent", "count": 0}
        if not directory.is_dir():
            issues.append(_issue("error", "sessions", f"{directory} is not a directory"))
            return {"path": str(directory), "status": "invalid", "count": 0}
        count = sum(1 for entry in directory.iterdir()
                    if entry.is_file() and entry.suffix == ".json")
    except OSError as exc:
        issues.append(_issue("error", "sessions", f"could not inspect {directory}: {exc}"))
        return {"path": str(directory), "status": "unreadable", "count": 0}
    return {"path": str(directory), "status": "ok", "count": count}


def _inspect_checkpoints(issues: list[dict]) -> dict:
    path = checkpoints.CHECKPOINTS_FILE
    info = {"file": str(path), "status": "absent", "pending": 0, "states": {}}
    status, raw = _read_json(path, "checkpoints", issues)
    if status == "absent":
        return info
    if status != "ok":
        return {**info, "status": status}
    valid = isinstance(raw, list) and all(
        isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and (entry.get("prior") is None or isinstance(entry.get("prior"), str))
        and (entry.get("after") is None or isinstance(entry.get("after"), str))
        for entry in raw
    )
    if not valid:
        issues.append(_issue("error", "checkpoints", f"{path} has an invalid checkpoint list"))
        return {**info, "status": "invalid"}
    states: dict[str, int] = {}
    entries = checkpoints.pending_entries()
    for entry in entries:
        states[entry["state"]] = states.get(entry["state"], 0) + 1
    return {**info, "status": "ok", "pending": len(entries), "states": dict(sorted(states.items()))}


def build_report(cwd: Path | None = None) -> dict:
    """Return a JSON-serializable view of the local setup without changing it."""
    workspace = (Path(cwd) if cwd is not None else Path.cwd()).resolve()
    issues: list[dict] = []
    report = {
        "corecoder": __version__,
        "python": platform.python_version(),
        "cwd": str(workspace),
        "config": _inspect_config(issues),
        "instructions": _inspect_instructions(workspace, issues),
        "hooks": _inspect_hooks(issues),
        "mcp": _inspect_mcp(issues),
        "skills": _inspect_skills(workspace, issues),
        "sessions": _inspect_sessions(issues),
        "checkpoints": _inspect_checkpoints(issues),
        "issues": issues,
    }
    report["ok"] = not any(issue["level"] == "error" for issue in issues)
    return report


def render_report(report: dict) -> str:
    """Format a doctor report for the terminal."""
    config = report["config"]
    lines = [f"CoreCoder {report['corecoder']} | Python {report['python']} | {report['cwd']}", ""]
    if "error" in config:
        lines.append(f"Config: error: {config['error']}")
    else:
        lines.append(f"Config: model={config['model']} provider={config['provider']}")
        lines.append(f"  API key: {'configured' if config['api_key'] else 'missing'}")
        lines.append(f"  Base URL: {config['base_url'] or 'default OpenAI endpoint'}")
        lines.append(
            f"  Context: {config['max_context_tokens']} tokens, max output {config['max_tokens']}, "
            f"temperature {config['temperature']}"
        )
        if config["fallback_models"]:
            lines.append(f"  Fallback models: {', '.join(config['fallback_models'])}")
        if config["max_cost_usd"] is not None:
            lines.append(f"  Max cost: ${config['max_cost_usd']}")
        lines.append(f"  Max rounds: {config['max_rounds']}")
        lines.append(f"  .env: {config['dotenv'] or 'not found'}")

    instructions = report["instructions"]
    if instructions["status"] == "absent":
        lines.append(f"Project instructions: absent ({instructions['path']})")
    elif instructions["status"] == "loaded":
        lines.append(
            f"Project instructions: loaded, {instructions['bytes']} bytes ({instructions['path']})"
        )
    else:
        lines.append(f"Project instructions: error: {instructions.get('error', 'invalid')}")
    hooks_info = report["hooks"]
    if hooks_info["status"] == "absent":
        lines.append(f"Hooks: not configured ({hooks_info['path']})")
    elif hooks_info["status"] == "ok":
        lines.append(
            f"Hooks: {hooks_info['pre']} pre, {hooks_info['post']} post ({hooks_info['path']})"
        )
    else:
        lines.append(f"Hooks: {hooks_info['status']} ({hooks_info['path']})")
    mcp_info = report["mcp"]
    if mcp_info["status"] == "absent":
        lines.append(f"MCP: not configured ({mcp_info['path']})")
    elif mcp_info["status"] == "ok":
        names = ", ".join(f"{server['name']} ({server['transport']})" for server in mcp_info["servers"])
        lines.append(f"MCP: {len(mcp_info['servers'])} server(s)" + (f": {names}" if names else ""))
    else:
        lines.append(f"MCP: {mcp_info['status']} ({mcp_info['path']})")
    skills_info = report["skills"]
    if skills_info["status"] == "ok":
        lines.append(f"Skills: {', '.join(skills_info['names'])}")
    elif skills_info["status"] == "none":
        lines.append("Skills: none")
    else:
        lines.append(f"Skills: {skills_info['status']} ({skills_info['path']})")
    sessions_info = report["sessions"]
    if sessions_info["status"] == "absent":
        lines.append(f"Sessions: no directory yet ({sessions_info['path']})")
    elif sessions_info["status"] == "ok":
        lines.append(f"Sessions: {sessions_info['count']} archive(s)")
    else:
        lines.append(f"Sessions: {sessions_info['status']} ({sessions_info['path']})")
    checkpoints_info = report["checkpoints"]
    if checkpoints_info["status"] == "absent":
        lines.append("Checkpoints: none pending")
    elif checkpoints_info["status"] == "ok":
        details = ", ".join(f"{count} {state}" for state, count in checkpoints_info["states"].items())
        lines.append(
            f"Checkpoints: {checkpoints_info['pending']} pending" + (f" ({details})" if details else "")
        )
    else:
        lines.append(f"Checkpoints: {checkpoints_info['status']} ({checkpoints_info['file']})")
    issues = report["issues"]
    if report["ok"]:
        status = "ok" if not issues else f"ok with {len(issues)} warning(s)"
    else:
        status = "error"
    lines.extend(["", f"Status: {status}"])
    lines.extend(f"  [{issue['level']}] {issue['component']}: {issue['message']}" for issue in issues)
    return "\n".join(lines)
