"""Interactive REPL - the user-facing terminal interface."""

import argparse
import json
import os
import stat
import sys
from pathlib import Path

from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from . import __version__
from .agent import Agent
from .config import Config, ProviderConfigError, clear_provider_defaults, save_provider_defaults
from .context import ContextManager, context_usage
from .hooks import load_hooks
from .instructions import ProjectInstructionsError, load_project_instructions
from .llm import LLM, LiteLLM, estimate_cost_for_usage
from .mcp import load_mcp_tools
from .permissions import (
    DEFAULT_STORE,
    Permission,
    PermissionStoreError,
    normalize_tool_name,
    permissions_payload,
    revoke_permission,
)
from .pricing import (
    PricingFileError,
    normalize_model,
    parse_rate,
    pricing_payload,
    remove_override,
    set_override,
)
from .repomap import build_repo_map
from .session import (
    SavedSession,
    SessionUsage,
    UsageReport,
    add_session_tag,
    apply_usage,
    backup_all_sessions,
    common_message_prefix,
    delete_session,
    dialogue_markdown,
    export_all_sessions,
    file_activity,
    fork_session,
    latest_session_id,
    list_sessions,
    prune_sessions,
    read_session,
    remove_session_tag,
    reset_usage,
    restore_all_sessions,
    save_session,
    session_usage_report,
    set_session_pinned,
    set_session_title,
    tool_activity,
    tool_failures,
    usage_by_day,
    usage_by_model,
    usage_by_project,
    usage_by_tag,
    usage_snapshot,
    verify_backup,
)
from .skills import SkillError, compose_skill_prompt
from .tools import ALL_TOOLS, load_claude_mem_tools

console = Console()
err_console = Console(stderr=True)
MAX_PROMPT_FILE_BYTES = 1024 * 1024


