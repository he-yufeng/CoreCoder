"""Project instructions: the one CORECODER.md at the working directory root.

Read once when an Agent starts, never searched for in parent directories. The
file is prompt text for the model: nothing is executed and it grants no tools
or permissions. Anything unsafe or unreadable fails loudly instead of being
silently skipped.
"""

import stat
from pathlib import Path

INSTRUCTIONS_FILE = "CORECODER.md"
# Same ceiling as a workspace skill: one instruction file, not a corpus.
MAX_INSTRUCTIONS_BYTES = 64 * 1024


class ProjectInstructionsError(ValueError):
    """CORECODER.md exists but cannot be loaded safely."""


def load_project_instructions(cwd: Path | None = None) -> str | None:
    """Return CORECODER.md from cwd, or None when the file is absent or blank.

    Raises ProjectInstructionsError for a symlink, a non-regular file, an
    unreadable or oversized file, a path outside cwd, or non-UTF-8 content.
    """
    root = Path.cwd() if cwd is None else Path(cwd)
    path = root / INSTRUCTIONS_FILE
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProjectInstructionsError(f"Could not inspect {INSTRUCTIONS_FILE}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ProjectInstructionsError(f"{INSTRUCTIONS_FILE} is a symlink; keep project instructions as a regular file")
    if not stat.S_ISREG(info.st_mode):
        raise ProjectInstructionsError(f"{INSTRUCTIONS_FILE} is not a regular file")
    resolved = path.resolve()
    if resolved.parent != root.resolve():
        raise ProjectInstructionsError(f"{INSTRUCTIONS_FILE} resolves outside {root}")
    if info.st_size > MAX_INSTRUCTIONS_BYTES:
        raise ProjectInstructionsError(f"{INSTRUCTIONS_FILE} is {info.st_size:,} bytes; the limit is {MAX_INSTRUCTIONS_BYTES:,}")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProjectInstructionsError(f"{INSTRUCTIONS_FILE} is not UTF-8 text") from exc
    except OSError as exc:
        raise ProjectInstructionsError(f"Could not read {INSTRUCTIONS_FILE}: {exc}") from exc
    return text if text.strip() else None
