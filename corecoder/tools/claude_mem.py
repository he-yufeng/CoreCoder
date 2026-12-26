"""Opt-in Claude-Mem persistent cross-session memory tool and HTTP worker client."""

from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

from .base import Tool

DEFAULT_BASE_URL = "http://127.0.0.1:37777"
USER_AGENT = "claude-mem-corecoder/0.1.0"
DEFAULT_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TOOL_OUTPUT_CHARS = 32_768
MAX_PRIVATE_PASSES = 64
MAX_PRIVATE_ATTR_SCAN = 4096

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_VALID_ACTIONS = frozenset({"health", "recall", "search", "semantic", "timeline", "observations", "save"})
_RESULT_BUCKET_TYPES = frozenset({"observations", "sessions", "prompts", "all"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CONTROL_CHAR_RE = re.compile(r"[\r\n\x00]")

_PRIVATE_OPEN_CANDIDATE_RE = re.compile(r"<private(?=\s|>)", re.IGNORECASE)
_PRIVATE_CLOSE_RE = re.compile(r"</private(?:\s[^<>]*)?>", re.IGNORECASE)

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*$", re.IGNORECASE | re.DOTALL)
_BEARER_RE = re.compile(r"(?<![A-Za-z0-9])bearer(?:\s+|:\s*)[A-Za-z0-9._~+/=-]{4,}", re.IGNORECASE)
_SECRET_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|ant-[A-Za-z0-9-]+-)?[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?<![A-Za-z0-9])sk_(?:live|test)_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?<![A-Za-z0-9])(?:gh[pous]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{12,})\b"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{12,}\b"),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{12,}\b"),
    re.compile(r"(?<![A-Za-z0-9])xox[bpas]-[0-9A-Za-z-]{8,}\b"),
)
_USER_PROMPT_HEADING_RE = re.compile(r"\bUser Prompt\s+#\d+\b", re.IGNORECASE)
_OBS_ID_RE = re.compile(r"(?<![A-Za-z0-9_])#(\d+)\b")


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in _TRUTHY)


def validate_project(project: object) -> str:
    """Require a single-line non-empty project name so memory calls fail closed."""
    if not isinstance(project, str) or _CONTROL_CHAR_RE.search(project) or not project.strip():
        raise ValueError("project must be a non-empty string")
    return project.strip()


def validate_base_url(
    base_url: str,
    *,
    allow_remote: bool = False,
    has_credentials: bool = False,
) -> tuple[str, str, int | None, str]:
    """Validate worker URL and enforce loopback-only access unless explicitly enabled."""
    if not isinstance(base_url, str) or _CONTROL_CHAR_RE.search(base_url) or not base_url.strip():
        raise ValueError("base_url must be a non-empty http(s) URL")
    cleaned = base_url.strip().rstrip("/")
    try:
        parts = urlsplit(cleaned)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("invalid URL components")
        port = parts.port
    except ValueError as exc:
        raise ValueError("base_url must be an absolute http(s) URL without credentials, query, or fragment") from exc

    host = parts.hostname.lower()
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    if not is_loopback:
        if not allow_remote:
            raise ValueError(f"refusing non-loopback Claude-Mem worker host {parts.hostname!r}")
        if has_credentials and parts.scheme != "https":
            raise ValueError("credentialed non-loopback Claude-Mem worker URLs must use https://")

    base_path = parts.path.rstrip("/")
    return parts.scheme, parts.hostname, port, base_path