def _parse_args():
    p = argparse.ArgumentParser(
        prog="corecoder",
        description="Minimal AI coding agent. Works with any OpenAI-compatible LLM.",
    )
    p.add_argument("-m", "--model", help="Model name (default: $CORECODER_MODEL or gpt-5.5)")
    p.add_argument("--base-url", help="API base URL (default: $OPENAI_BASE_URL)")
    p.add_argument("--provider", choices=["openai", "litellm"], help="LLM backend (default: $CORECODER_PROVIDER or openai)")
    p.add_argument("--api-key", help="API key (default: $OPENAI_API_KEY)")
    p.add_argument("-p", "--prompt", help="One-shot prompt (non-interactive mode)")
    p.add_argument("--prompt-file", metavar="PATH", help="Read the one-shot prompt from PATH, or stdin with -")
    p.add_argument("--yes", action="store_true", help="Auto-approve every tool call (for scripts and CI)")
    p.add_argument(
        "--allow-tool",
        action="append",
        default=[],
        metavar="TOOL",
        help="With -p, approve only this tool without prompting; repeat for multiple tools",
    )
    p.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="NAME",
        help="With -p, prepend a named workspace skill to the prompt; repeat for multiple skills",
    )
    p.add_argument("--demo", action="store_true", help="Run the offline scripted demo (no API key needed)")
    p.add_argument("--repo-map", action="store_true", help="Add a bounded repository file and Python symbol map to the system prompt")
    p.add_argument("--max-rounds", type=int, metavar="N", help="Stop a turn after N model/tool rounds (default: $CORECODER_MAX_ROUNDS or 50)")
    p.add_argument("-r", "--resume", metavar="ID", help="Resume a saved session")
    sessions = p.add_mutually_exclusive_group()
    sessions.add_argument(
        "-c", "--continue", dest="continue_session", action="store_true",
        help="Resume the newest saved session; add --here to pick the newest in this directory",
    )
    sessions.add_argument(
        "--list-sessions",
        nargs="?",
        const="",
        metavar="QUERY",
        help="List saved sessions offline, optionally matching ID, model or preview",
    )
    sessions.add_argument("--inspect-session", metavar="ID", help="Check a saved session and show its metadata offline")
    sessions.add_argument("--export-session", metavar="ID", help="Export saved dialogue as Markdown offline")
    sessions.add_argument("--export-all-sessions", metavar="DIR", help="Export all retained dialogues and an index into a new directory")
    sessions.add_argument("--backup-sessions", metavar="DIR", help="Back up every readable session archive raw with an index into a new directory")
    sessions.add_argument("--restore-sessions", metavar="DIR", help="Restore missing session archives from a backup directory without overwriting existing saves")
    sessions.add_argument("--verify-backup", metavar="DIR", help="Verify a raw session backup's archives and checksums without restoring")
    sessions.add_argument("--fork-session", metavar="ID", help="Create a session before a retained turn, offline")
    sessions.add_argument("--compare-sessions", nargs=2, metavar=("LEFT", "RIGHT"), help="Compare two saved histories offline")
    sessions.add_argument("--pin-session", metavar="ID", help="Pin a saved session and keep it ahead of recent sessions")
    sessions.add_argument("--unpin-session", metavar="ID", help="Remove a saved session's pin")
    sessions.add_argument("--rename-session", metavar="ID", help="Set or clear a saved session's searchable title offline")
    sessions.add_argument("--tag-session", nargs=2, metavar=("ID", "TAG"), help="Add a tag to a saved session offline")
    sessions.add_argument("--untag-session", nargs=2, metavar=("ID", "TAG"), help="Remove a tag from a saved session offline")
    sessions.add_argument("--delete-session", metavar="ID", help="Delete a saved session archive offline")
    sessions.add_argument(
        "--prune-sessions", type=int, metavar="KEEP",
        help="Delete the oldest unpinned saved sessions, keeping the newest KEEP matching sessions offline",
    )
    sessions.add_argument("--list-checkpoints", action="store_true", help="List pending undo checkpoints offline")
    sessions.add_argument("--undo-checkpoints", type=int, metavar="N", help="Restore up to N pending undo checkpoints offline")
    sessions.add_argument("--discard-checkpoints", type=int, metavar="N", help="Drop up to N newest pending undo checkpoints without touching files offline")
    sessions.add_argument("--doctor", action="store_true", help="Check local configuration and workspace setup offline")
    sessions.add_argument("--usage-report", action="store_true", help="Summarize recorded token usage and estimated cost across saved sessions offline")
    sessions.add_argument("--pricing", action="store_true", help="List effective per-model prices in USD per million tokens offline")
    sessions.add_argument("--set-price", nargs=3, metavar=("MODEL", "INPUT", "OUTPUT"), help="Store a per-model price override in pricing.json offline")
    sessions.add_argument("--remove-price", metavar="MODEL", help="Remove a stored per-model price override offline")
    sessions.add_argument("--save-provider", action="store_true", help="Save non-secret model, base URL and provider defaults offline")
    sessions.add_argument("--clear-provider", action="store_true", help="Remove saved provider defaults offline")
    sessions.add_argument("--permissions", action="store_true", help="List tools saved with always-allow consent offline")
    sessions.add_argument("--revoke-tool", metavar="TOOL", help="Remove a tool from the saved always-allow list offline")
    p.add_argument("--title", help="Title for --rename-session; an empty value clears it")
    p.add_argument("--since", metavar="DATE", help=(
        "With --usage-report, --list-sessions, --prune-sessions, --export-all-sessions "
        "or --backup-sessions, include sessions saved on or after this YYYY-MM-DD date"
    ))
    p.add_argument("--until", metavar="DATE", help=(
        "With --usage-report, --list-sessions, --prune-sessions, --export-all-sessions "
        "or --backup-sessions, include sessions saved on or before this YYYY-MM-DD date"
    ))
    p.add_argument("--daily", action="store_true", help="With --usage-report, also group recorded usage by saved date")
    p.add_argument("--by-project", action="store_true", help="With --usage-report, also group recorded usage by session working directory")
    p.add_argument("--by-model", action="store_true", help="With --usage-report, also group recorded usage by model")
    p.add_argument("--by-tag", action="store_true", help="With --usage-report, also group recorded usage by session tag")
    p.add_argument("--format", choices=["markdown", "json"], default="markdown", help="Output format for --export-session (default: markdown)")
    p.add_argument("--before-turn", type=int, metavar="N", help="Retained user turn to leave out (1-based, for --fork-session)")
    p.add_argument("--json", action="store_true", help="Print JSON with --list-sessions, --inspect-session, --usage-report, --list-checkpoints, --doctor, --pricing, --permissions, --prune-sessions or --prompt")
    p.add_argument("--here", action="store_true", help="Limit --list-sessions, --prune-sessions, --export-all-sessions, --backup-sessions, --usage-report or --continue to this directory")
    p.add_argument("--dry-run", action="store_true", help="With --prune-sessions, show what would be deleted without deleting")
    p.add_argument("--search-content", action="store_true", help="With --list-sessions QUERY, search retained dialogue")
    p.add_argument("--pinned", action="store_true", help="With --list-sessions, show only pinned sessions")
    p.add_argument("--tag", metavar="TAG", help="With --list-sessions, --prune-sessions or --usage-report, select sessions with TAG")
    p.add_argument("--file", metavar="PATH", help="With --list-sessions, show only sessions that requested PATH with read_file, write_file or edit_file")
    p.add_argument("--tool", metavar="NAME", help="With --list-sessions, show only sessions that requested TOOL")
    p.add_argument("--sort", choices=["id", "saved", "oldest"], help="With --list-sessions, order by session id (default), newest saved time, or oldest saved time")
    p.add_argument("--limit", type=int, metavar="N", help="With --list-sessions, show at most N matches; 0 shows all (default 20)")
    p.add_argument("--context", action="store_true", help="With --inspect-session, estimate the saved context by component")
    p.add_argument("--file-activity", action="store_true", help="With --inspect-session, summarize saved file requests offline")
    p.add_argument("--tool-activity", action="store_true", help="With --inspect-session, summarize saved tool requests offline")
    p.add_argument("--tool-failures", action="store_true", help="With --inspect-session, summarize saved failed tool replies offline")
    p.add_argument("--usage", action="store_true", help="With --inspect-session, show recorded token usage and estimated cost offline")
    p.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args()
    if args.max_rounds is not None and args.max_rounds < 1:
        p.error("--max-rounds must be a positive integer")
    if args.prompt_file is not None and args.prompt is not None:
        p.error("--prompt-file cannot be combined with --prompt")
    has_prompt = args.prompt is not None or args.prompt_file is not None
    if args.allow_tool and not has_prompt:
        p.error("--allow-tool requires --prompt or --prompt-file")
    if args.allow_tool and args.yes:
        p.error("--allow-tool cannot be combined with --yes")
    if args.skill and not has_prompt:
        p.error("--skill requires --prompt or --prompt-file")
    if (args.rename_session is None) != (args.title is None):
        p.error("--rename-session and --title must be used together")
    if args.context and args.inspect_session is None:
        p.error("--context requires --inspect-session")
    if args.file_activity and args.inspect_session is None:
        p.error("--file-activity requires --inspect-session")
    if args.tool_activity and args.inspect_session is None:
        p.error("--tool-activity requires --inspect-session")
    if args.tool_failures and args.inspect_session is None:
        p.error("--tool-failures requires --inspect-session")
    if args.usage and args.inspect_session is None:
        p.error("--usage requires --inspect-session")
    if args.search_content and not (args.list_sessions or "").strip():
        p.error("--search-content requires --list-sessions QUERY")
    if args.pinned and args.list_sessions is None:
        p.error("--pinned requires --list-sessions")
    if args.tag is not None and (
        args.list_sessions is None
        and args.prune_sessions is None
        and not args.usage_report
        and args.export_all_sessions is None
        and args.backup_sessions is None
    ):
        p.error(
            "--tag requires --list-sessions, --prune-sessions, --usage-report, "
            "--export-all-sessions or --backup-sessions"
        )
    if args.tag is not None:
        args.tag = args.tag.strip()
        if not args.tag or not args.tag.isprintable() or len(args.tag) > 32 or "," in args.tag:
            p.error("--tag must be a printable tag of at most 32 characters with no commas")
    if args.file is not None:
        if args.list_sessions is None:
            p.error("--file requires --list-sessions")
        args.file = args.file.strip()
        if not args.file:
            p.error("--file must not be empty")
    if args.tool is not None:
        if args.list_sessions is None:
            p.error("--tool requires --list-sessions")
        args.tool = args.tool.strip()
        if not args.tool:
            p.error("--tool must not be empty")
    if args.sort is not None and args.list_sessions is None:
        p.error("--sort requires --list-sessions")
    if args.limit is not None:
        if args.list_sessions is None:
            p.error("--limit requires --list-sessions")
        if args.limit < 0:
            p.error("--limit must be zero or positive")
    if args.json and args.undo_checkpoints is not None:
        p.error("--json cannot be combined with --undo-checkpoints")
    if args.json and args.discard_checkpoints is not None:
        p.error("--json cannot be combined with --discard-checkpoints")
    if args.json and args.list_sessions is None and args.inspect_session is None and not has_prompt and not args.usage_report and not args.list_checkpoints and not args.doctor and not args.pricing and not args.permissions and args.prune_sessions is None and args.verify_backup is None:
        p.error("--json requires --list-sessions, --inspect-session, --usage-report, --list-checkpoints, --doctor, --pricing, --permissions, --prune-sessions, --verify-backup or --prompt/--prompt-file")
    if args.save_provider and args.api_key:
        p.error("--api-key cannot be combined with --save-provider; keys stay in the environment")
    if args.clear_provider and (args.model or args.base_url or args.provider):
        p.error("--clear-provider cannot be combined with --model, --base-url or --provider")
    if args.set_price is not None:
        model, input_text, output_text = args.set_price
        try:
            args.set_price = (
                normalize_model(model),
                parse_rate(input_text, label="INPUT"),
                parse_rate(output_text, label="OUTPUT"),
            )
        except ValueError as exc:
            p.error(f"--set-price: {exc}")
    if args.remove_price is not None:
        try:
            args.remove_price = normalize_model(args.remove_price)
        except ValueError as exc:
            p.error(f"--remove-price: {exc}")
    if args.revoke_tool is not None:
        try:
            args.revoke_tool = normalize_tool_name(args.revoke_tool)
        except ValueError as exc:
            p.error(f"--revoke-tool: {exc}")
    if args.undo_checkpoints is not None and not 1 <= args.undo_checkpoints <= 100:
        p.error("--undo-checkpoints must be between 1 and 100")
    if args.discard_checkpoints is not None and not 1 <= args.discard_checkpoints <= 100:
        p.error("--discard-checkpoints must be between 1 and 100")
    if args.prune_sessions is not None and args.prune_sessions < 0:
        p.error("--prune-sessions must be zero or positive")
    if args.dry_run and args.prune_sessions is None:
        p.error("--dry-run requires --prune-sessions")
    if (
        args.here and args.list_sessions is None and args.prune_sessions is None
        and args.export_all_sessions is None and args.backup_sessions is None
        and not args.usage_report and not args.continue_session
    ):
        p.error("--here requires --list-sessions, --prune-sessions, --export-all-sessions, --backup-sessions, --usage-report or --continue")
    if args.continue_session and args.resume is not None:
        p.error("--continue cannot be combined with --resume")
    if args.continue_session and args.demo:
        p.error("--continue cannot be combined with --demo")
    if args.since is not None and not (
        args.usage_report or args.list_sessions is not None or args.prune_sessions is not None
        or args.export_all_sessions is not None or args.backup_sessions is not None
    ):
        p.error("--since requires --usage-report, --list-sessions, --prune-sessions, --export-all-sessions or --backup-sessions")
    if args.until is not None and not (
        args.usage_report or args.list_sessions is not None or args.prune_sessions is not None
        or args.export_all_sessions is not None or args.backup_sessions is not None
    ):
        p.error("--until requires --usage-report, --list-sessions, --prune-sessions, --export-all-sessions or --backup-sessions")
    if args.daily and not args.usage_report:
        p.error("--daily requires --usage-report")
    if args.by_project and not args.usage_report:
        p.error("--by-project requires --usage-report")
    if args.by_model and not args.usage_report:
        p.error("--by-model requires --usage-report")
    if args.by_tag and not args.usage_report:
        p.error("--by-tag requires --usage-report")
    if args.format != "markdown" and args.export_session is None:
        p.error("--format requires --export-session")
    if (args.fork_session is None) != (args.before_turn is None):
        p.error("--fork-session and --before-turn must be used together")
    if args.before_turn is not None and args.before_turn < 1:
        p.error("--before-turn must be positive")
    if args.demo or args.prompt is not None or args.prompt_file is not None or args.resume is not None:
        for option, active in (
            ("--list-sessions", args.list_sessions is not None),
            ("--inspect-session", args.inspect_session is not None),
            ("--export-session", args.export_session is not None),
            ("--export-all-sessions", args.export_all_sessions is not None),
            ("--backup-sessions", args.backup_sessions is not None),
            ("--restore-sessions", args.restore_sessions is not None),
            ("--verify-backup", args.verify_backup is not None),
            ("--fork-session", args.fork_session is not None),
            ("--compare-sessions", args.compare_sessions is not None),
            ("--pin-session", args.pin_session is not None),
            ("--unpin-session", args.unpin_session is not None),
            ("--rename-session", args.rename_session is not None),
            ("--tag-session", args.tag_session is not None),
            ("--untag-session", args.untag_session is not None),
            ("--delete-session", args.delete_session is not None),
            ("--prune-sessions", args.prune_sessions is not None),
            ("--list-checkpoints", args.list_checkpoints),
            ("--undo-checkpoints", args.undo_checkpoints is not None),
            ("--discard-checkpoints", args.discard_checkpoints is not None),
            ("--doctor", args.doctor),
            ("--usage-report", args.usage_report),
            ("--pricing", args.pricing),
            ("--set-price", args.set_price is not None),
            ("--remove-price", args.remove_price is not None),
            ("--save-provider", args.save_provider),
            ("--clear-provider", args.clear_provider),
            ("--permissions", args.permissions),
            ("--revoke-tool", args.revoke_tool is not None),
        ):
            if active:
                if args.prompt_file is not None:
                    p.error(f"{option} cannot be combined with --demo, --prompt, --prompt-file or --resume")
                p.error(f"{option} cannot be combined with --demo, --prompt or --resume")
    return args


