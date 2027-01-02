"""Session persistence - save and resume conversations.

Claude Code maintains session state via QueryEngine (1295 lines).
CoreCoder distills this to: JSON dump of messages + model config.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp

from .context import ContextManager

SESSIONS_DIR = Path.home() / ".corecoder" / "sessions"
_SAFE_SESSION_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SESSION_ID_LEN = 100  # keep filenames comfortably under the OS limit
_MAX_SESSION_TITLE_LEN = 120
_MAX_SESSION_TAGS = 20
_MAX_SESSION_TAG_LEN = 32


def _validate_session_title(title: str) -> str | None:
    title = title.strip()
    if not title:
        return None
    if len(title) > _MAX_SESSION_TITLE_LEN or not title.isprintable():
        raise ValueError("Invalid session title: use at most 120 printable characters on one line.")
    return title


def _validate_session_tag(tag: str) -> str:
    tag = tag.strip()
    if not tag:
        raise ValueError("Invalid session tag: tags cannot be empty.")
    if len(tag) > _MAX_SESSION_TAG_LEN or not tag.isprintable() or "," in tag:
        raise ValueError("Invalid session tag: use at most 32 printable characters with no commas.")
    return tag


def _normalize_tags(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    tags: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        try:
            tag = _validate_session_tag(item)
        except ValueError:
            continue
        folded = tag.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        tags.append(tag)
        if len(tags) >= _MAX_SESSION_TAGS:
            break
    return tuple(tags)


def _normalize_session_id(session_id: str | None) -> str:
    if not session_id:
        return _new_session_id()

    name = session_id.strip().replace("\\", "/").split("/")[-1]
    name = _SAFE_SESSION_RE.sub("-", name).strip(".-_")
    if len(name) > _MAX_SESSION_ID_LEN:
        name = name[:_MAX_SESSION_ID_LEN].strip(".-_")
    return name or _new_session_id()


def _new_session_id() -> str:
    return f"session_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"


def _session_path(session_id: str) -> Path:
    path = (SESSIONS_DIR / f"{_normalize_session_id(session_id)}.json").resolve()
    root = SESSIONS_DIR.resolve()
    if root != path.parent:
        raise ValueError("Invalid session id")
    return path


@dataclass(frozen=True)
class SessionUsage:
    """Recorded provider token usage for one saved session."""

    prompt_tokens: int
    completion_tokens: int
    models: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _nonneg_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_usage(value: object) -> SessionUsage | None:
    if not isinstance(value, dict):
        return None
    prompt = value.get("prompt_tokens")
    completion = value.get("completion_tokens")
    if not _nonneg_int(prompt) or not _nonneg_int(completion):
        return None
    models: dict[str, tuple[int, int]] = {}
    raw_models = value.get("models")
    if isinstance(raw_models, dict):
        for name, counts in raw_models.items():
            if not isinstance(name, str) or not name:
                continue
            if isinstance(counts, dict):
                p_tokens = counts.get("prompt_tokens")
                c_tokens = counts.get("completion_tokens")
            elif isinstance(counts, (list, tuple)) and len(counts) == 2:
                p_tokens, c_tokens = counts
            else:
                continue
            if _nonneg_int(p_tokens) and _nonneg_int(c_tokens):
                models[name] = (int(p_tokens), int(c_tokens))
    prompt_total = max(prompt, sum(p for p, _ in models.values()))
    completion_total = max(completion, sum(c for _, c in models.values()))
    return SessionUsage(prompt_total, completion_total, models)


def _serialize_usage(usage: SessionUsage) -> dict:
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "models": {
            name: {"prompt_tokens": prompt, "completion_tokens": completion}
            for name, (prompt, completion) in sorted(usage.models.items())
        },
    }


def usage_snapshot(llm) -> SessionUsage:
    """Capture an LLM object's accumulated usage into a serializable value."""
    prompt = getattr(llm, "total_prompt_tokens", 0)
    completion = getattr(llm, "total_completion_tokens", 0)
    prompt = int(prompt) if _nonneg_int(prompt) else 0
    completion = int(completion) if _nonneg_int(completion) else 0
    models: dict[str, tuple[int, int]] = {}
    raw_models = getattr(llm, "_usage_by_model", None)
    if isinstance(raw_models, dict):
        for name, counts in raw_models.items():
            if not isinstance(name, str) or not name:
                continue
            if isinstance(counts, (list, tuple)) and len(counts) >= 2:
                p_tokens, c_tokens = counts[0], counts[1]
                if _nonneg_int(p_tokens) and _nonneg_int(c_tokens):
                    models[name] = (int(p_tokens), int(c_tokens))
    if not models and (prompt or completion):
        model = getattr(llm, "model", None)
        if isinstance(model, str) and model:
            models[model] = (prompt, completion)
    return SessionUsage(prompt, completion, models)


def apply_usage(llm, usage: SessionUsage | None) -> None:
    """Restore saved usage counters onto an LLM-like object."""
    if usage is None:
        return
    for name, value in (
        ("total_prompt_tokens", usage.prompt_tokens),
        ("total_completion_tokens", usage.completion_tokens),
        ("_usage_by_model", {model: [p, c] for model, (p, c) in usage.models.items()}),
    ):
        try:
            setattr(llm, name, value)
        except (AttributeError, TypeError):
            pass