def _find_private_opener_end(text: str, start: int) -> tuple[int, bool]:
    """Return (end_index, hit_scan_cap). end_index == -1 if not a valid opener."""
    n = len(text)
    pos = start + 8  # len("<private")
    if pos >= n:
        return -1, False
    if text[pos] == ">":
        return pos + 1, False
    if not text[pos].isspace():
        return -1, False
    limit = min(n, pos + MAX_PRIVATE_ATTR_SCAN)
    quote: str | None = None
    saw_gt_in_quote = False
    j = pos + 1
    while j < limit:
        ch = text[j]
        if quote is None:
            if ch == ">":
                return j + 1, False
            if ch == "<":
                return -1, False
            if ch in ('"', "'"):
                quote = ch
        else:
            if ch == ">":
                saw_gt_in_quote = True
            elif ch == quote:
                quote = None
        j += 1
    return -1, (j >= pos + MAX_PRIVATE_ATTR_SCAN or (quote is not None and saw_gt_in_quote))


def _strip_private_tags(text: str) -> str:
    cleaned = text
    for _ in range(MAX_PRIVATE_PASSES):
        ranges: list[tuple[int, int]] = []
        stack: list[int] = []
        pos = 0
        n = len(cleaned)
        while pos < n:
            idx = cleaned.find("<", pos)
            if idx == -1:
                break
            low_slice = cleaned[idx : idx + 10].lower()
            if low_slice.startswith("</private"):
                close_m = _PRIVATE_CLOSE_RE.match(cleaned, idx)
                if close_m is not None:
                    if stack:
                        open_start = stack.pop()
                        if not stack:
                            ranges.append((open_start, close_m.end()))
                    pos = close_m.end()
                    continue
            if low_slice.startswith("<private") and _PRIVATE_OPEN_CANDIDATE_RE.match(cleaned, idx):
                end_pos, hit_cap = _find_private_opener_end(cleaned, idx)
                if hit_cap:
                    # Fail closed on oversized attribute opener or unclosed quoted >: redact to EOF.
                    outer = stack[0] if stack else idx
                    stack.clear()
                    ranges.append((outer, n))
                    break
                if end_pos != -1:
                    stack.append(idx)
                    pos = end_pos
                    continue
            pos = idx + 1

        if stack:
            ranges.append((stack[0], n))

        if ranges:
            parts: list[str] = []
            prev = 0
            for start_i, end_i in ranges:
                if start_i > prev:
                    parts.append(cleaned[prev:start_i])
                prev = max(prev, end_i)
            if prev < n:
                parts.append(cleaned[prev:])
            cleaned = "".join(parts)
            continue

        updated, count = _PRIVATE_CLOSE_RE.subn("", cleaned, count=1)
        if count == 0:
            break
        cleaned = updated
    else:
        raise ValueError("private-tag normalization exceeded pass limit")
    return cleaned


def redact_text(text: str) -> str:
    """Strip nested/unclosed <private> tags to EOF (linear-time) and scrub bearer tokens/keys."""
    if not isinstance(text, str):
        return ""
    current = _strip_private_tags(text)

    current = _PRIVATE_KEY_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _UNCLOSED_PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _BEARER_RE.sub("Bearer [REDACTED]", current)
    for pattern in _SECRET_PATTERNS:
        current = pattern.sub("[REDACTED_KEY]", current)
    return current