def _load_prompt_file(path: str) -> str:
    if path == "-":
        if sys.stdin.isatty():
            raise ValueError("--prompt-file - expects prompt text on stdin")
        data = sys.stdin.buffer.read(MAX_PROMPT_FILE_BYTES + 1)
    else:
        file_path = Path(path)
        try:
            info = file_path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"Prompt file is not a regular file: {path}")
            if info.st_size > MAX_PROMPT_FILE_BYTES:
                raise ValueError(
                    f"Prompt file is {info.st_size:,} bytes; the limit is {MAX_PROMPT_FILE_BYTES:,}"
                )
            data = file_path.read_bytes()
        except OSError as exc:
            raise ValueError(f"Could not read prompt file {path}: {exc}") from exc
    if len(data) > MAX_PROMPT_FILE_BYTES:
        raise ValueError(
            f"Prompt input is {len(data):,} bytes; the limit is {MAX_PROMPT_FILE_BYTES:,}"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Prompt input is not UTF-8 text") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("Prompt input is empty")
    return text


def _show_sessions(
    query: str = "", *, cwd: Path | None = None, search_content: bool = False,
    pinned: bool = False, tag: str | None = None, file_path: str | None = None,
    tool: str | None = None, since: str | None = None, until: str | None = None,
    sort: str = "id", limit: int | None = 20,
):
    sessions = list_sessions(
        query, cwd=cwd, search_content=search_content, pinned=pinned, tag=tag, file_path=file_path,
        tool=tool, since=since, until=until, sort=sort, limit=limit,
    )
    if not sessions:
        if pinned or tag is not None or file_path is not None or tool is not None or since is not None or until is not None:
            message = "No saved sessions match."
        elif cwd is not None:
            message = "No saved sessions match in this directory."
        else:
            message = "No saved sessions match." if query.strip() else "No saved sessions."
        console.print(message, style="dim")
    for s in sessions:
        title = f"{s['title']} | " if s.get("title") else ""
        tags = f"[{', '.join(s['tags'])}] " if s.get("tags") else ""
        console.print(f"  {s['id']} ({s['model']}, {s['saved_at']}) {title}{tags}{s['preview']}", markup=False)


def _show_pricing(rows: list[dict]) -> None:
    for row in rows:
        suffix = " (override)" if row["source"] == "override" else ""
        console.print(
            f"  {row['model']}: input ${row['input']:g} output ${row['output']:g}{suffix}",
            markup=False,
        )


def _show_permissions(always: list[str]) -> None:
    if not always:
        console.print("No tools are always allowed.", style="dim")
        return
    for tool in always:
        console.print(f"  {tool}", markup=False)


def _usage_payload(usage: SessionUsage | None) -> dict | None:
    if usage is None:
        return None
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
        "estimated_cost_usd": estimate_cost_for_usage(usage.models),
        "models": {
            model: {"prompt_tokens": prompt, "completion_tokens": completion}
            for model, (prompt, completion) in sorted(usage.models.items())
        },
    }


def _show_usage(usage: SessionUsage | None) -> None:
    if usage is None:
        console.print("Usage: not recorded", markup=False)
        return
    console.print(
        f"Usage: {usage.prompt_tokens} prompt + {usage.completion_tokens} completion = {usage.total_tokens} total",
        markup=False,
    )
    cost = estimate_cost_for_usage(usage.models)
    if cost is not None:
        console.print(f"Estimated cost: ~${cost:.4f}", markup=False)
    elif usage.total_tokens:
        console.print("Estimated cost: unavailable (missing pricing for one or more models)", markup=False)
    for model, (prompt, completion) in sorted(usage.models.items()):
        console.print(f"  {model}: {prompt} prompt + {completion} completion", markup=False)


def _usage_report_payload(report: UsageReport, *, daily: bool = False, by_project: bool = False, by_model: bool = False, by_tag: bool = False) -> dict:
    rows = []
    for saved in report.sessions:
        usage = saved.usage
        row = {"id": saved.session_id}
        if saved.title is not None:
            row["title"] = saved.title
        row.update({
            "model": saved.model,
            "saved_at": saved.saved_at,
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
            "estimated_cost_usd": estimate_cost_for_usage(usage.models),
        })
        rows.append(row)
    payload = {
        "sessions": rows,
        "sessions_without_usage": report.sessions_without_usage,
        "totals": {
            "sessions": len(report.sessions),
            "prompt_tokens": report.prompt_tokens,
            "completion_tokens": report.completion_tokens,
            "total_tokens": report.total_tokens,
            "estimated_cost_usd": estimate_cost_for_usage(report.models),
            "models": {
                model: {"prompt_tokens": prompt, "completion_tokens": completion}
                for model, (prompt, completion) in report.models.items()
            },
        },
    }
    if report.since is not None:
        payload["since"] = report.since
    if report.until is not None:
        payload["until"] = report.until
    if daily:
        payload["days"] = [
            {
                "date": day.date,
                "sessions": day.sessions,
                "prompt_tokens": day.prompt_tokens,
                "completion_tokens": day.completion_tokens,
                "total_tokens": day.total_tokens,
                "estimated_cost_usd": estimate_cost_for_usage(day.models),
                "models": {
                    model: {"prompt_tokens": prompt, "completion_tokens": completion}
                    for model, (prompt, completion) in day.models.items()
                },
            }
            for day in usage_by_day(report.sessions)
        ]
    if by_project:
        payload["projects"] = [
            {
                "path": project.path,
                "sessions": project.sessions,
                "prompt_tokens": project.prompt_tokens,
                "completion_tokens": project.completion_tokens,
                "total_tokens": project.total_tokens,
                "estimated_cost_usd": estimate_cost_for_usage(project.models),
                "models": {
                    model: {"prompt_tokens": prompt, "completion_tokens": completion}
                    for model, (prompt, completion) in project.models.items()
                },
            }
            for project in usage_by_project(report.sessions)
        ]
    if by_model:
        payload["models"] = [
            {
                "model": model.model,
                "sessions": model.sessions,
                "prompt_tokens": model.prompt_tokens,
                "completion_tokens": model.completion_tokens,
                "total_tokens": model.total_tokens,
                "estimated_cost_usd": estimate_cost_for_usage(
                    {model.model: (model.prompt_tokens, model.completion_tokens)}
                ),
            }
            for model in usage_by_model(report.sessions)
        ]
    if by_tag:
        payload["tags"] = [
            {
                "tag": tag.tag,
                "sessions": tag.sessions,
                "prompt_tokens": tag.prompt_tokens,
                "completion_tokens": tag.completion_tokens,
                "total_tokens": tag.total_tokens,
                "estimated_cost_usd": estimate_cost_for_usage(tag.models),
                "models": {
                    model: {"prompt_tokens": prompt, "completion_tokens": completion}
                    for model, (prompt, completion) in tag.models.items()
                },
            }
            for tag in usage_by_tag(report.sessions)
        ]
    return payload


def _show_usage_report(report: UsageReport, *, daily: bool = False, by_project: bool = False, by_model: bool = False, by_tag: bool = False) -> None:
    if not report.sessions:
        console.print("No saved sessions have recorded usage.", markup=False)
        if report.sessions_without_usage:
            console.print(f"Sessions without recorded usage: {report.sessions_without_usage}", markup=False)
        return
    count = len(report.sessions)
    suffix = f" ({report.sessions_without_usage} without recorded usage)" if report.sessions_without_usage else ""
    window = ""
    if report.since is not None or report.until is not None:
        window = f" [{report.since or '...'} to {report.until or '...'}]"
    console.print(f"Usage report{window}: {count} session{'s' if count != 1 else ''} with recorded usage{suffix}", markup=False)
    for saved in report.sessions:
        usage = saved.usage
        cost = estimate_cost_for_usage(usage.models)
        cost_text = f"~${cost:.4f}" if cost is not None else "cost unavailable"
        title = f" {saved.title} |" if saved.title is not None else ""
        console.print(
            f"  {saved.session_id}{title} ({saved.model}, {saved.saved_at}): "
            f"{usage.prompt_tokens} prompt + {usage.completion_tokens} completion = "
            f"{usage.total_tokens} total, {cost_text}",
            markup=False,
            soft_wrap=True,
        )
    console.print(
        f"Total: {report.prompt_tokens} prompt + {report.completion_tokens} completion = {report.total_tokens} total",
        markup=False,
        soft_wrap=True,
    )
    total_cost = estimate_cost_for_usage(report.models)
    if total_cost is not None:
        console.print(f"Estimated cost: ~${total_cost:.4f}", markup=False)
    elif report.total_tokens:
        console.print("Estimated cost: unavailable (missing pricing for one or more models)", markup=False)
    for model, (prompt, completion) in report.models.items():
        console.print(f"  {model}: {prompt} prompt + {completion} completion", markup=False)
    if daily:
        console.print("Daily usage (unknown saved dates omitted):", markup=False)
        for day in usage_by_day(report.sessions):
            cost = estimate_cost_for_usage(day.models)
            cost_text = f"~${cost:.4f}" if cost is not None else "cost unavailable"
            console.print(
                f"  {day.date}: {day.sessions} session{'s' if day.sessions != 1 else ''}, "
                f"{day.prompt_tokens} prompt + {day.completion_tokens} completion = "
                f"{day.total_tokens} total, {cost_text}",
                markup=False,
                soft_wrap=True,
            )
    if by_project:
        console.print("Project usage (unknown working directories omitted):", markup=False)
        for project in usage_by_project(report.sessions):
            cost = estimate_cost_for_usage(project.models)
            cost_text = f"~${cost:.4f}" if cost is not None else "cost unavailable"
            console.print(
                f"  {project.path}: {project.sessions} session{'s' if project.sessions != 1 else ''}, "
                f"{project.prompt_tokens} prompt + {project.completion_tokens} completion = "
                f"{project.total_tokens} total, {cost_text}",
                markup=False,
                soft_wrap=True,
            )
    if by_model:
        console.print("Model usage:", markup=False)
        for model in usage_by_model(report.sessions):
            cost = estimate_cost_for_usage(
                {model.model: (model.prompt_tokens, model.completion_tokens)}
            )
            cost_text = f"~${cost:.4f}" if cost is not None else "cost unavailable"
            console.print(
                f"  {model.model}: {model.sessions} session{'s' if model.sessions != 1 else ''}, "
                f"{model.prompt_tokens} prompt + {model.completion_tokens} completion = "
                f"{model.total_tokens} total, {cost_text}",
                markup=False,
                soft_wrap=True,
            )
    if by_tag:
        console.print(
            "Tag usage (untagged sessions last; a session with multiple tags counts once per tag):",
            markup=False,
            soft_wrap=True,
        )
        for tag in usage_by_tag(report.sessions):
            cost = estimate_cost_for_usage(tag.models)
            cost_text = f"~${cost:.4f}" if cost is not None else "cost unavailable"
            label = tag.tag if tag.tag is not None else "(untagged)"
            console.print(
                f"  {label}: {tag.sessions} session{'s' if tag.sessions != 1 else ''}, "
                f"{tag.prompt_tokens} prompt + {tag.completion_tokens} completion = "
                f"{tag.total_tokens} total, {cost_text}",
                markup=False,
                soft_wrap=True,
            )


