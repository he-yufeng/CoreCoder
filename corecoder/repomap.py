"""A bounded static map of the working directory for --repo-map.

Lists file paths, line counts and top-level Python definitions only. It reads
no file bodies into the prompt, skips common build/vendor directories and
lockfiles, and respects .gitignore when git is available. This is orientation
for large repositories, not a retrieval index.
"""

import ast
import os
import subprocess
from pathlib import Path

MAX_FILE_BYTES = 256_000
MAX_SYMBOLS = 12

_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", ".next", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "target", "vendor", "coverage",
}
_SKIP_BASENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock",
    "Cargo.lock", "go.sum", "composer.lock",
}
_SKIP_SUFFIXES = (
    ".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe", ".bin", ".whl", ".zip", ".gz",
    ".tar", ".tgz", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff",
    ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".lock",
)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def _sensitive(name: str) -> bool:
    lower = name.lower()
    return (
        lower == ".env"
        or lower.startswith((".env.", "id_rsa"))
        or lower.endswith(_SENSITIVE_SUFFIXES)
    )


def _ignored_name(name: str) -> bool:
    lower = name.lower()
    return (
        name in _SKIP_BASENAMES
        or lower.endswith(_SKIP_SUFFIXES)
        or _sensitive(name)
    )


def _git_files(root: Path) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [item for item in proc.stdout.decode("utf-8", "replace").split("\0") if item]


def _walk_files(root: Path) -> list[str]:
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames if not name.startswith(".") and name not in _SKIP_DIRS
        )
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            found.append((base / name).relative_to(root).as_posix())
    return found


def _collect(root: Path) -> list[str]:
    raw = _git_files(root)
    if raw is None:
        raw = _walk_files(root)
    paths = []
    for rel in raw:
        pure = Path(rel)
        if pure.is_absolute() or ".." in pure.parts:
            continue
        if any(part in _SKIP_DIRS or part.startswith(".") for part in pure.parts[:-1]):
            continue
        if _ignored_name(pure.name):
            continue
        path = root / pure
        try:
            stat = path.lstat()
        except OSError:
            continue
        if not path.is_file() or path.is_symlink() or stat.st_size > MAX_FILE_BYTES:
            continue
        paths.append(pure.as_posix())
    return sorted(paths)


def _python_symbols(tree: ast.Module) -> tuple[list[str], int]:
    symbols = []
    total = 0
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            label = f"class {node.name}@{node.lineno}"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            label = f"{prefix} {node.name}@{node.lineno}"
        else:
            continue
        total += 1
        if len(symbols) < MAX_SYMBOLS:
            symbols.append(label)
    return symbols, total - len(symbols)


def _summarize(root: Path, rel: str) -> str | None:
    path = root / rel
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:1024]:
        return None
    text = data.decode("utf-8", "replace")
    lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    summary = f"{rel} ({lines} lines)"
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, MemoryError):
            tree = None
        if tree is not None:
            symbols, overflow = _python_symbols(tree)
            if symbols:
                summary += ": " + ", ".join(symbols)
                if overflow:
                    summary += f", +{overflow} more"
    return summary


def build_repo_map(root=None, *, max_files: int = 120, max_chars: int = 6000) -> str:
    """Return a compact deterministic file/symbol map of root, capped in size."""
    if max_files <= 0 or max_chars <= 0:
        return ""
    base = Path(root).expanduser() if root is not None else Path.cwd()
    if not base.is_dir():
        return ""
    paths = _collect(base)
    if not paths:
        return ""
    selected = paths[:max_files]
    entries = [entry for rel in selected if (entry := _summarize(base, rel)) is not None]
    total = len(paths)
    header = f"Repository files ({len(selected)} of {total}):"
    if not entries:
        return header[:max_chars]
    items = list(entries)
    if total > len(selected):
        items.append(f"... ({total - len(selected)} more file(s) not shown)")
    full = "\n".join([header, *items])
    if len(full) <= max_chars:
        return full

    kept_files = 0
    current = header
    for item in items:
        candidate = current + "\n" + item
        if len(candidate) <= max_chars:
            current = candidate
            if not item.startswith("... ("):
                kept_files += 1
            continue
        omitted = total - kept_files
        note = f"... ({omitted} more file(s) not shown)"
        room = max_chars - len(current) - 1
        if room <= len(note):
            return (current[: max_chars - len(note)].rstrip() + "\n" + note)[:max_chars]
        return current + "\n" + note
    return current
