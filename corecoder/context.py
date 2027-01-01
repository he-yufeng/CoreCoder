"""Multi-layer context compression.

Claude Code uses a 4-layer strategy:
  1. HISTORY_SNIP   - trim old tool outputs to a one-line summary
  2. Microcompact   - LLM-powered summary of old turns (cached)
  3. CONTEXT_COLLAPSE - aggressive compression when nearing hard limit
  4. Autocompact    - periodic background compaction

CoreCoder implements the same idea in 3 layers:
  Layer 1 (tool_snip)   - replace verbose tool results with truncated versions
  Layer 2 (summarize)   - LLM-powered summary of old conversation
  Layer 3 (hard_collapse) - last resort: drop everything except summary + recent
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .llm import LLM

_CJK_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿　-〿＀-･]")
_SYMBOL_RE = re.compile(r"[^\w\s]")


def _approx_tokens(text: str) -> int:
    """Rough token count: CJK ~1.5 chars/token, symbol-dense code ~2.8,
    other prose ~3.4. Flat 3-chars counting reads a Chinese-heavy session at
    half its real size, so compression would trigger too late; round up."""
    cjk = len(_CJK_RE.findall(text))
    rest = len(text) - cjk
    dense = rest > 0 and len(_SYMBOL_RE.findall(text)) / len(text) > 0.25
    return math.ceil(cjk / 1.5) + int(rest / (2.8 if dense else 3.4))


def estimate_tokens(messages: list[dict]) -> int:
    total = 0
    for m in messages:
        if isinstance(content := m.get("content"), str) and content:
            total += _approx_tokens(content)
        if m.get("tool_calls"):
            total += _approx_tokens(str(m["tool_calls"]))
    return total


def context_usage(messages: list[dict]) -> dict:
    """Break down the message buffer using the compactor's token estimate."""
    counts = dict.fromkeys(("dialogue", "summary", "tool_calls", "tool_results", "other"), 0)
    by_role = {"user": "dialogue", "assistant": "dialogue", "tool": "tool_results"}
    summary_end = 2 if ContextManager.has_summary_prefix(messages) else 0
    unestimated = 0
    for index, message in enumerate(messages):
        content = message.get("content")
        if isinstance(content, str):
            component = "summary" if index < summary_end else by_role.get(message.get("role"), "other")
            counts[component] += _approx_tokens(content)
        elif content is not None:
            unestimated += 1
        if calls := message.get("tool_calls"):
            counts["tool_calls"] += _approx_tokens(str(calls))
    return {"estimated_tokens": sum(counts.values()), "by_component": counts,
            "unestimated_content_messages": unestimated}