def reset_usage(llm) -> None:
    """Clear accumulated provider usage after a conversation reset."""
    apply_usage(llm, SessionUsage(0, 0, {}))


def save_session(
    messages: list[dict], model: str, session_id: str | None = None, *,
    cwd: str | None = None, usage: SessionUsage | None = None,
) -> str:
    """Save conversation to disk. Returns the session ID."""
    return _write_session(
        messages, model, _normalize_session_id(session_id), create_only=False,
        cwd=cwd, usage=usage,
    )


def _write_session(
    messages: list[dict], model: str, session_id: str, *, create_only: bool, cwd: str | None,
    pinned_at: str | None = None, preserve_pinned: bool = True,
    title: str | None = None, preserve_title: bool = True,
    usage: SessionUsage | None = None, preserve_usage: bool = True,
    tags: tuple[str, ...] | None = None, preserve_tags: bool = True,
    preserve_saved_at: bool = False,
) -> str:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR.resolve() / f"{session_id}.json" if create_only else _session_path(session_id)
    existing: dict = {}
    if not create_only and (
        preserve_pinned or preserve_title or preserve_tags or preserve_saved_at
        or (preserve_usage and usage is None)
    ):
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = {}
        if isinstance(loaded, dict):
            existing = loaded
    saved_at = None
    if existing:
        if preserve_pinned and isinstance(existing.get("pinned_at"), str):
            pinned_at = existing["pinned_at"]
        if preserve_title and isinstance(existing.get("title"), str):
            try:
                title = _validate_session_title(existing["title"])
            except ValueError:
                title = None
        if preserve_tags and tags is None:
            tags = _normalize_tags(existing.get("tags"))
        if preserve_usage and usage is None:
            usage = _parse_usage(existing.get("usage"))
        if preserve_saved_at and isinstance(existing.get("saved_at"), str):
            saved_at = existing["saved_at"]
    data = {
        "id": session_id,
        "model": model,
        "saved_at": saved_at or time.strftime("%Y-%m-%d %H:%M:%S"),
        "messages": messages,
    }
    if cwd:
        data["cwd"] = cwd
    if pinned_at:
        data["pinned_at"] = pinned_at
    if title:
        data["title"] = title
    if tags:
        data["tags"] = list(tags)
    if usage is not None:
        data["usage"] = _serialize_usage(usage)

    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _publish_session_bytes(path, payload, create_only=create_only)
    return session_id


def _publish_session_bytes(path: Path, payload: bytes, *, create_only: bool) -> None:
    staged = None
    try:
        with NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=".session-", suffix=".tmp", delete=False,
        ) as handle:
            staged = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if create_only:
            os.link(staged, path)  # publish the complete file without replacing an existing name
            return
        staged.replace(path)
        staged = None
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning("Could not remove temporary session file")


def _retained_dialogue(messages: list[dict]) -> Iterator[tuple[str, str]]:
    start = 2 if ContextManager.has_summary_prefix(messages) else 0
    for index in range(start, len(messages)):
        message = messages[index]
        role = message["role"]
        content = message.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            yield role, content


def dialogue_markdown(messages: list[dict], session_id: str = "") -> str:
    """Markdown view of the retained dialogue, matching SavedSession.to_markdown."""
    header = f"# Session {session_id}" if session_id else "# Session"
    sections = [header]
    for role, content in _retained_dialogue(messages):
        sections.append(f"## {role.capitalize()}\n\n{content}")
    if len(sections) == 1:
        sections.append("No retained dialogue.")
    return "\n\n".join(sections) + "\n"


@dataclass(frozen=True)
class SavedSession:
    session_id: str
    model: str
    saved_at: str
    messages: list[dict]
    cwd: str | None = None
    pinned_at: str | None = None
    title: str | None = None
    usage: SessionUsage | None = None
    tags: tuple[str, ...] = ()

    def retained_turn_starts(self) -> list[int]:
        start = 2 if ContextManager.has_summary_prefix(self.messages) else 0
        return [i for i in range(start, len(self.messages)) if self.messages[i]["role"] == "user"]

    def retained_dialogue(self) -> Iterator[tuple[str, str]]:
        yield from _retained_dialogue(self.messages)

    def to_markdown(self) -> str:
        """Export retained dialogue without including structured tool data."""
        return dialogue_markdown(self.messages, self.session_id)

    def to_export_dict(self) -> dict:
        """Machine-readable retained dialogue without structured tool data."""
        data = {
            "session_id": self.session_id,
            "model": self.model,
            "saved_at": self.saved_at,
            "messages": [{"role": role, "content": content} for role, content in self.retained_dialogue()],
        }
        if self.cwd is not None:
            data["cwd"] = self.cwd
        if self.title is not None:
            data["title"] = self.title
        if self.tags:
            data["tags"] = list(self.tags)
        return data


def fork_session(saved: SavedSession, before_turn: int) -> str:
    starts = saved.retained_turn_starts()
    if not 1 <= before_turn <= len(starts):
        raise ValueError(f"Turn {before_turn} is out of range. Retained turns: {len(starts)}.")
    prefix = saved.messages[:starts[before_turn - 1]]
    return _write_session(prefix, saved.model, _new_session_id(), create_only=True, cwd=saved.cwd)