def _show_file_activity(activity: list):
    if not activity:
        console.print("File activity: no saved file-tool requests.", markup=False)
        return
    console.print("File activity (saved requests; replies do not prove a file changed):", markup=False)
    for item in activity:
        requests = f"{item.requests:,} request" + ("s" if item.requests != 1 else "")
        replies = f"{item.recorded_replies:,} recorded " + ("replies" if item.recorded_replies != 1 else "reply")
        console.print(f"  {item.tool} {json.dumps(item.file_path, ensure_ascii=False)}: {requests}, {replies}", markup=False)


def _show_tool_activity(activity: list):
    if not activity:
        console.print("Tool activity: no saved tool requests.", markup=False)
        return
    console.print("Tool activity (saved requests; replies do not prove a tool succeeded):", markup=False)
    for item in activity:
        requests = f"{item.requests:,} request" + ("s" if item.requests != 1 else "")
        replies = f"{item.recorded_replies:,} recorded " + ("replies" if item.recorded_replies != 1 else "reply")
        console.print(f"  {item.tool}: {requests}, {replies}", markup=False)


def _show_tool_failures(failures: list):
    if not failures:
        console.print("Tool failures: no failed tool replies.", markup=False)
        return
    console.print("Tool failures (saved replies only; no tool output is shown):", markup=False)
    for item in failures:
        codes = f" (exit codes: {', '.join(str(code) for code in item.exit_codes)})" if item.exit_codes else ""
        console.print(f"  {item.tool}: {item.failed_replies} failed replies{codes}", markup=False)


def _show_context(usage: dict, context: ContextManager | None = None):
    budget = f" / {context.max_tokens:,}" if context is not None else ""
    console.print(f"Estimated context: {usage['estimated_tokens']:,}{budget} tokens")
    for name, tokens in usage["by_component"].items():
        label = name.replace("_", " ").capitalize()
        console.print(f"  {label}: {tokens:,}")
    if usage["unestimated_content_messages"]:
        console.print(f"Structured message bodies not estimated: {usage['unestimated_content_messages']}")
    if context is not None:
        trim_at, summarize_at, collapse_at = context.compaction_thresholds
        console.print("Compaction thresholds:")
        console.print(f"  Tool trim > {trim_at:,}\n  Summary > {summarize_at:,}\n  Hard collapse > {collapse_at:,}")
    console.print("Message buffer estimate, not provider usage.", style="dim")


def _require_saved_session(session_id: str) -> SavedSession:
    try:
        return read_session(session_id)
    except FileNotFoundError:
        reason = "not found"
    except OSError:
        reason = "could not read the session file"
    except ValueError:
        reason = "invalid session file"
    err_console.print(f"Session '{session_id}': {reason}.", style="red", markup=False)
    raise SystemExit(1)


def _project_instructions_or_exit() -> str:
    try:
        return load_project_instructions() or ""
    except ProjectInstructionsError as exc:
        err_console.print(f"Project instructions error: {exc}", style="red", markup=False)
        raise SystemExit(1) from None


def _show_checkpoints(*, hint: str = "/undo or /undo N") -> None:
    from .checkpoints import pending_entries

    entries = pending_entries()
    if not entries:
        console.print("[dim]No pending checkpoints.[/dim]")
        return
    console.print(f"[bold]Pending checkpoints ({len(entries)}, newest first):[/bold]")
    for entry in entries:
        action = "remove created file" if entry["action"] == "remove" else "restore previous contents"
        note = ""
        if entry["state"] == "modified":
            note = " [yellow]modified since the edit; undo will skip it[/yellow]"
        elif entry["state"] == "missing":
            note = " [yellow]file missing[/yellow]"
        elif entry["state"] == "unreadable":
            note = " [yellow]cannot read current file[/yellow]"
        console.print(f"  {entry['index']}. [cyan]{entry['path']}[/cyan] ({action}){note}")
    console.print(f"[dim]Use {hint} to revert the most recent checkpoint(s).[/dim]")
    console.print("[dim]Use /checkpoints discard N or corecoder --discard-checkpoints N to drop entries without touching files.[/dim]")


def _discard_pending_checkpoints(steps: int) -> int:
    from .checkpoints import discard, pending

    removed = discard(steps)
    left = pending()
    if not removed:
        console.print("Nothing to discard.")
    else:
        noun = "checkpoint" if removed == 1 else "checkpoints"
        console.print(
            f"Discarded {removed} {noun}; {left} pending. No files were changed.",
            markup=False,
        )
    return removed


def _undo_pending_checkpoints(steps: int) -> bool:
    from .checkpoints import pending, undo

    stopped = False
    for _ in range(steps):
        before = pending()
        if not before:
            console.print("Nothing to undo.")
            break
        message = undo()
        console.print(message)
        if pending() == before:
            stopped = True
            break
    left = pending()
    if left:
        console.print(f"[dim]{left} more checkpoint(s) on the stack.[/dim]")
    return stopped