def redact_metadata(value: Any) -> Any:
    """Recursively redact metadata keys and values."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_metadata(item) for item in value]
    if isinstance(value, tuple):
        return [redact_metadata(item) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            if isinstance(raw_key, str):
                key = redact_text(raw_key).strip()
                if not key:
                    continue
            else:
                key = str(raw_key)
            cleaned[key] = redact_metadata(raw_val)
        return cleaned
    return value


def _extract_ids_from_text(text: str) -> list[int]:
    cleaned = _USER_PROMPT_HEADING_RE.sub(" ", text or "")
    seen: set[int] = set()
    ids: list[int] = []
    for match in _OBS_ID_RE.finditer(cleaned):
        obs_id = int(match.group(1))
        if obs_id > 0 and obs_id not in seen:
            seen.add(obs_id)
            ids.append(obs_id)
    return ids


def _filter_by_project(items: object, project: str) -> list[dict]:
    if not isinstance(items, list):
        return []
    filtered: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_proj = item.get("project")
        if not isinstance(item_proj, str) or item_proj.strip() != project:
            continue
        filtered.append(item)
    return filtered


class ClaudeMemClient:
    """Minimal stdlib HTTP client for the Claude-Mem worker API (:37777)."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        allow_remote: bool | None = None,
        allow_save: bool | None = None,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ):
        resolved_url = base_url or os.getenv("CORECODER_CLAUDE_MEM_URL") or os.getenv("CLAUDE_MEM_URL") or DEFAULT_BASE_URL
        if allow_remote is None:
            allow_remote = _is_truthy(os.getenv("CORECODER_CLAUDE_MEM_ALLOW_REMOTE"))
        if allow_save is None:
            allow_save = _is_truthy(os.getenv("CORECODER_CLAUDE_MEM_ALLOW_SAVE"))
        self.allow_save = bool(allow_save)
        raw_token = token if token is not None else (os.getenv("CLAUDE_MEM_TOKEN") or os.getenv("CLAUDE_MEM_API_TOKEN") or "")
        cleaned_token = raw_token.strip()
        if _CONTROL_CHAR_RE.search(cleaned_token):
            raise ValueError("Claude-Mem token must not contain newline or control characters")
        self._token = cleaned_token or None
        self.scheme, self.hostname, self.port, self.base_path = validate_base_url(
            resolved_url,
            allow_remote=bool(allow_remote),
            has_credentials=self._token is not None,
        )
        self.base_url = f"{self.scheme}://{self._format_netloc()}{self.base_path}"
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be a positive number")
        self.timeout = float(timeout)
        if not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool) or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer")
        self.max_response_bytes = max_response_bytes

    def _format_netloc(self) -> str:
        host = f"[{self.hostname}]" if ":" in self.hostname else self.hostname
        return f"{host}:{self.port}" if self.port is not None else host

    def _build_headers(self, *, include_auth: bool = True, has_body: bool = False) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        if include_auth and self._token:
            headers["X-Claude-Mem-Token"] = self._token
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _request_json(
        self,
        method: str,
        route: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        include_auth: bool = True,
    ) -> tuple[bool, int | None, Any, str | None]:
        path = f"{self.base_path}{route}"
        if params:
            path = f"{path}?{urlencode(params)}"
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = self._build_headers(include_auth=include_auth, has_body=payload is not None)
        conn_cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.hostname, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            expected_length = response.length
            if expected_length is not None and expected_length > self.max_response_bytes:
                return False, response.status, None, f"response exceeds {self.max_response_bytes} bytes"
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(min(65536, self.max_response_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_response_bytes:
                    return False, response.status, None, f"response exceeds {self.max_response_bytes} bytes"
                chunks.append(chunk)
            if expected_length is not None and total < expected_length:
                return False, response.status, None, f"truncated response ({total}/{expected_length} bytes)"
            raw_body = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if 300 <= response.status < 400:
                return False, response.status, None, f"redirect HTTP {response.status} refused"
            if not 200 <= response.status < 300:
                return False, response.status, None, f"HTTP {response.status}"
            if not raw_body:
                return True, response.status, {}, None
            try:
                parsed = json.loads(raw_body)
            except (ValueError, RecursionError) as exc:
                return False, response.status, None, f"invalid JSON response: {exc}"
            return True, response.status, parsed, None
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            return False, None, None, str(exc)
        finally:
            conn.close()

    def health(self) -> dict[str, Any]:
        """Probe GET /api/health (exempt from local API token)."""
        ok, status, data, error = self._request_json("GET", "/api/health", include_auth=False)
        if not ok:
            return {"ok": False, "offline": True, "status_code": status, "error": error or "worker unreachable"}
        if isinstance(data, dict):
            return {"ok": True, "offline": False, **data}
        return {"ok": True, "offline": False, "data": data}

    def search(
        self,
        query: str,
        project: str,
        *,
        obs_type: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Step 1 index discovery via GET /api/search?format=json."""
        proj = validate_project(project)
        if not isinstance(query, str):
            raise TypeError("query must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        params: dict[str, Any] = {
            "query": query,
            "project": proj,
            "limit": limit,
            "format": "json",
        }
        if isinstance(obs_type, str) and obs_type.strip():
            cleaned_type = obs_type.strip()
            if cleaned_type in _RESULT_BUCKET_TYPES:
                params["type"] = cleaned_type
            else:
                params["obs_type"] = cleaned_type

        ok, status, data, error = self._request_json("GET", "/api/search", params=params)
        if not ok or not isinstance(data, dict):
            return {
                "observations": [],
                "sessions": [],
                "prompts": [],
                "totalResults": 0,
                "query": query,
                "offline": True,
                "status_code": status,
                "error": error or "unexpected search response",
            }
        observations = _filter_by_project(data.get("observations"), proj)
        sessions = _filter_by_project(data.get("sessions"), proj)
        prompts = _filter_by_project(data.get("prompts"), proj)
        return {
            "observations": observations,
            "sessions": sessions,
            "prompts": prompts,
            "totalResults": len(observations) + len(sessions) + len(prompts),
            "query": data.get("query", query),
            "offline": False,
        }

    def semantic_context(self, query: str, project: str, *, limit: int = 10) -> dict[str, Any]:
        """Step 1b semantic fallback via POST /api/context/semantic (only when len(query.strip()) >= 3)."""
        proj = validate_project(project)
        if not isinstance(query, str):
            raise TypeError("query must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        cleaned = query.strip()
        if len(cleaned) < 3:
            return {"context": "", "ids": [], "count": 0, "skipped": True, "offline": False}

        ok, status, data, error = self._request_json(
            "POST",
            "/api/context/semantic",
            body={"q": cleaned, "project": proj, "limit": limit, "format": "index"},
        )
        if not ok or not isinstance(data, dict):
            return {
                "context": "",
                "ids": [],
                "count": 0,
                "offline": True,
                "status_code": status,
                "error": error or "unexpected semantic response",
            }
        context_text = data.get("context") if isinstance(data.get("context"), str) else ""
        ids = _extract_ids_from_text(context_text)
        count = data.get("count") if isinstance(data.get("count"), int) and not isinstance(data.get("count"), bool) else len(ids)
        return {"context": context_text, "ids": ids, "count": count, "offline": False}

    def timeline(
        self,
        *,
        project: str,
        anchor: int | None = None,
        query: str | None = None,
        depth_before: int = 5,
        depth_after: int = 5,
    ) -> dict[str, Any]:
        """Step 2 chronological context via GET /api/timeline (anchor XOR query)."""
        proj = validate_project(project)
        has_anchor = anchor is not None
        has_query = query is not None
        if has_anchor == has_query:
            raise ValueError("timeline requires exactly one of 'anchor' or 'query'")
        if has_anchor:
            if isinstance(anchor, bool) or not isinstance(anchor, int) or anchor <= 0:
                raise ValueError("anchor must be a positive integer")
        else:
            if not isinstance(query, str) or not query.strip():
                raise ValueError("query must be a non-empty string")
        if isinstance(depth_before, bool) or not isinstance(depth_before, int) or depth_before < 0:
            raise ValueError("depth_before must be a non-negative integer")
        if isinstance(depth_after, bool) or not isinstance(depth_after, int) or depth_after < 0:
            raise ValueError("depth_after must be a non-negative integer")

        params: dict[str, Any] = {
            "project": proj,
            "depth_before": depth_before,
            "depth_after": depth_after,
        }
        if has_anchor:
            params["anchor"] = anchor
        else:
            params["query"] = query.strip()

        ok, status, data, error = self._request_json("GET", "/api/timeline", params=params)
        if not ok or not isinstance(data, dict):
            return {
                "text": "",
                "ids": [],
                "content": [],
                "offline": True,
                "status_code": status,
                "error": error or "unexpected timeline response",
            }
        content = data.get("content") if isinstance(data.get("content"), list) else []
        parts = [block.get("text", "") for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)]
        text = "\n".join(parts)
        if data.get("isError") is True:
            return {
                "text": text,
                "ids": [],
                "content": content,
                "offline": False,
                "error": text or "timeline returned an error",
            }
        return {
            "text": text,
            "ids": _extract_ids_from_text(text),
            "content": content,
            "offline": False,
        }

    def observations_batch(
        self,
        ids: list[int],
        project: str,
        *,
        limit: int | None = None,
    ) -> list[dict]:
        """Step 3 full observations via POST /api/observations/batch (always countAccess=False)."""
        proj = validate_project(project)
        if not isinstance(ids, list):
            raise TypeError("ids must be a list of positive integers")
        normalized: list[int] = []
        seen: set[int] = set()
        for item in ids:
            if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                raise ValueError("ids must contain positive integers only")
            if item not in seen:
                seen.add(item)
                normalized.append(item)
        if not normalized:
            return []
        effective_limit = len(normalized) if limit is None else limit
        if isinstance(effective_limit, bool) or not isinstance(effective_limit, int) or effective_limit <= 0:
            raise ValueError("limit must be a positive integer")

        body: dict[str, Any] = {
            "ids": normalized,
            "project": proj,
            "countAccess": False,
            "limit": effective_limit,
        }
        ok, _status, data, _error = self._request_json("POST", "/api/observations/batch", body=body)
        if not ok:
            return []
        if isinstance(data, list):
            raw_observations = data
        elif isinstance(data, dict) and isinstance(data.get("observations"), list):
            raw_observations = data["observations"]
        else:
            return []
        return _filter_by_project(raw_observations, proj)

    def recall(
        self,
        query: str,
        project: str,
        *,
        obs_type: str | None = None,
        limit: int = 10,
        depth_before: int = 3,
        depth_after: int = 3,
        include_timeline: bool = True,
    ) -> dict[str, Any]:
        """Run 3-step progressive disclosure: search (+ semantic fallback) -> timeline -> observations batch."""
        proj = validate_project(project)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")

        search_res = self.search(query.strip(), proj, obs_type=obs_type, limit=limit)
        candidate_ids: list[int] = []
        for obs in search_res["observations"]:
            obs_id = obs.get("id")
            if isinstance(obs_id, int) and not isinstance(obs_id, bool) and obs_id > 0 and obs_id not in candidate_ids:
                candidate_ids.append(obs_id)

        semantic_res: dict[str, Any] | None = None
        if not candidate_ids and len(query.strip()) >= 3:
            semantic_res = self.semantic_context(query.strip(), proj, limit=limit)
            for obs_id in semantic_res.get("ids", []):
                if obs_id not in candidate_ids:
                    candidate_ids.append(obs_id)

        timeline_res: dict[str, Any] | None = None
        if include_timeline:
            if candidate_ids:
                timeline_res = self.timeline(
                    project=proj,
                    anchor=candidate_ids[0],
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
            elif not search_res.get("offline"):
                timeline_res = self.timeline(
                    project=proj,
                    query=query.strip(),
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
                for obs_id in timeline_res.get("ids", []):
                    if obs_id not in candidate_ids:
                        candidate_ids.append(obs_id)

        batch_ids = candidate_ids[:limit]
        observations = self.observations_batch(batch_ids, proj, limit=limit) if batch_ids else []
        offline = bool(search_res.get("offline")) and (semantic_res is None or bool(semantic_res.get("offline")))
        result: dict[str, Any] = {
            "project": proj,
            "query": query.strip(),
            "ids": batch_ids,
            "observations": observations,
            "sessions": search_res["sessions"],
            "prompts": search_res["prompts"],
            "offline": offline,
        }
        if timeline_res is not None and timeline_res.get("text"):
            result["timeline"] = timeline_res["text"]
        if offline and search_res.get("error"):
            result["error"] = search_res["error"]
        return result

    def save(
        self,
        text: str,
        project: str,
        *,
        title: str | None = None,
        metadata: dict[str, Any] | None = None,
        cwd: str | None = None,
        allow_save: bool | None = None,
    ) -> dict[str, Any]:
        """Opt-in durable save via POST /api/memory/save with privacy/secret redaction."""
        proj = validate_project(project)
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if metadata is not None and not isinstance(metadata, dict):
            raise TypeError("metadata must be an object")

        enabled = self.allow_save if allow_save is None else bool(allow_save)
        if not enabled:
            return {"saved": False, "skipped": True, "reason": "save disabled (opt-in only)", "offline": False}

        redacted_text = redact_text(text).strip()
        if not redacted_text:
            return {"saved": False, "skipped": True, "reason": "empty after redaction", "offline": False}

        body: dict[str, Any] = {
            "text": redacted_text,
            "project": proj,
        }
        if title is not None:
            if not isinstance(title, str):
                raise ValueError("title must be a string")
            redacted_title = redact_text(title).strip()
            if redacted_title:
                body["title"] = redacted_title
        if metadata is not None:
            body["metadata"] = redact_metadata(metadata)
        if isinstance(cwd, str) and cwd.strip():
            body["cwd"] = cwd.strip()

        ok, status, data, error = self._request_json("POST", "/api/memory/save", body=body)
        if not ok:
            return {
                "saved": False,
                "offline": True,
                "status_code": status,
                "error": error or "memory save failed",
            }
        if isinstance(data, dict):
            if data.get("success") is False or data.get("saved") is False or data.get("ok") is False:
                return {"saved": False, "offline": False, **data}
            return {"saved": True, "offline": False, **data}
        return {"saved": True, "offline": False, "data": data}


class ClaudeMemTool(Tool):
    """Opt-in CoreCoder tool for Claude-Mem progressive disclosure recall and durable saves."""

    name = "claude_mem"
    description = (
        "Query or explicitly save persistent cross-session memory via Claude-Mem. "
        "Prefer action='recall' for 3-step progressive disclosure (search -> timeline -> observations) "
        "and use action='save' only when the user asks or a durable decision/fix should be stored."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": sorted(_VALID_ACTIONS),
                "description": "Operation: recall (3-step), search, semantic, timeline, observations, save, or health",
            },
            "project": {
                "type": "string",
                "description": "Project namespace for strict memory isolation (required for project-scoped actions)",
            },
            "query": {
                "type": "string",
                "description": "Search query (used by recall, search, semantic, or timeline when anchor is omitted)",
            },
            "anchor": {
                "type": "integer",
                "description": "Observation ID anchor for timeline (mutually exclusive with query)",
            },
            "ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Observation IDs for action='observations'",
            },
            "obs_type": {
                "type": "string",
                "description": "Optional observation type filter for search/recall",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum results to return (default 10)",
            },
            "depth_before": {
                "type": "integer",
                "description": "Timeline entries before anchor (default 3)",
            },
            "depth_after": {
                "type": "integer",
                "description": "Timeline entries after anchor (default 3)",
            },
            "text": {
                "type": "string",
                "description": "Memory content to save for action='save' (<private> tags and secrets are redacted)",
            },
            "title": {
                "type": "string",
                "description": "Optional short title for action='save'",
            },
            "metadata": {
                "type": "object",
                "description": "Optional structured metadata for action='save'",
            },
            "cwd": {
                "type": "string",
                "description": "Optional working directory for action='save'",
            },
        },
        "required": ["action"],
    }

    def __init__(
        self,
        client: ClaudeMemClient | None = None,
        *,
        base_url: str | None = None,
        token: str | None = None,
        default_project: str | None = None,
        allow_remote: bool | None = None,
        allow_save: bool | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self._client = client or ClaudeMemClient(
            base_url=base_url,
            token=token,
            allow_remote=allow_remote,
            allow_save=allow_save,
            timeout=timeout,
        )
        if default_project is not None:
            self.default_project: str | None = validate_project(default_project)
        else:
            self.default_project = None

    def _resolve_project(self, project: str | None) -> str:
        # Lock configured default_project against mismatched model-supplied project overrides.
        if self.default_project is not None:
            if project is not None:
                requested = validate_project(project)
                if requested != self.default_project:
                    raise ValueError(
                        f"project {requested!r} conflicts with configured default_project {self.default_project!r}"
                    )
            return self.default_project
        return validate_project(project)

    def execute(
        self,
        action: str,
        project: str | None = None,
        query: str | None = None,
        anchor: int | None = None,
        ids: list[int] | None = None,
        obs_type: str | None = None,
        limit: int = 10,
        depth_before: int = 3,
        depth_after: int = 3,
        text: str | None = None,
        title: str | None = None,
        metadata: dict[str, Any] | None = None,
        cwd: str | None = None,
    ) -> str:
        if not isinstance(action, str) or action not in _VALID_ACTIONS:
            return f"Error: invalid action {action!r}; expected one of {sorted(_VALID_ACTIONS)}"
        try:
            if action == "health":
                result: Any = self._client.health()
            elif action == "recall":
                proj = self._resolve_project(project)
                if not isinstance(query, str) or not query.strip():
                    return "Error: recall requires a non-empty 'query' string"
                result = self._client.recall(
                    query,
                    proj,
                    obs_type=obs_type,
                    limit=limit,
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
            elif action == "search":
                proj = self._resolve_project(project)
                if query is None:
                    query = ""
                result = self._client.search(query, proj, obs_type=obs_type, limit=limit)
            elif action == "semantic":
                proj = self._resolve_project(project)
                if not isinstance(query, str):
                    return "Error: semantic requires a 'query' string"
                result = self._client.semantic_context(query, proj, limit=limit)
            elif action == "timeline":
                proj = self._resolve_project(project)
                result = self._client.timeline(
                    project=proj,
                    anchor=anchor,
                    query=query,
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
            elif action == "observations":
                proj = self._resolve_project(project)
                if ids is None:
                    return "Error: observations requires an 'ids' list"
                result = {"observations": self._client.observations_batch(ids, proj, limit=limit)}
            else:
                proj = self._resolve_project(project)
                if not isinstance(text, str):
                    return "Error: save requires a 'text' string"
                result = self._client.save(text, proj, title=title, metadata=metadata, cwd=cwd)
        except (TypeError, ValueError) as exc:
            return f"Error: {exc}"

        serialized = json.dumps(result, ensure_ascii=False, indent=2)
        if len(serialized) > MAX_TOOL_OUTPUT_CHARS:
            return serialized[: MAX_TOOL_OUTPUT_CHARS - 20] + "\n... (truncated)"
        return serialized


def load_claude_mem_tools(
    *,
    enabled: bool | None = None,
    base_url: str | None = None,
    token: str | None = None,
    default_project: str | None = None,
    allow_remote: bool | None = None,
    allow_save: bool | None = None,
) -> list[Tool]:
    """Return [ClaudeMemTool] only when explicitly opted in via arg or CORECODER_CLAUDE_MEM."""
    if enabled is None:
        enabled = _is_truthy(os.getenv("CORECODER_CLAUDE_MEM"))
    if not enabled:
        return []
    project = default_project if default_project is not None else os.getenv("CORECODER_CLAUDE_MEM_PROJECT")
    return [
        ClaudeMemTool(
            base_url=base_url,
            token=token,
            default_project=project,
            allow_remote=allow_remote,
            allow_save=allow_save,
        )
    ]