def delete_session(saved: SavedSession) -> None:
    """Remove the archive for a validated session record."""
    _session_path(saved.session_id).unlink()


@dataclass(frozen=True)
class PruneReport:
    """Outcome of pruning old unpinned session archives offline."""

    keep: int
    matched: int
    pinned: int
    skipped: int
    dry_run: bool
    kept: tuple[str, ...]
    removed: tuple[str, ...]
    would_remove: tuple[str, ...]
    failed: tuple[str, ...]

    def to_payload(self) -> dict:
        return {
            "keep": self.keep,
            "matched": self.matched,
            "pinned": self.pinned,
            "skipped": self.skipped,
            "dry_run": self.dry_run,
            "kept": list(self.kept),
            "removed": list(self.removed),
            "would_remove": list(self.would_remove),
            "failed": list(self.failed),
        }


def prune_sessions(
    keep: int, *, cwd: Path | None = None, tag: str | None = None,
    since: str | None = None, until: str | None = None, dry_run: bool = False,
) -> PruneReport:
    """Delete oldest unpinned matching archives, keeping the newest ``keep``.

    Pinned archives are never deleted and do not count toward ``keep``. ``cwd``,
    ``tag`` and an inclusive saved-date window restrict the match to the same
    records that ``--list-sessions`` would show. Unreadable archives are skipped
    and left untouched. A dry run reports the same selection without deleting
    anything.
    """
    if keep < 0:
        raise ValueError("keep must be zero or positive")
    since_value, until_value = _window_bounds(since, until)
    wanted_tag = _validate_session_tag(tag).casefold() if tag is not None else None
    matched: list[SavedSession] = []
    skipped = 0
    for path in sorted(SESSIONS_DIR.glob("*.json"), reverse=True):
        if path.stem != _normalize_session_id(path.stem):
            skipped += 1
            continue
        try:
            saved = read_session(path.stem)
        except (ValueError, OSError):
            skipped += 1
            continue
        if not _in_saved_date_window(saved.saved_at, since_value, until_value):
            continue
        if wanted_tag is not None and wanted_tag not in {item.casefold() for item in saved.tags}:
            continue
        if cwd is not None and (not saved.cwd or Path(saved.cwd) != cwd):
            continue
        matched.append(saved)

    def recency(saved: SavedSession) -> tuple[str, str]:
        return (saved.saved_at if saved.saved_at and saved.saved_at != "?" else "", saved.session_id)

    pinned = [saved for saved in matched if saved.pinned_at is not None]
    unpinned = sorted((saved for saved in matched if saved.pinned_at is None), key=recency, reverse=True)
    kept_unpinned = unpinned[:keep]
    doomed = list(reversed(unpinned[keep:]))
    kept_ids = tuple(sorted(saved.session_id for saved in [*pinned, *kept_unpinned]))
    would_remove = tuple(saved.session_id for saved in doomed)
    if dry_run:
        return PruneReport(
            keep=keep, matched=len(matched), pinned=len(pinned), skipped=skipped,
            dry_run=True, kept=kept_ids, removed=(), would_remove=would_remove, failed=(),
        )

    removed: list[str] = []
    failed: list[str] = []
    for saved in doomed:
        try:
            delete_session(saved)
        except OSError:
            failed.append(saved.session_id)
        else:
            removed.append(saved.session_id)
    return PruneReport(
        keep=keep, matched=len(matched), pinned=len(pinned), skipped=skipped,
        dry_run=False, kept=kept_ids, removed=tuple(removed), would_remove=(),
        failed=tuple(failed),
    )


def common_message_prefix(left: list[dict], right: list[dict]) -> int:
    for index, (left_message, right_message) in enumerate(zip(left, right)):
        if json.dumps(left_message, sort_keys=True) != json.dumps(right_message, sort_keys=True):
            return index
    return min(len(left), len(right))


_FILE_TOOLS = frozenset({"read_file", "write_file", "edit_file"})


@dataclass(frozen=True)
class FileActivity:
    """One stored file-tool request target and how many replies were saved."""

    file_path: str
    tool: str
    requests: int
    recorded_replies: int


@dataclass(frozen=True)
class ToolActivity:
    """One stored tool and how many replies were saved for its requests."""

    tool: str
    requests: int
    recorded_replies: int


def _tool_call_batches(
    messages: list[dict],
) -> Iterator[tuple[list[tuple[str, dict | None, str | None]], set[str], list[dict]]]:
    """Yield (calls, reply_ids) for each stored assistant tool-call message.

    calls holds the top-level tool calls whose function name is a non-empty
    string, as (name, arguments, call_id); arguments is the parsed JSON object
    or None. reply_ids holds the tool_call_id values from the contiguous
    role="tool" messages that directly follow the assistant message.
    """
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if not isinstance(calls, list):
            index += 1
            continue
        parsed = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if not isinstance(name, str) or not name:
                continue
            raw = function.get("arguments")
            try:
                arguments = json.loads(raw) if isinstance(raw, str) else None
            except ValueError:
                arguments = None
            if not isinstance(arguments, dict):
                arguments = None
            call_id = call.get("id") if isinstance(call.get("id"), str) else None
            parsed.append((name, arguments, call_id))
        reply_ids = set()
        replies = []
        probe = index + 1
        while probe < len(messages) and messages[probe].get("role") == "tool":
            call_id = messages[probe].get("tool_call_id")
            if isinstance(call_id, str):
                reply_ids.add(call_id)
            replies.append(messages[probe])
            probe += 1
        yield parsed, reply_ids, replies
        index = probe


