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
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB
MAX_TOOL_OUTPUT_CHARS = 32_768
MAX_PRIVATE_PASSES = 64
MAX_PRIVATE_ATTR_SCAN = 4096
MAX_JSON_DEPTH = 64
MAX_JSON_INT_DIGITS = 4300
MAX_OBS_ID_DIGITS = 20
SEMANTIC_MIN_QUERY_CHARS = 20

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_VALID_ACTIONS = frozenset({"health", "recall", "search", "semantic", "timeline", "observations", "save"})
_RESULT_BUCKET_TYPES = frozenset({"observations", "sessions", "prompts", "all"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WORKER_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|\*{1,2})?(?:Observations|Timeline|Relevant Past Work|Recent Observations|Search Results)\b",
    re.IGNORECASE,
)
_TIMELINE_TABLE_HEADER_RE = re.compile(
    r"^\s*\|\s*(?:ID|#)\s*\|.*\b(?:Time|Date|Title|Type|Summary|Read|Work|Tokens)\b",
    re.IGNORECASE,
)
_SEMANTIC_LIST_ID_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+#(\d{1,20})\b")
_TIMELINE_TABLE_ROW_ID_RE = re.compile(r"^\s*\|\s*#?(\d{1,20})\s*\|")
_OBSERVATION_ENTRY_ID_RE = re.compile(r"^\s*(?:[-*]\s*)?Observation\s+#(\d{1,20})\b", re.IGNORECASE)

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
_USER_PROMPT_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*|\*{1,2}|💬\s*)?User Prompt\s+#\d+\b",
    re.IGNORECASE,
)
_QUERY_ECHO_OPEN_RE = re.compile(
    r"^(?:\s*#{1,6}\s+)?(?:Timeline\s+for\s+query:\s*|No\s+observations\s+found\s+matching\s+|Found\s+observation\s+matching\s+)(.*)$",
    re.IGNORECASE,
)
_QUERY_ECHO_NO_MATCH_END_RE = re.compile(r'"\.\s*Try\s+a\s+different\s+search\s+query\.?$', re.IGNORECASE)
_QUERY_ECHO_NO_CTX_END_RE = re.compile(r'",\s*but\s+no\s+timeline\s+context\s+available\b', re.IGNORECASE)


def _is_truthy(value: str | None) -> bool:
    return bool(value and value.strip().lower() in _TRUTHY)


def _has_ascii_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_token(raw_token: object) -> str | None:
    if raw_token is None:
        return None
    if not isinstance(raw_token, str):
        raise ValueError("Claude-Mem token must be a string")
    if not raw_token:
        return None
    if any(ord(ch) <= 32 or ord(ch) >= 127 for ch in raw_token):
        raise ValueError("Claude-Mem token must be printable ASCII without whitespace or control characters")
    return raw_token


def _bounded_obs_id(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value <= 0 or len(str(value)) > MAX_OBS_ID_DIGITS:
            return None
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.isdigit() and len(cleaned) <= MAX_OBS_ID_DIGITS:
            parsed = int(cleaned)
            return parsed if parsed > 0 else None
    return None


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant {token!r} is not allowed")


def _bounded_parse_int(token: str) -> int:
    digits = token.lstrip("+-")
    if len(digits) > MAX_JSON_INT_DIGITS:
        raise ValueError(f"JSON integer exceeds {MAX_JSON_INT_DIGITS} digits")
    return int(token)


def _check_json_depth(value: Any, max_depth: int = MAX_JSON_DEPTH) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON nesting depth exceeds {max_depth}")
        if isinstance(node, dict):
            for child in node.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
        elif isinstance(node, list):
            for child in node:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))


