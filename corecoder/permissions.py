"""User consent for tool calls, distilled from Claude Code's permissions.

The tools split in two. Read-only ones (read_file, glob, grep, todo_write)
run the moment the model asks; the mutating ones (edit_file, write_file,
bash, and spawning a sub-agent) stop for a yes first. "Always allow" is
remembered per tool, and the REPL passes a persist_path so the grant also
survives restarts via ~/.corecoder/permissions.json. Scoped grants approve
only the named tools for one non-interactive invocation without persisting.

When there is nobody to ask (one-shot -p mode, or a library embedding with
no callback), a mutating call is refused instead of blocking on input that
can never arrive. The refusal travels back as an ordinary tool result, so
the loop survives and the model can route around it.
"""

import json
import os
import tempfile
import threading
from pathlib import Path

DEFAULT_STORE = Path.home() / ".corecoder" / "permissions.json"


class PermissionStoreError(ValueError):
    """The saved permissions file cannot be read or has an invalid shape."""


def permissions_path() -> Path:
    return DEFAULT_STORE


def normalize_tool_name(name: str) -> str:
    tool = (name or "").strip()
    if not tool or any(ch.isspace() for ch in tool):
        raise ValueError("TOOL must be a non-empty name without whitespace")
    return tool


def _load_permissions_file(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise PermissionStoreError(f"cannot read permissions file {path}: {exc}") from None
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise PermissionStoreError(f"permissions file {path} is not valid JSON: {exc}") from None
    if not isinstance(raw, dict):
        raise PermissionStoreError(f"permissions file {path} must contain a JSON object")
    always = raw.get("always", [])
    if not isinstance(always, list) or any(not isinstance(item, str) or not item for item in always):
        raise PermissionStoreError(f"permissions file {path} has an invalid always list")
    return raw


def _write_permissions_file(path: Path, raw: dict, always: list[str]) -> None:
    payload = dict(raw)
    payload["always"] = sorted(set(always))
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


def permissions_payload(path: Path | None = None) -> dict:
    target = path or permissions_path()
    raw = _load_permissions_file(target)
    return {"path": str(target), "always": sorted(set(raw.get("always", [])))}


def revoke_permission(tool: str, path: Path | None = None) -> None:
    name = normalize_tool_name(tool)
    target = path or permissions_path()
    raw = _load_permissions_file(target)
    always = set(raw.get("always", []))
    if name not in always:
        raise KeyError(name)
    always.discard(name)
    _write_permissions_file(target, raw, sorted(always))


class Permission:
    """Session-scoped consent state. No prompts itself: the CLI hands in
    `ask`, and the only I/O is the optional always-allow store."""

    READ_ONLY = frozenset({"read_file", "glob", "grep", "todo_write"})

    def __init__(self, ask=None, allow_all: bool = False, persist_path: Path | None = None, allowed_tools=None):
        # ask(tool_name, arguments) -> "once" | "always" | "deny"
        self.ask = ask
        self.allow_all = allow_all
        self._allowed_tools = set(allowed_tools or ())
        self._always: set[str] = set()
        self._persist_path = persist_path
        self._lock = threading.RLock()
        if persist_path is not None:
            try:
                saved = json.loads(persist_path.read_text(encoding="utf-8"))
                always = saved.get("always", []) if isinstance(saved, dict) else []
                if isinstance(always, list):
                    self._always = {t for t in always if isinstance(t, str) and t}
            except (OSError, ValueError):
                pass  # a missing or corrupt store just means nothing granted yet

    def check(self, tool_name: str, arguments: dict) -> str | None:
        """Decide one call. None lets it through; a string is the refusal
        the model receives as its tool result."""
        with self._lock:
            return self._check(tool_name, arguments)

    def _check(self, tool_name: str, arguments: dict) -> str | None:
        if tool_name in self.READ_ONLY or self.allow_all or tool_name in self._allowed_tools or tool_name in self._always:
            return None
        if self.ask is None:
            return (
                f"Permission denied: {tool_name} mutates state and this session is "
                "non-interactive, so nobody can approve it. Rerun with --yes, or "
                "tell the user the exact step so they can run it themselves."
            )
        verdict = self.ask(tool_name, arguments)
        if verdict == "always":
            self._always.add(tool_name)
            self._save()
            return None
        if verdict == "once":
            return None
        return (
            f"Permission denied: the user refused this {tool_name} call. "
            "Do not retry it unchanged; ask what they would prefer instead."
        )

    def _save(self) -> None:
        if self._persist_path is None:
            return
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            self._persist_path.write_text(
                json.dumps({"always": sorted(self._always)}, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass  # the grant still stands for the rest of this session

    def always_allowed(self) -> list[str]:
        with self._lock:
            return sorted(self._always)

    def revoke_tool(self, tool_name: str) -> bool:
        with self._lock:
            if tool_name not in self._always:
                return False
            self._always.discard(tool_name)
            self._save()
            return True