def file_activity(messages: list[dict]) -> list[FileActivity]:
    """Summarize stored file-tool requests without opening the paths or their replies.

    Only the top-level file_path of read_file, write_file and edit_file is used.
    A reply counts when a tool message with the same call ID follows the assistant
    message before another role; a saved reply can be a refusal or an error, so it
    never proves the file changed. Tool output, other arguments and mangled records
    are ignored.
    """
    counts: dict[tuple[str, str], list[int]] = {}
    for calls, reply_ids, _replies in _tool_call_batches(messages):
        valid = []
        for tool, arguments, call_id in calls:
            if tool not in _FILE_TOOLS or arguments is None:
                continue
            path = arguments.get("file_path")
            if not isinstance(path, str) or not path:
                continue
            counts.setdefault((path, tool), [0, 0])[0] += 1
            valid.append((path, tool, call_id))
        for path, tool, call_id in valid:
            if call_id is not None and call_id in reply_ids:
                counts[(path, tool)][1] += 1
    return [
        FileActivity(path, tool, requests, replies)
        for (path, tool), (requests, replies) in sorted(counts.items())
    ]


def tool_activity(messages: list[dict]) -> list[ToolActivity]:
    """Summarize stored tool requests by name without reading arguments or replies.

    Counts every assistant tool call whose function name is a non-empty string,
    including built-in, MCP and agent tools. A reply counts when a tool message
    with the same call ID follows the assistant message before another role; a
    saved reply can be a refusal or an error, so it never proves the tool
    succeeded. Arguments, tool output and mangled records are ignored.
    """
    counts: dict[str, list[int]] = {}
    for calls, reply_ids, _replies in _tool_call_batches(messages):
        for tool, _arguments, call_id in calls:
            counts.setdefault(tool, [0, 0])[0] += 1
            if call_id is not None and call_id in reply_ids:
                counts[tool][1] += 1
    return [
        ToolActivity(tool, requests, replies)
        for tool, (requests, replies) in sorted(counts.items())
    ]


@dataclass(frozen=True)
class ToolFailure:
    """One tool and how many saved replies report failure."""

    tool: str
    failed_replies: int
    exit_codes: tuple[int, ...]


_FAILURE_PREFIXES = (
    "Error:",
    "Error running command:",
    "Error executing ",
    "Error running ",
    "Permission denied:",
    "Plan mode is on, so this call was refused:",
    "Sub-agent error:",
    "Sub-agent skipped:",
    "⚠ Blocked:",
)
_EXIT_CODE_RE = re.compile(r"\[exit code: (-?\d+)]")


def tool_failures(messages: list[dict]) -> list[ToolFailure]:
    """Summarize saved replies that report failure without exposing their content.

    Only replies to known tool calls are counted. Nonzero shell exit codes,
    explicit error/refusal prefixes, and blocked calls count as failures;
    arbitrary assistant text and successful command output containing the
    word "error" do not. Non-string and mangled records are ignored.
    """
    counts: dict[str, list] = {}
    for calls, reply_ids, replies in _tool_call_batches(messages):
        tools = {
            call_id: tool
            for tool, _arguments, call_id in calls
            if call_id is not None and call_id in reply_ids
        }
        for reply in replies:
            tool = tools.get(reply.get("tool_call_id"))
            content = reply.get("content")
            if tool is None or not isinstance(content, str):
                continue
            exit_codes = {
                int(raw) for raw in _EXIT_CODE_RE.findall(content) if int(raw) != 0
            }
            if not exit_codes and not content.startswith(_FAILURE_PREFIXES):
                continue
            count, codes = counts.setdefault(tool, [0, set()])
            counts[tool] = [count + 1, codes | exit_codes]
    return [
        ToolFailure(tool, count, tuple(sorted(codes)))
        for tool, (count, codes) in sorted(counts.items())
    ]


class SessionFormatError(ValueError):
    """A readable file does not contain a session."""


def read_session(session_id: str) -> SavedSession:
    """Read a session without changing it; raise OSError or ValueError on failure."""
    path = _session_path(session_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    return _parse_session_data(path.stem, data)


def _parse_session_data(session_id: str, data: object) -> SavedSession:
    if not isinstance(data, dict):
        raise SessionFormatError("Expected a session object")

    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        raise SessionFormatError("Expected a model name")

    messages = data.get("messages")
    if not isinstance(messages, list) or any(
        not isinstance(message, dict) or not isinstance(message.get("role"), str) or not message["role"].strip()
        for message in messages
    ):
        raise SessionFormatError("Expected messages with roles")

    saved_at = data.get("saved_at")
    cwd = data.get("cwd")
    pinned_at = data.get("pinned_at")
    raw_title = data.get("title")
    title = None
    if isinstance(raw_title, str):
        try:
            title = _validate_session_title(raw_title)
        except ValueError:
            pass
    usage = _parse_usage(data.get("usage"))
    if usage is not None and not usage.models and usage.total_tokens:
        usage = SessionUsage(usage.prompt_tokens, usage.completion_tokens, {model: (usage.prompt_tokens, usage.completion_tokens)})
    tags = _normalize_tags(data.get("tags"))
    return SavedSession(
        session_id, model, saved_at if isinstance(saved_at, str) and saved_at else "?", messages,
        cwd if isinstance(cwd, str) else None,
        pinned_at if isinstance(pinned_at, str) and pinned_at else None,
        title,
        usage,
        tags,
    )


def set_session_pinned(session_id: str, pinned: bool) -> SavedSession:
    saved = read_session(session_id)
    pinned_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if pinned else None
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        pinned_at=pinned_at, preserve_pinned=False, preserve_saved_at=True,
    )
    return read_session(saved.session_id)