def main():
    args = _parse_args()
    if args.prompt_file is not None:
        try:
            args.prompt = _load_prompt_file(args.prompt_file)
        except ValueError as exc:
            if args.json:
                print(json.dumps(_one_shot_error_payload("", str(exc)), ensure_ascii=False))
            else:
                err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
    json_output = bool(args.json and args.prompt is not None)

    if args.save_provider:
        try:
            config = Config.from_env()
            save_provider_defaults(
                model=args.model or config.model,
                base_url=args.base_url if args.base_url is not None else config.base_url,
                provider=args.provider or config.provider,
            )
        except (OSError, ValueError) as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        console.print("Saved provider defaults; API keys were not written.", markup=False)
        return

    if args.clear_provider:
        try:
            clear_provider_defaults()
        except KeyError:
            err_console.print("No saved provider defaults.", style="red", markup=False)
            raise SystemExit(1) from None
        except (OSError, ValueError) as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        console.print("Removed saved provider defaults.", markup=False)
        return

    if args.permissions:
        try:
            payload = permissions_payload(DEFAULT_STORE)
        except PermissionStoreError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        if args.json:
            print(json.dumps(payload))
        else:
            _show_permissions(payload["always"])
        return

    if args.revoke_tool is not None:
        try:
            revoke_permission(args.revoke_tool, DEFAULT_STORE)
        except PermissionStoreError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except KeyError:
            err_console.print(f"No saved permission for {args.revoke_tool}.", style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the permissions file.", style="red")
            raise SystemExit(1) from None
        console.print(f"Revoked saved permission for {args.revoke_tool}", markup=False)
        return

    if args.pricing:
        try:
            payload = pricing_payload()
        except PricingFileError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        if args.json:
            print(json.dumps(payload))
        else:
            _show_pricing(payload["models"])
        return

    if args.set_price is not None:
        model, input_rate, output_rate = args.set_price
        try:
            set_override(model, input_rate, output_rate)
        except PricingFileError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the pricing file.", style="red")
            raise SystemExit(1) from None
        console.print(
            f"Saved pricing override for {model}: input ${input_rate:g}, output ${output_rate:g}",
            markup=False,
        )
        return

    if args.remove_price is not None:
        try:
            remove_override(args.remove_price)
        except PricingFileError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except KeyError:
            err_console.print(f"No pricing override is stored for {args.remove_price}.", style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the pricing file.", style="red")
            raise SystemExit(1) from None
        console.print(f"Removed pricing override for {args.remove_price}", markup=False)
        return

    if args.doctor:
        from .doctor import build_report, render_report

        report = build_report()
        if args.json:
            print(json.dumps(report))
        else:
            console.print(render_report(report), markup=False, soft_wrap=True)
        if not report["ok"]:
            raise SystemExit(1)
        return

    if args.list_checkpoints:
        if args.json:
            from .checkpoints import pending_entries
            print(json.dumps(pending_entries()))
        else:
            _show_checkpoints(hint="corecoder --undo-checkpoints N")
        return

    if args.discard_checkpoints is not None:
        _discard_pending_checkpoints(args.discard_checkpoints)
        return

    if args.undo_checkpoints is not None:
        if _undo_pending_checkpoints(args.undo_checkpoints):
            raise SystemExit(1)
        return

    if args.rename_session is not None:
        saved = _require_saved_session(args.rename_session)
        try:
            saved = set_session_title(saved.session_id, args.title)
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the session title.", style="red")
            raise SystemExit(1) from None
        if saved.title is None:
            console.print(f"Removed session title: {saved.session_id}", markup=False)
        else:
            console.print(f"Renamed session: {saved.session_id}\nTitle: {saved.title}", markup=False)
        return

    if args.tag_session is not None or args.untag_session is not None:
        session_id, tag = args.tag_session if args.tag_session is not None else args.untag_session
        saved = _require_saved_session(session_id)
        try:
            if args.tag_session is not None:
                saved = add_session_tag(saved.session_id, tag)
            else:
                saved = remove_session_tag(saved.session_id, tag)
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the session tags.", style="red")
            raise SystemExit(1) from None
        verb = "Tagged" if args.tag_session is not None else "Untagged"
        console.print(
            f"{verb} session: {saved.session_id}\nTags: {', '.join(saved.tags) or '(none)'}",
            markup=False,
        )
        return

    if args.pin_session is not None or args.unpin_session is not None:
        session_id = args.pin_session if args.pin_session is not None else args.unpin_session
        saved = _require_saved_session(session_id)
        try:
            set_session_pinned(saved.session_id, args.pin_session is not None)
        except OSError:
            err_console.print("Could not update the session pin.", style="red")
            raise SystemExit(1) from None
        console.print(f"{'Pinned' if args.pin_session is not None else 'Unpinned'} session: {saved.session_id}", markup=False)
        return

    if args.delete_session is not None:
        saved = _require_saved_session(args.delete_session)
        try:
            delete_session(saved)
        except OSError:
            err_console.print("Could not delete the session file.", style="red")
            raise SystemExit(1) from None
        console.print(f"Deleted session: {saved.session_id}", markup=False)
        return

    if args.prune_sessions is not None:
        try:
            report = prune_sessions(
                args.prune_sessions,
                cwd=Path.cwd() if args.here else None,
                tag=args.tag,
                since=args.since,
                until=args.until,
                dry_run=args.dry_run,
            )
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        if args.json:
            print(json.dumps(report.to_payload()))
        else:
            removals = report.would_remove if report.dry_run else report.removed
            if not removals:
                verb = "would be pruned" if report.dry_run else "pruned"
                console.print(f"No saved sessions {verb}.", style="dim")
            else:
                label = "Would delete" if report.dry_run else "Deleted"
                console.print(
                    f"{label} {len(removals)} saved session(s), keeping newest {report.keep} unpinned "
                    f"and {report.pinned} pinned:",
                    markup=False,
                )
                for session_id in removals:
                    console.print(f"  {session_id}", markup=False)
            if report.skipped:
                console.print(f"Skipped {report.skipped} unreadable session file(s).", style="dim")
        if report.failed:
            err_console.print(
                f"Could not delete {len(report.failed)} session file(s): {', '.join(report.failed)}",
                style="red",
                markup=False,
            )
            raise SystemExit(1)
        return

    if args.list_sessions is not None:
        cwd = Path.cwd() if args.here else None
        sort = args.sort or "id"
        limit = 20 if args.limit is None else args.limit
        try:
            if args.json:
                print(json.dumps(list_sessions(
                    args.list_sessions, cwd=cwd, search_content=args.search_content,
                    pinned=args.pinned, tag=args.tag, file_path=args.file, tool=args.tool,
                    since=args.since, until=args.until, sort=sort, limit=limit,
                )))
            else:
                _show_sessions(
                    args.list_sessions, cwd=cwd, search_content=args.search_content,
                    pinned=args.pinned, tag=args.tag, file_path=args.file, tool=args.tool,
                    since=args.since, until=args.until, sort=sort, limit=limit,
                )
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(2) from None
        return

    if args.usage_report:
        try:
            report = session_usage_report(
                cwd=Path.cwd() if args.here else None, since=args.since, until=args.until, tag=args.tag,
            )
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(2) from None
        if args.json:
            print(json.dumps(_usage_report_payload(report, daily=args.daily, by_project=args.by_project, by_model=args.by_model, by_tag=args.by_tag)))
        else:
            _show_usage_report(report, daily=args.daily, by_project=args.by_project, by_model=args.by_model, by_tag=args.by_tag)
        return

    if args.inspect_session is not None:
        saved = _require_saved_session(args.inspect_session)
        turns = len(saved.retained_turn_starts())
        usage = context_usage(saved.messages) if args.context else None
        activity = file_activity(saved.messages) if args.file_activity else None
        tools = tool_activity(saved.messages) if args.tool_activity else None
        failures = tool_failures(saved.messages) if args.tool_failures else None
        if args.json:
            payload = {"id": saved.session_id}
            if saved.title is not None:
                payload["title"] = saved.title
            if saved.tags:
                payload["tags"] = list(saved.tags)
            payload.update({
                "model": saved.model, "saved_at": saved.saved_at,
                "stored_messages": len(saved.messages), "retained_turns": turns,
            })
            if usage is not None:
                payload["context"] = usage
            if activity is not None:
                payload["file_activity"] = [
                    {
                        "file_path": item.file_path, "tool": item.tool,
                        "requests": item.requests, "recorded_replies": item.recorded_replies,
                    }
                    for item in activity
                ]
            if tools is not None:
                payload["tool_activity"] = [
                    {
                        "tool": item.tool, "requests": item.requests,
                        "recorded_replies": item.recorded_replies,
                    }
                    for item in tools
                ]
            if failures is not None:
                payload["tool_failures"] = [
                    {
                        "tool": item.tool, "failed_replies": item.failed_replies,
                        "exit_codes": list(item.exit_codes),
                    }
                    for item in failures
                ]
            if args.usage:
                payload["usage"] = _usage_payload(saved.usage)
            print(json.dumps(payload))
        else:
            title = f"\nTitle: {saved.title}" if saved.title is not None else ""
            tags = f"\nTags: {', '.join(saved.tags)}" if saved.tags else ""
            console.print(
                f"Session: {saved.session_id}{title}{tags}\nModel: {saved.model}\nSaved: {saved.saved_at}\n"
                f"Messages: {len(saved.messages)}\nRetained turns: {turns}",
                markup=False,
            )
            if usage is not None:
                _show_context(usage)
            if activity is not None:
                _show_file_activity(activity)
            if tools is not None:
                _show_tool_activity(tools)
            if failures is not None:
                _show_tool_failures(failures)
            if args.usage:
                _show_usage(saved.usage)
        return

    if args.export_all_sessions is not None:
        destination = Path(args.export_all_sessions)
        try:
            records = export_all_sessions(
                destination, cwd=Path.cwd() if args.here else None, tag=args.tag,
                since=args.since, until=args.until,
            )
        except (OSError, ValueError) as exc:
            err_console.print(f"Could not export sessions: {exc}", style="red", markup=False)
            raise SystemExit(1) from None
        console.print(f"Exported {len(records)} sessions to {destination.resolve()}", markup=False, soft_wrap=True)
        return

    if args.backup_sessions is not None:
        destination = Path(args.backup_sessions)
        try:
            records = backup_all_sessions(
                destination, cwd=Path.cwd() if args.here else None, tag=args.tag,
                since=args.since, until=args.until,
            )
        except (OSError, TypeError, ValueError) as exc:
            err_console.print(f"Could not back up sessions: {exc}", style="red", markup=False)
            raise SystemExit(1) from None
        console.print(f"Backed up {len(records)} sessions to {destination.resolve()}", markup=False, soft_wrap=True)
        return

    if args.verify_backup is not None:
        backup = Path(args.verify_backup)
        try:
            report = verify_backup(backup)
        except (OSError, TypeError, ValueError) as exc:
            if args.json:
                sys.stdout.write(json.dumps({
                    "backup": str(backup.resolve()),
                    "valid": False,
                    "sessions": 0,
                    "bytes": 0,
                    "error": str(exc),
                }, ensure_ascii=False) + "\n")
            else:
                err_console.print(f"Could not verify backup: {exc}", style="red", markup=False)
            raise SystemExit(1) from None
        if args.json:
            sys.stdout.write(json.dumps({
                "backup": str(report.backup),
                "valid": True,
                "sessions": report.sessions,
                "bytes": report.bytes,
            }, ensure_ascii=False) + "\n")
        else:
            console.print(
                f"Backup OK: {report.sessions} sessions, {report.bytes} bytes in {report.backup}",
                markup=False, soft_wrap=True,
            )
        return

    if args.restore_sessions is not None:
        backup = Path(args.restore_sessions)
        try:
            report = restore_all_sessions(backup)
        except (OSError, TypeError, ValueError) as exc:
            err_console.print(f"Could not restore sessions: {exc}", style="red", markup=False)
            raise SystemExit(1) from None
        console.print(
            f"Restored {report.restored} sessions ({report.skipped} existing skipped) from {backup.resolve()}",
            markup=False, soft_wrap=True,
        )
        return

    if args.export_session is not None:
        saved = _require_saved_session(args.export_session)
        if args.format == "json":
            sys.stdout.write(json.dumps(saved.to_export_dict(), ensure_ascii=False) + "\n")
        else:
            sys.stdout.buffer.write(saved.to_markdown().encode("utf-8"))
        return

    if args.fork_session is not None:
        saved = _require_saved_session(args.fork_session)
        try:
            sid = fork_session(saved, args.before_turn)
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not create a new session file.", style="red")
            raise SystemExit(1) from None
        console.print(f"Forked session: {sid}", markup=False)
        return

    if args.compare_sessions is not None:
        left, right = (_require_saved_session(sid) for sid in args.compare_sessions)
        shared = common_message_prefix(left.messages, right.messages)
        left_remaining = len(left.messages) - shared
        right_remaining = len(right.messages) - shared
        console.print(
            f"Left: {left.session_id}\nRight: {right.session_id}\n"
            f"Shared stored messages: {shared}\n"
            f"Remaining messages: {left_remaining} left, {right_remaining} right",
            markup=False,
        )
        if left_remaining and right_remaining:
            console.print(f"First different stored message: {shared + 1}")
        return

    if args.demo:
        from .demo import run_demo
        _project_instructions_or_exit()
        raise SystemExit(run_demo())

    session_id = args.resume
    if args.continue_session:
        session_id = latest_session_id(cwd=Path.cwd() if args.here else None)
        if session_id is None:
            if json_output:
                print(json.dumps(_one_shot_error_payload(args.prompt, "No saved sessions found."), ensure_ascii=False))
                raise SystemExit(1)
            where = " in this directory" if args.here else ""
            err_console.print(f"No saved sessions found{where}.", style="red", markup=False)
            raise SystemExit(1)
    if session_id is not None and json_output:
        try:
            saved = read_session(session_id)
        except (OSError, ValueError):
            print(json.dumps(
                _one_shot_error_payload(args.prompt, f"Session '{session_id}': not found or unreadable."),
                ensure_ascii=False,
            ))
            raise SystemExit(1) from None
    else:
        saved = _require_saved_session(session_id) if session_id is not None else None
    try:
        config = Config.from_env()
    except (ProviderConfigError, ValueError) as exc:
        if json_output:
            print(json.dumps(_one_shot_error_payload(args.prompt, str(exc)), ensure_ascii=False))
            raise SystemExit(1) from None
        err_console.print(str(exc), style="red", markup=False)
        raise SystemExit(1) from None

    # CLI args override the saved model and environment defaults.
    if args.model:
        config.model = args.model
    elif saved is not None:
        config.model = saved.model
    if args.base_url:
        config.base_url = args.base_url
    if args.provider:
        config.provider = args.provider
    if args.api_key:
        config.api_key = args.api_key
    if args.max_rounds is not None:
        config.max_rounds = args.max_rounds

    if json_output:
        try:
            project_instructions = load_project_instructions() or ""
        except ProjectInstructionsError as exc:
            print(json.dumps(
                _one_shot_error_payload(args.prompt, f"Project instructions error: {exc}", model=config.model),
                ensure_ascii=False,
            ))
            raise SystemExit(1) from None
    else:
        project_instructions = _project_instructions_or_exit()

    message = args.prompt
    if args.skill:
        try:
            message = compose_skill_prompt(Path.cwd(), args.skill, args.prompt)
        except SkillError as exc:
            if json_output:
                print(json.dumps(
                    _one_shot_error_payload(args.prompt, f"Skill error: {exc}", model=config.model),
                    ensure_ascii=False,
                ))
                raise SystemExit(1) from None
            err_console.print(f"Skill error: {exc}", style="red", markup=False)
            raise SystemExit(1) from None

    if not config.api_key:
        if json_output:
            print(json.dumps(_one_shot_error_payload(
                args.prompt,
                "No API key found. Set one of: OPENAI_API_KEY, DEEPSEEK_API_KEY, or CORECODER_API_KEY.",
                model=config.model,
            ), ensure_ascii=False))
            raise SystemExit(1)
        console.print("[red bold]No API key found.[/]")
        console.print(
            "Set one of: OPENAI_API_KEY, DEEPSEEK_API_KEY, or CORECODER_API_KEY\n"
            "\nExamples:\n"
            "  # OpenAI\n"
            "  export OPENAI_API_KEY=sk-...\n"
            "\n"
            "  # DeepSeek\n"
            "  export OPENAI_API_KEY=sk-... OPENAI_BASE_URL=https://api.deepseek.com\n"
            "\n"
            "  # Ollama (local)\n"
            "  export OPENAI_API_KEY=ollama OPENAI_BASE_URL=http://localhost:11434/v1 CORECODER_MODEL=qwen2.5-coder\n"
        )
        sys.exit(1)

    llm_cls = LiteLLM if config.provider == "litellm" else LLM
    llm = llm_cls(
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        fallback_models=config.fallback_models,
        max_cost_usd=config.max_cost_usd,
        on_fallback=lambda model: err_console.print(f"[dim]Using fallback model: {model}[/dim]"),
    )
    if saved is not None and saved.usage is not None:
        apply_usage(llm, saved.usage)
    # consent layer: ask in the REPL, refuse in one-shot mode, --yes skips it
    if args.yes:
        permission = Permission(allow_all=True)
    elif args.prompt is not None:
        permission = Permission(allowed_tools=args.allow_tool)
    else:
        permission = Permission(ask=_ask_permission, persist_path=DEFAULT_STORE)
    repo_map = build_repo_map() if args.repo_map else None
    try:
        agent = Agent(
            llm=llm,
            tools=[*ALL_TOOLS, *load_mcp_tools(), *load_claude_mem_tools()],
            max_context_tokens=config.max_context_tokens,
            max_rounds=config.max_rounds,
            permission=permission,
            hooks=load_hooks(),
            project_instructions=project_instructions,
            repo_map=repo_map,
        )
    except Exception as exc:
        if json_output:
            print(json.dumps(
                _one_shot_error_payload(args.prompt, str(exc), model=config.model),
                ensure_ascii=False,
            ))
            raise SystemExit(1) from None
        raise

    if saved is not None:
        agent.messages = saved.messages
        resume_line = f"Resumed session: {saved.session_id} (model: {config.model})"
        if json_output:
            err_console.print(resume_line, markup=False)
        else:
            console.print(resume_line, style="green", markup=False)

    # one-shot mode
    if args.prompt is not None:
        options = {"json_output": True} if json_output else {}
        if message != args.prompt:
            options["message"] = message
        _run_once(agent, args.prompt, **options)
        return

    # interactive REPL
    if saved is not None:
        agent.session_id = saved.session_id
    _repl(agent, config)


def _ask_permission(tool_name: str, arguments: dict) -> str:
    """REPL consent prompt. Anything but a clear yes counts as a no."""
    console.print(f"\n[bold yellow]permission requested:[/] [cyan]{tool_name}[/cyan]({_brief(arguments)})")
    try:
        answer = pt_prompt("  [y] allow once  [a] always allow this tool  [n] deny: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("[dim]denied[/dim]")
        return "deny"
    if answer in ("y", "yes"):
        return "once"
    if answer in ("a", "always"):
        return "always"
    return "deny"


def _one_shot_error_payload(prompt: str, error: str, *, model: str | None = None) -> dict:
    return {
        "ok": False,
        "prompt": prompt,
        "text": "",
        "model": model,
        "finish_reason": None,
        "error": error,
        "usage": None,
        "tool_calls": [],
    }


def _one_shot_payload(
    agent: Agent, prompt: str, text: str, *, error: str | None = None,
    tool_calls: list[dict] | None = None,
) -> dict:
    return {
        "ok": error is None,
        "prompt": prompt,
        "text": text,
        "model": getattr(agent.llm, "model", None),
        "finish_reason": getattr(agent, "last_finish_reason", None),
        "error": error,
        "usage": _usage_payload(usage_snapshot(agent.llm)),
        "tool_calls": list(tool_calls or []),
    }


def _run_once(agent: Agent, prompt: str, *, json_output: bool = False, message: str | None = None):
    """Non-interactive: run one prompt and exit."""
    incoming = prompt if message is None else message
    perm = agent.permission
    if not json_output and perm is not None and perm.ask is None and not perm.allow_all:
        console.print("[dim]one-shot mode: mutating tools are refused unless granted by --allow-tool or --yes[/dim]")

    tool_calls: list[dict] = []

    def on_token(tok):
        print(tok, end="", flush=True)

    def on_tool(name, kwargs):
        tool_calls.append({"name": name, "arguments": kwargs})
        if not json_output:
            console.print(f"\n[dim]> {name}({_brief(kwargs)})[/dim]")

    def on_reasoning(tok):
        # thinking goes to stderr so piped stdout stays the plain answer
        if not json_output:
            err_console.print(f"[dim]{tok}[/dim]", end="")

    if json_output:
        try:
            text = agent.chat(incoming, on_tool=on_tool)
        except KeyboardInterrupt:
            print(json.dumps(_one_shot_payload(
                agent, prompt, "", error="Interrupted.", tool_calls=tool_calls,
            ), ensure_ascii=False))
            sys.exit(130)
        except Exception as e:  # noqa: BLE001
            print(json.dumps(_one_shot_payload(
                agent, prompt, "", error=str(e), tool_calls=tool_calls,
            ), ensure_ascii=False))
            sys.exit(1)
        truncated = getattr(agent, "last_finish_reason", None) == "length"
        round_limited = getattr(agent, "round_limit_reached", False)
        if round_limited:
            error = "the agent reached the max_rounds limit and is incomplete."
        elif truncated:
            error = "the reply hit the max_tokens limit and is incomplete."
        else:
            error = None
        print(json.dumps(_one_shot_payload(
            agent, prompt, text or "", error=error, tool_calls=tool_calls,
        ), ensure_ascii=False))
        if error is not None:
            sys.exit(1)
        return

    try:
        agent.chat(incoming, on_token=on_token, on_tool=on_tool, on_reasoning=on_reasoning)
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted.[/yellow]")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        # one-shot mode: print whatever went wrong and exit non-zero
        console.print(f"\n[red]Error: {e}[/red]")
        sys.exit(1)
    print()
    if getattr(agent, "round_limit_reached", False):
        err_console.print(
            "Error: the agent reached the max_rounds limit and is incomplete.",
            style="red",
            markup=False,
        )
        sys.exit(1)
    if getattr(agent, "last_finish_reason", None) == "length":
        err_console.print(
            "Error: the reply hit the max_tokens limit and is incomplete.",
            style="red",
            markup=False,
        )
        sys.exit(1)


def _repl(agent: Agent, config: Config, *, session_id: str | None = None):
    if session_id is None:
        session_id = getattr(agent, "session_id", None)
    """Interactive read-eval-print loop."""
    cwd = Path.cwd()
    perm = agent.permission
    mode = "auto-approve every tool call (--yes)" if (perm and perm.allow_all) else "ask before mutating tools"
    mcp_count = sum(1 for t in agent.tools if t.name.startswith("mcp__"))
    console.print(Panel(
        f"[bold]CoreCoder[/bold] v{__version__}\n"
        f"Model: [cyan]{config.model}[/cyan]"
        + (f"  Base: [dim]{config.base_url}[/dim]" if config.base_url else "")
        + f"\nPermissions: [cyan]{mode}[/cyan]"
        + (f"\nHooks: [cyan]{len(agent.hooks.pre)} pre, {len(agent.hooks.post)} post[/cyan]"
           " from ~/.corecoder/hooks.json" if agent.hooks else "")
        + (f"\nMCP: [cyan]{mcp_count} tools[/cyan] from ~/.corecoder/mcp.json" if mcp_count else "")
        + "\nType [bold]/help[/bold] for commands, [bold]Ctrl+C[/bold] to cancel, [bold]quit[/bold] to exit.",
        border_style="blue",
    ))

    hist_path = os.path.expanduser("~/.corecoder_history")
    history = FileHistory(hist_path)

    # Enter submits, Escape+Enter inserts a newline (for pasting code blocks etc.)
    kb = KeyBindings()

    @kb.add("enter")
    def _submit(event):
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")
    def _newline(event):
        event.current_buffer.insert_text("\n")

    while True:
        try:
            user_input = pt_prompt(
                "You (plan) > " if agent.plan_mode else "You > ",
                history=history,
                multiline=True,
                key_bindings=kb,
                prompt_continuation="...  ",
            ).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\nBye!")
            break

        if not user_input:
            continue

        # built-in commands
        if user_input.lower() in ("quit", "exit", "/quit", "/exit"):
            break
        if user_input == "/help":
            _show_help()
            continue
        if user_input == "/reset":
            agent.reset()
            reset_usage(agent.llm)
            session_id = None
            agent.session_id = None
            console.print("[yellow]Conversation reset.[/yellow]")
            continue
        if user_input == "/plan":
            agent.plan_mode = not agent.plan_mode
            if agent.plan_mode:
                console.print(
                    "[yellow]Plan mode on.[/yellow] The agent can look but not touch: it will "
                    "investigate read-only and present a plan. Type [bold]approve[/bold] to "
                    "accept the plan, or [bold]/plan[/bold] again to exit."
                )
            else:
                console.print("[yellow]Plan mode off.[/yellow]")
            continue
        if agent.plan_mode and user_input.lower() in ("approve", "/approve"):
            agent.plan_mode = False
            console.print("[yellow]Plan mode off.[/yellow]")
            user_input = "approve"  # the approval itself goes to the model, which then executes
        if user_input == "/tokens":
            p = agent.llm.total_prompt_tokens
            c = agent.llm.total_completion_tokens
            line = f"Tokens: [cyan]{p}[/cyan] prompt + [cyan]{c}[/cyan] completion = [bold]{p+c}[/bold] total"
            cost = agent.llm.estimated_cost
            if cost is not None:
                line += f"  (~${cost:.4f})"
            console.print(line)
            continue
        if user_input == "/context":
            _show_context(context_usage(agent.messages), agent.context)
            continue
        if user_input == "/model" or user_input.startswith("/model "):
            new_model = user_input[7:].strip() if user_input.startswith("/model ") else ""
            if new_model:
                agent.llm.model = new_model
                config.model = new_model
                console.print(f"Switched to [cyan]{new_model}[/cyan]")
            else:
                console.print(f"Current model: [cyan]{config.model}[/cyan]")
            continue
        if user_input == "/compact":
            from .context import estimate_tokens
            before = estimate_tokens(agent.messages)
            compressed = agent.context.maybe_compress(agent.messages, agent.llm, force=True)
            after = estimate_tokens(agent.messages)
            if compressed:
                console.print(f"[green]Compressed: {before} → {after} tokens ({len(agent.messages)} messages)[/green]")
            else:
                console.print(f"[dim]Nothing to compress ({before} tokens, {len(agent.messages)} messages)[/dim]")
            continue
        if user_input == "/save":
            session_id = save_session(
                agent.messages,
                config.model,
                session_id=session_id,
                cwd=str(cwd),
                usage=usage_snapshot(agent.llm),
            )
            agent.session_id = session_id
            console.print(f"[green]Session saved: {session_id}[/green]")
            console.print(f"Resume with: corecoder -r {session_id}")
            continue
        if user_input in ("/pin", "/unpin"):
            if session_id is None:
                console.print("[dim]No saved session. Use /save first.[/dim]")
                continue
            try:
                set_session_pinned(session_id, user_input == "/pin")
            except (OSError, ValueError) as exc:
                console.print(f"[red]Could not update the session pin: {exc}[/red]", markup=False)
                continue
            console.print(f"{'Pinned' if user_input == '/pin' else 'Unpinned'} session: {session_id}", markup=False)
            continue
        if user_input == "/rename" or user_input.startswith("/rename "):
            if session_id is None:
                console.print("[dim]No saved session. Use /save first.[/dim]")
                continue
            title = user_input[len("/rename"):].strip()
            if not title:
                console.print("[yellow]Usage: /rename TITLE[/yellow]")
                continue
            try:
                saved = set_session_title(session_id, title)
            except (OSError, ValueError) as exc:
                console.print(f"[red]Could not rename the session: {exc}[/red]", markup=False)
                continue
            console.print(f"Renamed session {session_id}: {saved.title}", markup=False)
            continue
        if user_input in ("/tag", "/untag") or user_input.startswith(("/tag ", "/untag ")):
            if session_id is None:
                console.print("[dim]No saved session. Use /save first.[/dim]")
                continue
            adding = user_input.startswith("/tag")
            command = "/tag" if adding else "/untag"
            tag = user_input[len(command):].strip()
            if not tag:
                console.print(f"[yellow]Usage: {command} TAG[/yellow]")
                continue
            try:
                saved = add_session_tag(session_id, tag) if adding else remove_session_tag(session_id, tag)
            except (OSError, ValueError) as exc:
                console.print(f"[red]Could not update session tags: {exc}[/red]", markup=False)
                continue
            tags = ", ".join(saved.tags) if saved.tags else "(none)"
            console.print(f"Session tags: {tags}", markup=False)
            continue
        if user_input == "/diff":
            from .tools.edit import _changed_files
            if not _changed_files:
                console.print("[dim]No files modified this session.[/dim]")
            else:
                console.print(f"[bold]Files modified this session ({len(_changed_files)}):[/bold]")
                for f in sorted(_changed_files):
                    console.print(f"  [cyan]{f}[/cyan]")
            continue
        if user_input == "/checkpoints":
            _show_checkpoints()
            continue
        if user_input.startswith("/checkpoints "):
            parts = user_input.split()
            if len(parts) in (2, 3) and parts[1] == "discard":
                steps = 1
                valid = True
                if len(parts) == 3:
                    try:
                        steps = int(parts[2])
                    except ValueError:
                        valid = False
                    if not 1 <= steps <= 100:
                        valid = False
                if valid:
                    _discard_pending_checkpoints(steps)
                    continue
            console.print("[yellow]Usage: /checkpoints discard [N][/yellow]")
            continue
        if user_input == "/permissions":
            permission = agent.permission
            if permission is None:
                console.print("[dim]No permission layer is active in this session.[/dim]")
            else:
                if permission.allow_all:
                    console.print("[dim]All tools are approved for this session (--yes).[/dim]")
                granted = permission.always_allowed() if hasattr(permission, "always_allowed") else []
                if granted:
                    console.print("Always allowed: " + ", ".join(granted), markup=False)
                else:
                    console.print("No tools are always allowed.", style="dim")
                console.print(f"[dim]Stored in {DEFAULT_STORE}[/dim]")
            continue
        if user_input == "/revoke" or user_input.startswith("/revoke "):
            parts = user_input.split()
            if len(parts) != 2:
                console.print("[yellow]Usage: /revoke TOOL[/yellow]")
                continue
            try:
                tool_name = normalize_tool_name(parts[1])
            except ValueError:
                console.print("[yellow]Usage: /revoke TOOL[/yellow]")
                continue
            permission = agent.permission
            if permission is None or not permission.revoke_tool(tool_name):
                console.print(f"[yellow]No saved permission for {tool_name}.[/yellow]", markup=False)
                continue
            console.print(f"Revoked saved permission for {tool_name}", markup=False)
            continue
        if user_input == "/export" or user_input.startswith("/export "):
            target = user_input[len("/export"):].strip()
            text = dialogue_markdown(agent.messages, session_id or "")
            if target:
                try:
                    Path(target).write_text(text, encoding="utf-8")
                except OSError as exc:
                    console.print(f"[red]Could not export the dialogue: {exc}[/red]", markup=False)
                    continue
                console.print(f"Exported to [cyan]{target}[/cyan]")
            else:
                sys.stdout.write(text)
            continue
        undo_parts = user_input.split()
        if undo_parts[:1] == ["/undo"]:
            if len(undo_parts) > 2:
                console.print("[yellow]Usage: /undo [N][/yellow]")
                continue
            steps = 1
            if len(undo_parts) == 2:
                try:
                    steps = int(undo_parts[1])
                except ValueError:
                    steps = 0
                if not 1 <= steps <= 100:
                    console.print("[yellow]Usage: /undo [N][/yellow]")
                    continue
            _undo_pending_checkpoints(steps)
            continue
        if user_input == "/sessions" or user_input.startswith("/sessions "):
            args = user_input.split()[1:]
            here = pinned = search_content = False
            tag = None
            query = []
            index = 0
            valid = True
            while index < len(args):
                arg = args[index]
                if arg == "--here":
                    here = True
                elif arg == "--pinned":
                    pinned = True
                elif arg == "--search-content":
                    search_content = True
                elif arg == "--tag":
                    index += 1
                    if index >= len(args) or args[index].startswith("--"):
                        valid = False
                        break
                    tag = args[index]
                elif arg.startswith("--"):
                    valid = False
                    break
                else:
                    query.append(arg)
                index += 1
            if not valid or (search_content and not query):
                console.print(
                    "[yellow]Usage: /sessions [QUERY] [--here] [--pinned] [--tag TAG] [--search-content][/yellow]"
                )
                continue
            _show_sessions(
                " ".join(query),
                cwd=cwd if here else None,
                search_content=search_content,
                pinned=pinned,
                tag=tag,
            )
            continue
        if user_input == "/mcp" or user_input.startswith("/mcp "):
            _mcp(user_input[4:].strip())
            continue
        if user_input == "/skills":
            _show_skills(cwd)
            continue
        if user_input == "/skill" or user_input.startswith("/skill "):
            composed = _skill(cwd, user_input[6:].strip())
            if composed is None:
                continue
            # the chosen skill plus the task go through the ordinary chat entry below
            user_input = composed

        # an unknown /command shouldn't be sent to the model as a prompt
        if user_input.startswith("/"):
            console.print(f"[yellow]Unknown command: {user_input.split()[0]} (try /help)[/yellow]")
            continue

        # call the agent
        streamed: list[str] = []

        def on_token(tok, streamed=streamed):
            streamed.append(tok)
            print(tok, end="", flush=True)

        def on_tool(name, kwargs):
            console.print(f"\n[dim]> {name}({_brief(kwargs)})[/dim]")

        def on_reasoning(tok, streamed=streamed):
            # dim the thinking inline; mark the stream non-empty so the final
            # newline logic below still fires even if the reply itself is empty
            streamed.append(tok)
            console.print(f"[dim]{tok}[/dim]", end="")

        try:
            response = agent.chat(user_input, on_token=on_token, on_tool=on_tool,
                                  on_reasoning=on_reasoning)
            if streamed:
                print()  # newline after streamed tokens
            else:
                # response wasn't streamed (came after tool calls)
                console.print(Markdown(response))
            if getattr(agent, "round_limit_reached", False):
                console.print("[yellow]The agent reached the max_rounds limit and is incomplete.[/yellow]")
            if getattr(agent, "last_finish_reason", None) == "length":
                console.print("[yellow]The reply hit the max_tokens limit and is incomplete.[/yellow]")
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted.[/yellow]")
        except Exception as e:  # noqa: BLE001
            # keep the REPL alive no matter what chat() throws
            console.print(f"\n[red]Error: {e}[/red]")


def _mcp(arg: str):
    """The /mcp command: server states, or `reconnect <name>` to revive one."""
    from . import mcp
    parts = arg.split()
    if not parts:
        if not mcp._live_clients:
            console.print("[dim]No MCP servers running (configure ~/.corecoder/mcp.json).[/dim]")
        for client in mcp._live_clients:
            if client.error is None:
                console.print(f"  [cyan]{client.name}[/cyan]: alive, {len(client.tools)} tools")
            else:
                console.print(
                    f"  [cyan]{client.name}[/cyan]: [red]dead[/red] ({client.error})"
                    f", revive with /mcp reconnect {client.name}"
                )
        return
    if len(parts) == 2 and parts[0] == "reconnect":
        client = next((c for c in mcp._live_clients if c.name == parts[1]), None)
        if client is None:
            console.print(f"[red]No MCP server named '{parts[1]}'.[/red]")
            return
        try:
            client.reconnect()
        except (mcp.MCPError, OSError) as e:
            console.print(f"[red]Reconnect failed:[/red] {e}")
        else:
            console.print(f"[green]Reconnected:[/green] [cyan]{client.name}[/cyan], {len(client.tools)} tools")
        return
    console.print("[yellow]Usage: /mcp [reconnect <name>][/yellow]")


def _show_skills(cwd: Path):
    """The /skills command: names under .corecoder/skills/ that /skill accepts."""
    from .skills import list_skills
    names = list_skills(cwd)
    if not names:
        console.print("[dim]No workspace skills (create .corecoder/skills/<name>/SKILL.md).[/dim]")
        return
    console.print("[bold]Workspace skills:[/bold]")
    for name in names:
        console.print(f"  {name}", style="cyan", markup=False)
    console.print("[dim]Preview with /skill <name>; add a task to run it.[/dim]")


def _skill(cwd: Path, arg: str) -> str | None:
    """The /skill command: preview a workspace skill, or compose it with a task.

    Returns the composed prompt for the ordinary chat entry, or None when the
    command was handled locally (usage, preview, errors).
    """
    from .skills import SkillError, load_skill
    if not arg:
        console.print("[yellow]Usage: /skill <name> [task...][/yellow]")
        return None
    name, _, task = arg.partition(" ")
    task = task.strip()
    try:
        text = load_skill(cwd, name)
    except SkillError as exc:
        console.print(f"Skill error: {exc} (see /skills)", markup=False, style="red")
        return None
    if not task:
        console.print(Markdown(text))
        console.print(f"Preview only; run it with /skill {name} <task>.", style="dim", markup=False)
        return None
    return (
        f"Apply the workspace skill '{name}' below to the task.\n\n"
        f"{text}\n\nTask: {task}"
    )


def _show_help():
    console.print(Panel(
        "[bold]Commands:[/bold]\n"
        "  /help          Show this help\n"
        "  /reset         Clear conversation history\n"
        "  /model         Show current model\n"
        "  /model <name>  Switch model mid-conversation\n"
        "  /tokens        Show token usage\n"
        "  /context       Show the current context estimate and compaction thresholds\n"
        "  /compact       Compress conversation context\n"
        "  /diff          Show files modified this session\n"
        "  /export [FILE] Export the dialogue as Markdown (stdout without FILE)\n"
        "  /checkpoints   List pending undo checkpoints newest first\n"
        "  /checkpoints discard [N]  Drop pending checkpoints without touching files\n"
        "  /undo [N]      Revert the most recent file change, or the last N\n"
        "  /permissions   List tools saved with always-allow consent\n"
        "  /revoke TOOL   Remove a tool from the saved always-allow list\n"
        "  /plan          Toggle plan mode: read-only, then a plan to approve\n"
        "  /save          Save session to disk\n"
        "  /rename TITLE  Set a searchable title on the saved session\n"
        "  /tag TAG       Add a tag to the saved session; /untag TAG removes it\n"
        "  /pin           Pin the saved session; /unpin removes the pin\n"
        "  /sessions [QUERY] List saved sessions; filters: --here, --pinned, --tag TAG, --search-content\n"
        "  /skills        List workspace skills (.corecoder/skills/<name>/SKILL.md)\n"
        "  /skill <name>  Preview a skill; add a task after the name to run it\n"
        "  /mcp           MCP server status; /mcp reconnect <name> revives a dead one\n"
        "  quit           Exit CoreCoder\n"
        "\n"
        "[bold]Input:[/bold]\n"
        "  Enter          Submit message\n"
        "  Esc+Enter      Insert newline (for pasting code)",
        title="CoreCoder Help",
        border_style="dim",
    ))


def _brief(kwargs: dict, maxlen: int = 80) -> str:
    s = ", ".join(f"{k}={repr(v)[:40]}" for k, v in kwargs.items())
    return s[:maxlen] + ("..." if len(s) > maxlen else "")