class ContextManager:
    def __init__(self, max_tokens: int = 128_000):
        self.max_tokens = max_tokens
        # layer thresholds (fraction of max_tokens)
        self._snip_at = int(max_tokens * 0.50)    # 50% -> snip tool outputs
        self._summarize_at = int(max_tokens * 0.70)  # 70% -> LLM summarize
        self._collapse_at = int(max_tokens * 0.90)   # 90% -> hard collapse

    @property
    def compaction_thresholds(self) -> tuple[int, int, int]:
        return self._snip_at, self._summarize_at, self._collapse_at

    def maybe_compress(self, messages: list[dict], llm: LLM | None = None, *, force: bool = False) -> bool:
        """Apply compression layers as needed. Returns True if any compression happened."""
        current = estimate_tokens(messages)
        compressed = False

        # Layer 1: snip verbose tool outputs; the trailing ones are still unread, so only near the limit
        for limit, end in ((0 if force else self._snip_at, self._safe_split(messages, 1)), (self._collapse_at, None)):
            if current > limit and self._snip_tool_outputs(messages[:end]):
                compressed = True
                current = estimate_tokens(messages)

        # Layer 2: LLM-powered summarization of old turns
        if (current > self._summarize_at or (force and len(messages) > 10)) and len(messages) > 10 and self._summarize_old(messages, llm, keep_recent=8):
            compressed = True
            current = estimate_tokens(messages)

        # Layer 3: hard collapse - last resort
        if current > self._collapse_at and len(messages) > 4:
            self._hard_collapse(messages, llm)
            compressed = True

        return compressed

    @staticmethod
    def _snip_tool_outputs(messages: list[dict]) -> bool:
        """Layer 1: Truncate tool results over 1500 chars to their first/last lines.

        This mirrors Claude Code's HISTORY_SNIP which replaces old tool outputs
        with a one-line summary to reclaim context space.
        """
        changed = False
        for m in messages:
            if m.get("role") != "tool":
                continue
            content = m.get("content")
            if not isinstance(content, str) or len(content) <= 1500:
                continue
            lines = content.splitlines()
            if len(lines) <= 6:
                continue
            # keep first 3 + last 3 lines
            snipped = (
                "\n".join(lines[:3])
                + f"\n... ({len(lines)} lines, snipped to save context) ...\n"
                + "\n".join(lines[-3:])
            )
            m["content"] = snipped
            changed = True
        return changed

    @staticmethod
    def _safe_split(messages: list[dict], keep_recent: int) -> int:
        """Index where the kept tail should start.

        Walk the boundary back so a 'tool' result is never separated from the
        assistant message whose tool_calls produced it - an orphaned tool
        message has no preceding tool_calls and OpenAI-compatible APIs reject it.
        """
        split = max(0, len(messages) - keep_recent)
        while split > 0 and messages[split].get("role") == "tool":
            split -= 1
        return split

    _SUMMARY_MARKER = "[Context compressed - conversation summary]"
    _COLLAPSE_MARKER = "[Hard context reset]"
    _SUMMARY_ACK = "Got it, I have the context from our earlier conversation."
    _COLLAPSE_ACK = "Context restored. Continuing from where we left off."

    @classmethod
    def has_summary_prefix(cls, messages: list[dict]) -> bool:
        if len(messages) < 2 or messages[0].get("role") != "user":
            return False
        content = messages[0].get("content")
        if not isinstance(content, str):
            return False
        return any(
            content.startswith(marker + "\n") and messages[1] == {"role": "assistant", "content": ack}
            for marker, ack in ((cls._SUMMARY_MARKER, cls._SUMMARY_ACK), (cls._COLLAPSE_MARKER, cls._COLLAPSE_ACK))
        )

    @classmethod
    def _split_prior_summary(cls, messages: list[dict]) -> tuple[str, list[dict]]:
        """Separate a summary this manager wrote from the turns after it.

        Re-summarizing a summary loses detail a little at a time: after a few
        compressions an early fact is gone even though every step looked
        reasonable. Carry the earlier summary forward verbatim and summarize
        only the turns that arrived since.
        """
        if len(messages) >= 2 and messages[0].get("role") == "user":
            head = raw if isinstance(raw := messages[0].get("content"), str) else ""
            for marker in (cls._SUMMARY_MARKER, cls._COLLAPSE_MARKER):
                if head.startswith(marker):
                    prior = head[len(marker):].lstrip("\n")
                    rest = messages[1:]
                    if rest and rest[0].get("role") == "assistant":
                        rest = rest[1:]
                    return prior, rest
        return "", messages

    def _summarize_old(self, messages: list[dict], llm: LLM | None,
                       keep_recent: int = 8) -> bool:
        """Layer 2: Summarize old conversation, keep recent messages intact."""
        if len(messages) <= keep_recent:
            return False

        split = self._safe_split(messages, keep_recent)
        old = messages[:split]
        tail = messages[split:]

        prior, fresh = self._split_prior_summary(old)
        if prior and not fresh:
            return False
        summary = self._get_summary(fresh, llm)
        if prior:
            summary = f"{prior}\n{summary}"

        messages.clear()
        messages.append({
            "role": "user",
            "content": f"{self._SUMMARY_MARKER}\n{summary}",
        })
        messages.append({
            "role": "assistant",
            "content": self._SUMMARY_ACK,
        })
        messages.extend(tail)
        return True

    def _hard_collapse(self, messages: list[dict], llm: LLM | None):
        """Layer 3: Emergency compression. Keep only last 4 messages + summary."""
        split = self._safe_split(messages, 4 if len(messages) > 4 else 2)
        tail = messages[split:]
        prior, fresh = self._split_prior_summary(messages[:split])
        summary = self._get_summary(fresh, llm) if fresh else ""
        if prior:
            summary = f"{prior}\n{summary}" if summary else prior

        messages.clear()
        messages.append({
            "role": "user",
            "content": f"{self._COLLAPSE_MARKER}\n{summary}",
        })
        messages.append({
            "role": "assistant",
            "content": self._COLLAPSE_ACK,
        })
        messages.extend(tail)

    def _get_summary(self, messages: list[dict], llm: LLM | None) -> str:
        """Generate summary via LLM or fallback to extraction."""
        flat = self._flatten(messages)

        if llm:
            try:
                resp = llm.chat(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Compress this conversation into a brief summary. "
                                "Preserve: file paths edited, key decisions made, "
                                "errors encountered, current task state. "
                                "Drop: verbose command output, code listings, "
                                "redundant back-and-forth."
                            ),
                        },
                        {"role": "user", "content": flat[:15000]},
                    ],
                )
                return resp.content
            except Exception:  # noqa: BLE001, S110
                # summarization is best-effort; fall back to extraction below
                pass

        # fallback: extract key lines
        return self._extract_key_info(messages)

    @staticmethod
    def _flatten(messages: list[dict]) -> str:
        parts = []
        for m in messages:
            role = m.get("role", "?")
            if isinstance(text := m.get("content"), str) and text:
                parts.append(f"[{role}] {text[:400]}")
        return "\n".join(parts)

    @staticmethod
    def _extract_key_info(messages: list[dict]) -> str:
        """Fallback: extract file paths, errors, and decisions without LLM."""
        files_seen = set()
        errors = []

        for m in messages:
            if not isinstance(text := m.get("content"), str) or not text:
                continue
            # extract file paths
            for match in re.finditer(r'[\w./\-]+\.\w{1,5}', text):
                files_seen.add(match.group())
            # extract error lines
            for line in text.splitlines():
                if "error" in line.lower():
                    errors.append(line.strip()[:150])

        parts = []
        if files_seen:
            parts.append(f"Files touched: {', '.join(sorted(files_seen)[:20])}")
        if errors:
            parts.append(f"Errors seen: {'; '.join(errors[:5])}")
        return "\n".join(parts) or "(no extractable context)"