def set_session_title(session_id: str, title: str) -> SavedSession:
    title = _validate_session_title(title)
    saved = read_session(session_id)
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        pinned_at=saved.pinned_at, preserve_pinned=False, title=title, preserve_title=False,
        preserve_saved_at=True,
    )
    return read_session(saved.session_id)


def set_session_tags(session_id: str, tags: list[str] | tuple[str, ...]) -> SavedSession:
    clean: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = _validate_session_tag(raw)
        folded = tag.casefold()
        if folded not in seen:
            seen.add(folded)
            clean.append(tag)
    if len(clean) > _MAX_SESSION_TAGS:
        raise ValueError(f"Invalid session tags: at most {_MAX_SESSION_TAGS} tags per session.")
    saved = read_session(session_id)
    _write_session(
        saved.messages, saved.model, saved.session_id, create_only=False, cwd=saved.cwd,
        pinned_at=saved.pinned_at, preserve_pinned=False, title=saved.title, preserve_title=False,
        tags=tuple(clean), preserve_tags=False, preserve_saved_at=True,
    )
    return read_session(saved.session_id)


def add_session_tag(session_id: str, tag: str) -> SavedSession:
    tag = _validate_session_tag(tag)
    saved = read_session(session_id)
    if any(existing.casefold() == tag.casefold() for existing in saved.tags):
        raise ValueError(f"Session {saved.session_id} already has tag '{tag}'.")
    if len(saved.tags) >= _MAX_SESSION_TAGS:
        raise ValueError(f"Invalid session tags: at most {_MAX_SESSION_TAGS} tags per session.")
    return set_session_tags(saved.session_id, (*saved.tags, tag))


def remove_session_tag(session_id: str, tag: str) -> SavedSession:
    tag = _validate_session_tag(tag)
    saved = read_session(session_id)
    remaining = tuple(existing for existing in saved.tags if existing.casefold() != tag.casefold())
    if len(remaining) == len(saved.tags):
        raise ValueError(f"Session {saved.session_id} does not have tag '{tag}'.")
    return set_session_tags(saved.session_id, remaining)


def load_session(session_id: str) -> tuple[list[dict], str] | None:
    """Load a saved session. Returns (messages, model) or None."""
    try:
        saved = read_session(session_id)
    except (ValueError, OSError):
        return None
    return saved.messages, saved.model


def _normalized_file_path(path: str) -> str:
    normalized = path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _matches_file_path(recorded: str, wanted: str) -> bool:
    recorded_path = _normalized_file_path(recorded)
    wanted_path = _normalized_file_path(wanted)
    if not wanted_path:
        return False
    return recorded_path == wanted_path or (
        not wanted_path.startswith("/") and recorded_path.endswith("/" + wanted_path)
    )


_SESSION_SORTS = ("id", "saved", "oldest")


def _session_order_key(saved: SavedSession, sort: str) -> tuple:
    pinned = saved.pinned_at is not None
    if sort == "id":
        return pinned, saved.session_id
    dated = _saved_date(saved.saved_at) is not None
    saved_at = saved.saved_at if dated else ""
    if sort == "saved":
        return pinned, dated, saved_at, saved.session_id
    return not pinned, not dated, saved_at, saved.session_id


def _order_sessions(items: list[tuple[SavedSession, dict]], sort: str) -> list[dict]:
    """Order matched sessions with pinned saves first, then the chosen key."""
    ordered = sorted(items, key=lambda item: _session_order_key(item[0], sort), reverse=sort != "oldest")
    return [record for _, record in ordered]