def _is_payload_refusal(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    return (
        data.get("isError") is True
        or data.get("ok") is False
        or data.get("success") is False
    )


def validate_project(project: object) -> str:
    """Require a single-line non-empty project name so memory calls fail closed."""
    if not isinstance(project, str) or _has_ascii_control(project) or not project.strip():
        raise ValueError("project must be a non-empty string")
    return project.strip()


def validate_base_url(
    base_url: str,
    *,
    allow_remote: bool = False,
    has_credentials: bool = False,
) -> tuple[str, str, int | None, str]:
    """Validate worker URL and enforce loopback-only access unless explicitly enabled."""
    if not isinstance(base_url, str) or _has_ascii_control(base_url) or not base_url.strip():
        raise ValueError("base_url must be a non-empty http(s) URL")
    cleaned = base_url.strip()
    try:
        parts = urlsplit(cleaned)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or "%" in parts.netloc
            or "%" in parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError("invalid URL components")
        port = parts.port
    except ValueError as exc:
        raise ValueError("base_url must be an absolute http(s) root URL without credentials, path, query, or fragment") from exc

    host = parts.hostname.lower()
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        try:
            ip_obj = ipaddress.ip_address(host)
            is_loopback = ip_obj.is_loopback or (
                isinstance(ip_obj, ipaddress.IPv6Address)
                and ip_obj.ipv4_mapped is not None
                and ip_obj.ipv4_mapped.is_loopback
            )
        except ValueError:
            is_loopback = False
    if not is_loopback:
        if not allow_remote:
            raise ValueError(f"refusing non-loopback Claude-Mem worker host {parts.hostname!r}")
        if parts.scheme != "https":
            raise ValueError("non-loopback Claude-Mem worker URLs must use https://")

    return parts.scheme, parts.hostname, port, ""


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


def _mask_timeline_query_echo(text: str, query: str | None) -> str:
    """Replace an exact echoed timeline query string with empty quotes for ID parsing only."""
    if not text or not isinstance(query, str) or not query:
        return text
    masked = text
    for prefix in (
        "Timeline for query: ",
        "No observations found matching ",
        "Found observation matching ",
    ):
        needle = f'{prefix}"{query}"'
        if needle in masked:
            masked = masked.replace(needle, f'{prefix}""')
    return masked


def _extract_ids_from_text(text: str, *, query: str | None = None) -> list[int]:
    """Extract structural observation IDs while isolating User Prompt and query-echo blocks."""
    seen: set[int] = set()
    ids: list[int] = []
    in_user_prompt = False
    in_worker_table = False
    in_query_echo = False
    query_echo_quotes = 0
    parse_text = _mask_timeline_query_echo(text or "", query)
    for line in parse_text.splitlines():
        stripped = line.strip()
        if in_query_echo:
            if _TIMELINE_TABLE_HEADER_RE.match(line):
                in_query_echo = False
                in_worker_table = True
                continue
            query_echo_quotes += stripped.count('"')
            if _QUERY_ECHO_NO_MATCH_END_RE.search(stripped) or _QUERY_ECHO_NO_CTX_END_RE.search(stripped):
                in_query_echo = False
                continue
            if stripped.endswith('"') and query_echo_quotes % 2 == 0:
                in_query_echo = False
                continue
            if stripped.startswith("**Anchor:** Observation #") or stripped.startswith("**Window:** "):
                in_query_echo = False
            continue

        echo_match = _QUERY_ECHO_OPEN_RE.match(line)
        if echo_match is not None:
            rest = echo_match.group(1)
            rest_lstrip = rest.lstrip()
            rest_rstrip = rest.rstrip()
            if rest_lstrip.startswith('"'):
                quote_count = rest_rstrip.count('"')
                if (
                    _QUERY_ECHO_NO_MATCH_END_RE.search(rest_rstrip)
                    or _QUERY_ECHO_NO_CTX_END_RE.search(rest_rstrip)
                    or (rest_rstrip.endswith('"') and quote_count >= 2 and quote_count % 2 == 0)
                ):
                    continue
                in_query_echo = True
                query_echo_quotes = quote_count
                in_worker_table = False
                continue
            continue

        if _USER_PROMPT_HEADING_RE.match(line):
            in_user_prompt = True
            in_worker_table = False
            continue
        if in_user_prompt:
            if _TIMELINE_TABLE_HEADER_RE.match(line):
                in_user_prompt = False
                in_worker_table = True
                continue
            if _WORKER_SECTION_HEADING_RE.match(line):
                in_user_prompt = False
                in_worker_table = False
                continue
            if _OBSERVATION_ENTRY_ID_RE.match(line):
                in_user_prompt = False
                in_worker_table = False
            else:
                continue

        if _TIMELINE_TABLE_HEADER_RE.match(line):
            in_worker_table = True
            continue
        if in_worker_table:
            stripped = line.strip()
            if not stripped or not stripped.startswith("|"):
                in_worker_table = False
            else:
                if set(stripped.replace("|", "").replace("-", "").replace(":", "").strip()) == set():
                    continue
                row_m = _TIMELINE_TABLE_ROW_ID_RE.match(line)
                if row_m:
                    obs_id = _bounded_obs_id(row_m.group(1))
                    if obs_id is not None and obs_id not in seen:
                        seen.add(obs_id)
                        ids.append(obs_id)
                continue

        m = _SEMANTIC_LIST_ID_RE.match(line) or _OBSERVATION_ENTRY_ID_RE.match(line)
        if not m and line.lstrip().startswith("|"):
            m = _TIMELINE_TABLE_ROW_ID_RE.match(line)
        if m:
            obs_id = _bounded_obs_id(m.group(1))
            if obs_id is not None and obs_id not in seen:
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
        if not isinstance(item_proj, str) or item_proj != project:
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
        self._token = _validate_token(raw_token)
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

    def __repr__(self) -> str:
        token_state = "***" if self._token else None
        return f"ClaudeMemClient(base_url={self.base_url!r}, allow_save={self.allow_save!r}, token={token_state!r})"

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
    ) -> tuple[bool, int | None, Any, str | None, bool]:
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
            if 300 <= response.status < 400:
                return False, response.status, None, f"redirect HTTP {response.status} refused", True

            cl_headers = response.headers.get_all("Content-Length") or []
            expected_length: int | None = None
            if len(cl_headers) > 1:
                return False, response.status, None, "conflicting Content-Length headers", True
            if len(cl_headers) == 1:
                raw_cl = cl_headers[0].strip()
                if not raw_cl or not raw_cl.isascii() or not raw_cl.isdigit() or len(raw_cl) > MAX_OBS_ID_DIGITS:
                    return False, response.status, None, "invalid Content-Length header", True
                expected_length = int(raw_cl)
                if expected_length > self.max_response_bytes:
                    return False, response.status, None, f"response exceeds {self.max_response_bytes} bytes", True

            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(min(65536, self.max_response_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_response_bytes:
                    return False, response.status, None, f"response exceeds {self.max_response_bytes} bytes", True
                chunks.append(chunk)
            if expected_length is not None and total != expected_length:
                return False, response.status, None, f"Content-Length mismatch ({total}/{expected_length} bytes)", True
            if response.status in (401, 403):
                return False, response.status, None, f"HTTP {response.status}", True
            if not 200 <= response.status < 300:
                return False, response.status, None, f"HTTP {response.status}", False

            raw_body = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if not raw_body:
                return True, response.status, {}, None, False
            try:
                parsed = json.loads(
                    raw_body,
                    parse_constant=_reject_non_finite_constant,
                    parse_int=_bounded_parse_int,
                )
                _check_json_depth(parsed, MAX_JSON_DEPTH)
            except (ValueError, RecursionError) as exc:
                return False, response.status, None, f"invalid JSON response: {exc}", True
            return True, response.status, parsed, None, False
        except http.client.HTTPException as exc:
            return False, None, None, str(exc), True
        except (OSError, ValueError, RecursionError) as exc:
            return False, None, None, str(exc), False
        finally:
            conn.close()

    def health(self) -> dict[str, Any]:
        """Probe GET /api/health (exempt from local API token; requires explicit positive confirmation)."""
        ok, status, data, error, _sec = self._request_json("GET", "/api/health", include_auth=False)
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {"ok": False, "offline": True, "status_code": status, "error": error or "worker unhealthy"}
        status_val = str(data.get("status", "")).strip().lower()
        confirmed = data.get("ok") is True or data.get("healthy") is True or status_val in {"ok", "healthy", "ready"}
        if not confirmed:
            return {"ok": False, "offline": True, "status_code": status, "error": "health check lacked positive confirmation"}
        return {"ok": True, "offline": False, **data}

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

        ok, status, data, error, sec_err = self._request_json("GET", "/api/search", params=params)
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {
                "observations": [],
                "sessions": [],
                "prompts": [],
                "totalResults": 0,
                "query": query,
                "offline": True,
                "security_error": sec_err or _is_payload_refusal(data),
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
        """Step 1b semantic fallback via POST /api/context/semantic (strictly >= 20 code points)."""
        proj = validate_project(project)
        if not isinstance(query, str):
            raise TypeError("query must be a string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        cleaned = query.strip()
        if len(cleaned) < SEMANTIC_MIN_QUERY_CHARS:
            return {"context": "", "ids": [], "count": 0, "skipped": True, "offline": False}

        ok, status, data, error, sec_err = self._request_json(
            "POST",
            "/api/context/semantic",
            body={"q": cleaned, "project": proj, "limit": limit, "format": "index"},
        )
        if not ok or not isinstance(data, dict) or _is_payload_refusal(data):
            return {
                "context": "",
                "ids": [],
                "count": 0,
                "offline": True,
                "security_error": sec_err or _is_payload_refusal(data),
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
            if _bounded_obs_id(anchor) is None:
                raise ValueError("anchor must be a positive integer (<= 20 digits)")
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

        ok, status, data, error, _sec = self._request_json("GET", "/api/timeline", params=params)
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
        if _is_payload_refusal(data):
            return {
                "text": text,
                "ids": [],
                "content": content,
                "offline": False,
                "error": text or "timeline returned an error",
            }
        return {
            "text": text,
            "ids": _extract_ids_from_text(text, query=params.get("query") if not has_anchor else None),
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
            bounded = _bounded_obs_id(item)
            if bounded is None or isinstance(item, str):
                raise ValueError("ids must contain positive integers only (<= 20 digits)")
            if bounded not in seen:
                seen.add(bounded)
                normalized.append(bounded)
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
        ok, _status, data, _error, _sec = self._request_json("POST", "/api/observations/batch", body=body)
        if not ok or _is_payload_refusal(data):
            return []
        if isinstance(data, list):
            raw_observations = data
        elif isinstance(data, dict) and isinstance(data.get("observations"), list):
            raw_observations = data["observations"]
        else:
            return []
        expected_ids = set(normalized)
        scoped: list[dict] = []
        for item in _filter_by_project(raw_observations, proj):
            item_id = _bounded_obs_id(item.get("id"))
            if item_id is not None and item_id in expected_ids:
                scoped.append(item)
        return scoped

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
        """Run 3-step progressive disclosure: search (+ semantic >=20-char fallback) -> timeline -> batch."""
        proj = validate_project(project)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        cleaned_query = query.strip()

        search_res = self.search(cleaned_query, proj, obs_type=obs_type, limit=limit)
        if search_res.get("security_error"):
            return {
                "project": proj,
                "query": cleaned_query,
                "ids": [],
                "observations": [],
                "sessions": [],
                "prompts": [],
                "offline": True,
                "error": search_res.get("error") or "security/protocol refusal",
            }

        candidate_ids: list[int] = []
        for obs in search_res["observations"]:
            obs_id = _bounded_obs_id(obs.get("id"))
            if obs_id is not None and obs_id not in candidate_ids:
                candidate_ids.append(obs_id)

        semantic_res: dict[str, Any] | None = None
        if not candidate_ids and len(cleaned_query) >= SEMANTIC_MIN_QUERY_CHARS and not (isinstance(obs_type, str) and obs_type.strip()):
            semantic_res = self.semantic_context(cleaned_query, proj, limit=limit)
            if semantic_res.get("security_error"):
                return {
                    "project": proj,
                    "query": cleaned_query,
                    "ids": [],
                    "observations": [],
                    "sessions": search_res["sessions"],
                    "prompts": search_res["prompts"],
                    "offline": True,
                    "error": semantic_res.get("error") or "security/protocol refusal",
                }
            for obs_id in semantic_res.get("ids", []):
                bounded = _bounded_obs_id(obs_id)
                if bounded is not None and bounded not in candidate_ids:
                    candidate_ids.append(bounded)

        timeline_res: dict[str, Any] | None = None
        if include_timeline:
            if candidate_ids:
                timeline_res = self.timeline(
                    project=proj,
                    anchor=candidate_ids[0],
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
            elif not search_res.get("offline") and not (isinstance(obs_type, str) and obs_type.strip()):
                timeline_res = self.timeline(
                    project=proj,
                    query=cleaned_query,
                    depth_before=depth_before,
                    depth_after=depth_after,
                )
                for obs_id in timeline_res.get("ids", []):
                    bounded = _bounded_obs_id(obs_id)
                    if bounded is not None and bounded not in candidate_ids:
                        candidate_ids.append(bounded)

        batch_ids = candidate_ids[:limit]
        observations = self.observations_batch(batch_ids, proj, limit=limit) if batch_ids else []
        offline = bool(search_res.get("offline")) and (semantic_res is None or bool(semantic_res.get("offline")))
        result: dict[str, Any] = {
            "project": proj,
            "query": cleaned_query,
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

        ok, status, data, error, _sec = self._request_json("POST", "/api/memory/save", body=body)
        if not ok:
            return {
                "saved": False,
                "offline": True,
                "status_code": status,
                "error": error or "memory save failed",
            }
        if isinstance(data, dict):
            if _is_payload_refusal(data) or data.get("saved") is False:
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

    def __repr__(self) -> str:
        return f"ClaudeMemTool(default_project={self.default_project!r}, client={self._client!r})"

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