def list_sessions(
    query: str = "", *, cwd: Path | None = None, search_content: bool = False,
    pinned: bool = False, tag: str | None = None, file_path: str | None = None,
    tool: str | None = None, since: str | None = None, until: str | None = None,
    sort: str = "id", limit: int | None = 20,
) -> list[dict]:
    """List matching sessions, with pinned sessions ahead of recent filenames.

    An optional inclusive ``since`` / ``until`` saved-date window filters
    sessions by their recorded date. Sessions with unknown saved dates are
    omitted while a window is active. ``sort`` chooses the order inside the
    pinned and unpinned groups: ``id`` (default) by session id descending,
    ``saved`` by save time newest first, or ``oldest`` by save time oldest
    first. Sessions with unknown save times come after dated ones for both
    time orders. ``limit`` caps the returned matches; ``0`` or ``None`` lists
    every match.
    """
    if sort not in _SESSION_SORTS:
        raise ValueError(f"sort must be one of: {', '.join(_SESSION_SORTS)}")
    if limit is not None and limit < 0:
        raise ValueError("limit must be zero or positive")
    since_value, until_value = _window_bounds(since, until)
    query = query.strip().casefold()
    if search_content and not query:
        return []
    wanted_tag = tag.casefold() if tag is not None else None
    sessions = []
    for f in sorted(SESSIONS_DIR.glob("*.json"), reverse=True):
        if f.stem != _normalize_session_id(f.stem):
            continue
        try:
            saved = read_session(f.stem)
        except (ValueError, OSError):
            continue
        if not _in_saved_date_window(saved.saved_at, since_value, until_value):
            continue
        if pinned and not saved.pinned_at:
            continue
        if wanted_tag is not None and wanted_tag not in {item.casefold() for item in saved.tags}:
            continue
        if cwd is not None and (not saved.cwd or Path(saved.cwd) != cwd):
            continue
        if file_path is not None and not any(
            _matches_file_path(item.file_path, file_path) for item in file_activity(saved.messages)
        ):
            continue
        if tool is not None and not any(
            item.tool == tool for item in tool_activity(saved.messages)
        ):
            continue

        if search_content:
            if not any(query in content.casefold() for _, content in saved.retained_dialogue()):
                continue
            preview = next((content[:80] for role, content in saved.retained_dialogue() if role == "user"), "")
        else:
            preview = ""
            for message in saved.messages:
                content = message.get("content")
                if message["role"] == "user" and isinstance(content, str) and content:
                    preview = content[:80]
                    break
            if query and not any(query in field.casefold() for field in (f.stem, saved.model, preview, saved.title or "", *saved.tags)):
                continue
        record = {"id": f.stem}
        if saved.title is not None:
            record["title"] = saved.title
        if saved.tags:
            record["tags"] = list(saved.tags)
        record.update({
            "model": saved.model,
            "saved_at": saved.saved_at,
            "preview": preview,
        })
        sessions.append((saved, record))

    records = _order_sessions(sessions, sort)
    return records[:limit] if limit is not None and limit > 0 else records


def latest_session_id(*, cwd: Path | None = None) -> str | None:
    """Return the newest readable session ID, optionally limited to one directory."""
    for f in sorted(SESSIONS_DIR.glob("*.json"), reverse=True):
        if f.stem != _normalize_session_id(f.stem):
            continue
        try:
            saved = read_session(f.stem)
        except (ValueError, OSError):
            continue
        if cwd is not None and (not saved.cwd or Path(saved.cwd) != cwd):
            continue
        return saved.session_id
    return None


@dataclass(frozen=True)
class UsageDay:
    """Recorded token usage for one calendar date."""

    date: str
    sessions: int
    prompt_tokens: int
    completion_tokens: int
    models: dict[str, tuple[int, int]]

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class UsageProject:
    """Recorded token usage for one recorded session working directory."""

    path: str
    sessions: int
    prompt_tokens: int
    completion_tokens: int
    models: dict[str, tuple[int, int]]

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class UsageModel:
    """Recorded token usage for one model across saved sessions."""

    model: str
    sessions: int
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class UsageTag:
    """Recorded token usage for one session tag, or untagged sessions."""

    tag: str | None
    sessions: int
    prompt_tokens: int
    completion_tokens: int
    models: dict[str, tuple[int, int]]

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class UsageReport:
    """Recorded token usage summed across saved sessions."""

    sessions: list[SavedSession]
    sessions_without_usage: int
    prompt_tokens: int
    completion_tokens: int
    models: dict[str, tuple[int, int]]
    since: str | None = None
    until: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _usage_window_date(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{label} must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid date: {value}") from exc
    return value


def _window_bounds(since: str | None, until: str | None) -> tuple[str | None, str | None]:
    since_value = _usage_window_date(since, "since")
    until_value = _usage_window_date(until, "until")
    if since_value is not None and until_value is not None and since_value > until_value:
        raise ValueError("since must not be after until")
    return since_value, until_value


def _in_saved_date_window(saved_at: str, since: str | None, until: str | None) -> bool:
    if since is None and until is None:
        return True
    saved_date = _saved_date(saved_at)
    if saved_date is None:
        return False
    if since is not None and saved_date < since:
        return False
    return until is None or saved_date <= until


def _saved_date(saved_at: str) -> str | None:
    text = saved_at[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def usage_by_day(sessions: list[SavedSession]) -> list[UsageDay]:
    """Group saved usage by valid saved date, newest date first."""
    days: dict[str, dict] = {}
    for saved in sessions:
        if saved.usage is None:
            continue
        saved_date = _saved_date(saved.saved_at)
        if saved_date is None:
            continue
        bucket = days.setdefault(saved_date, {
            "sessions": 0, "prompt_tokens": 0, "completion_tokens": 0, "models": {},
        })
        bucket["sessions"] += 1
        bucket["prompt_tokens"] += saved.usage.prompt_tokens
        bucket["completion_tokens"] += saved.usage.completion_tokens
        for model, (prompt, completion) in saved.usage.models.items():
            old_prompt, old_completion = bucket["models"].get(model, (0, 0))
            bucket["models"][model] = (old_prompt + prompt, old_completion + completion)
    return [
        UsageDay(
            date=saved_date,
            sessions=bucket["sessions"],
            prompt_tokens=bucket["prompt_tokens"],
            completion_tokens=bucket["completion_tokens"],
            models=dict(sorted(bucket["models"].items())),
        )
        for saved_date, bucket in sorted(days.items(), reverse=True)
    ]


def usage_by_project(sessions: list[SavedSession]) -> list[UsageProject]:
    """Group saved usage by recorded working directory, largest total first."""
    projects: dict[str, dict] = {}
    for saved in sessions:
        if saved.usage is None or not saved.cwd:
            continue
        bucket = projects.setdefault(saved.cwd, {
            "sessions": 0, "prompt_tokens": 0, "completion_tokens": 0, "models": {},
        })
        bucket["sessions"] += 1
        bucket["prompt_tokens"] += saved.usage.prompt_tokens
        bucket["completion_tokens"] += saved.usage.completion_tokens
        for model, (prompt, completion) in saved.usage.models.items():
            old_prompt, old_completion = bucket["models"].get(model, (0, 0))
            bucket["models"][model] = (old_prompt + prompt, old_completion + completion)
    entries = [
        UsageProject(
            path=path,
            sessions=bucket["sessions"],
            prompt_tokens=bucket["prompt_tokens"],
            completion_tokens=bucket["completion_tokens"],
            models=dict(sorted(bucket["models"].items())),
        )
        for path, bucket in projects.items()
    ]
    entries.sort(key=lambda entry: (-entry.total_tokens, entry.path))
    return entries


def usage_by_model(sessions: list[SavedSession]) -> list[UsageModel]:
    """Group saved usage by recorded model, largest total first."""
    models: dict[str, dict] = {}
    for saved in sessions:
        if saved.usage is None:
            continue
        for model, (prompt, completion) in saved.usage.models.items():
            bucket = models.setdefault(model, {
                "sessions": 0, "prompt_tokens": 0, "completion_tokens": 0,
            })
            bucket["sessions"] += 1
            bucket["prompt_tokens"] += prompt
            bucket["completion_tokens"] += completion
    entries = [
        UsageModel(
            model=model,
            sessions=bucket["sessions"],
            prompt_tokens=bucket["prompt_tokens"],
            completion_tokens=bucket["completion_tokens"],
        )
        for model, bucket in models.items()
    ]
    entries.sort(key=lambda entry: (-entry.total_tokens, entry.model))
    return entries


def usage_by_tag(sessions: list[SavedSession]) -> list[UsageTag]:
    """Group saved usage by each session tag, largest total first.

    Sessions with multiple tags count once under every tag, so row totals can
    exceed the report total. Sessions without tags are grouped under ``None``
    after the tagged rows.
    """
    tags: dict[str | None, dict] = {}
    for saved in sessions:
        if saved.usage is None:
            continue
        keys: tuple[str | None, ...] = saved.tags or (None,)
        for key in keys:
            bucket = tags.setdefault(key, {
                "sessions": 0, "prompt_tokens": 0, "completion_tokens": 0, "models": {},
            })
            bucket["sessions"] += 1
            bucket["prompt_tokens"] += saved.usage.prompt_tokens
            bucket["completion_tokens"] += saved.usage.completion_tokens
            for model, (prompt, completion) in saved.usage.models.items():
                old_prompt, old_completion = bucket["models"].get(model, (0, 0))
                bucket["models"][model] = (old_prompt + prompt, old_completion + completion)
    entries = [
        UsageTag(
            tag=tag,
            sessions=bucket["sessions"],
            prompt_tokens=bucket["prompt_tokens"],
            completion_tokens=bucket["completion_tokens"],
            models=dict(sorted(bucket["models"].items())),
        )
        for tag, bucket in tags.items()
    ]
    entries.sort(key=lambda entry: (entry.tag is None, -entry.total_tokens, (entry.tag or "").casefold(), entry.tag or ""))
    return entries


def session_usage_report(
    *, cwd: Path | None = None, since: str | None = None, until: str | None = None,
    tag: str | None = None,
) -> UsageReport:
    """Collect saved sessions with recorded usage, newest first.

    An optional inclusive ``since`` / ``until`` date window (YYYY-MM-DD)
    filters sessions by their saved date. Sessions with unknown saved dates
    are left out when a window is active. An optional ``tag`` keeps only
    sessions carrying that tag (case-insensitive, like ``--list-sessions``).
    """
    since_value, until_value = _window_bounds(since, until)
    sessions: list[SavedSession] = []
    without_usage = 0
    prompt_tokens = 0
    completion_tokens = 0
    models: dict[str, tuple[int, int]] = {}
    for metadata in list_sessions(cwd=cwd, tag=tag, limit=None):
        try:
            saved = read_session(metadata["id"])
        except (ValueError, OSError):
            continue
        if not _in_saved_date_window(saved.saved_at, since_value, until_value):
            continue
        if saved.usage is None:
            without_usage += 1
            continue
        sessions.append(saved)
        prompt_tokens += saved.usage.prompt_tokens
        completion_tokens += saved.usage.completion_tokens
        for model, (prompt, completion) in saved.usage.models.items():
            old_prompt, old_completion = models.get(model, (0, 0))
            models[model] = (old_prompt + prompt, old_completion + completion)

    sessions.sort(key=lambda saved: (saved.saved_at, saved.session_id), reverse=True)
    return UsageReport(
        sessions=sessions,
        sessions_without_usage=without_usage,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        models=dict(sorted(models.items())),
        since=since_value,
        until=until_value,
    )


def export_all_sessions(
    destination: Path, *, cwd: Path | None = None, tag: str | None = None,
    since: str | None = None, until: str | None = None,
) -> list[dict]:
    """Write every retained dialogue and an index into a new directory atomically."""
    destination = destination.resolve()
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Export destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=f".{destination.name}.tmp-", dir=destination.parent))
    try:
        records = []
        for metadata in list_sessions(cwd=cwd, tag=tag, since=since, until=until, limit=None):
            saved = read_session(metadata["id"])
            filename = f"{saved.session_id}.md"
            (staging / filename).write_text(saved.to_markdown(), encoding="utf-8")
            records.append({
                "id": saved.session_id,
                "model": saved.model,
                "saved_at": saved.saved_at,
                "file": filename,
                "stored_messages": len(saved.messages),
                "retained_turns": len(saved.retained_turn_starts()),
                **({"tags": list(saved.tags)} if saved.tags else {}),
            })
        (staging / "index.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        staging.replace(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return records


@dataclass(frozen=True)
class RestoreReport:
    """Counts from restoring a raw session backup."""

    restored: int
    skipped: int


@dataclass(frozen=True)
class BackupReport:
    """Integrity summary for a raw session backup."""

    backup: Path
    sessions: int
    bytes: int


def backup_all_sessions(
    destination: Path, *, cwd: Path | None = None, tag: str | None = None,
    since: str | None = None, until: str | None = None,
) -> list[dict]:
    """Copy readable session archives byte-for-byte and an index into a new directory atomically."""
    destination = destination.resolve()
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Backup destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=f".{destination.name}.tmp-", dir=destination.parent))
    try:
        records = []
        for metadata in list_sessions(cwd=cwd, tag=tag, since=since, until=until, limit=None):
            session_id = metadata["id"]
            raw = _session_path(session_id).read_bytes()
            saved = _parse_session_data(session_id, json.loads(raw.decode("utf-8")))
            filename = f"{saved.session_id}.json"
            (staging / filename).write_bytes(raw)
            records.append({
                "id": saved.session_id,
                "model": saved.model,
                "saved_at": saved.saved_at,
                "file": filename,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "stored_messages": len(saved.messages),
                "retained_turns": len(saved.retained_turn_starts()),
                **({"tags": list(saved.tags)} if saved.tags else {}),
            })
        (staging / "index.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        staging.replace(destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return records


def _validated_backup_archives(backup_dir: Path) -> tuple[Path, list[tuple[str, bytes]]]:
    backup = backup_dir.resolve()
    if not backup.is_dir():
        raise ValueError(f"Backup directory not found: {backup}")
    index_path = backup / "index.json"
    if index_path.is_symlink():
        raise ValueError("Backup index must not be a symlink")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(index, list):
        raise TypeError("Expected a list in backup index.json")

    pending: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for position, record in enumerate(index, 1):
        if not isinstance(record, dict):
            raise TypeError(f"Invalid backup index entry {position}")
        session_id = record.get("id")
        if (
            not isinstance(session_id, str) or not session_id
            or session_id != _normalize_session_id(session_id)
        ):
            raise ValueError(f"Invalid session id in backup index entry {position}")
        if session_id in seen:
            raise ValueError(f"Duplicate session id in backup index: {session_id}")
        filename = record.get("file")
        if filename != f"{session_id}.json":
            raise ValueError(f"Invalid archive file name in backup index entry {position}")
        digest = record.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise ValueError(f"Invalid checksum in backup index entry {position}")
        size = record.get("bytes")
        if not _nonneg_int(size):
            raise ValueError(f"Invalid size in backup index entry {position}")
        archive = backup / filename
        if archive.is_symlink() or not archive.is_file():
            raise ValueError(f"Backup archive not found: {filename}")
        raw = archive.read_bytes()
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest.lower():
            raise ValueError(f"Backup archive does not match its index: {filename}")
        try:
            _parse_session_data(session_id, json.loads(raw.decode("utf-8")))
        except ValueError as exc:
            raise ValueError(f"Invalid session archive in backup: {filename}") from exc
        pending.append((session_id, raw))
        seen.add(session_id)
    return backup, pending


def verify_backup(backup_dir: Path) -> BackupReport:
    """Validate a raw backup without reading or changing the local sessions."""
    backup, pending = _validated_backup_archives(backup_dir)
    return BackupReport(backup=backup, sessions=len(pending), bytes=sum(len(raw) for _, raw in pending))


def restore_all_sessions(backup_dir: Path) -> RestoreReport:
    """Validate a raw backup and copy missing archives into the sessions directory."""
    _, pending = _validated_backup_archives(backup_dir)

    restored = 0
    skipped = 0
    for session_id, raw in pending:
        raw_path = SESSIONS_DIR / f"{session_id}.json"
        if raw_path.exists() or raw_path.is_symlink():
            skipped += 1
            continue
        target = _session_path(session_id)
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            _publish_session_bytes(target, raw, create_only=True)
        except FileExistsError:
            skipped += 1
        else:
            restored += 1
    return RestoreReport(restored=restored, skipped=skipped)
