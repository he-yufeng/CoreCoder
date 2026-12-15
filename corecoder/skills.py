"""Workspace skills: reusable Markdown instructions in .corecoder/skills/.

A skill is a plain SKILL.md the user keeps in the project. Nothing here is
executed or auto-discovered beyond the workspace directory; the REPL only
reads the single file the user names.
"""

from pathlib import Path

# A skill is instructions for one kind of task, not a corpus.
MAX_SKILL_BYTES = 64 * 1024


class SkillError(ValueError):
    """A named skill cannot be used: missing, unsafe, or not plain text."""


def _skills_dir(cwd: Path) -> Path:
    return cwd / ".corecoder" / "skills"


def list_skills(cwd: Path) -> list[str]:
    """Names /skill accepts: directories under .corecoder/skills/ holding a SKILL.md."""
    root = _skills_dir(cwd)
    if not root.is_dir():
        return []
    names = []
    for child in root.iterdir():
        skill = child / "SKILL.md"
        if child.is_dir() and not child.is_symlink() and skill.is_file() and not skill.is_symlink():
            names.append(child.name)
    return sorted(names)


def load_skill(cwd: Path, name: str) -> str:
    """Return the Markdown body of one workspace skill, refusing anything unsafe."""
    # A name is one path segment; anything else could escape the skills directory.
    if not name or name in (".", "..") or name != Path(name).name:
        raise SkillError(f"Invalid skill name: {name!r}")
    root = _skills_dir(cwd)
    directory = root / name
    path = directory / "SKILL.md"
    if directory.is_symlink() or path.is_symlink():
        raise SkillError(f"Skill '{name}' is a symlink; keep skills as regular files")
    if not path.is_file():
        raise SkillError(f"No skill named '{name}' (expected {path})")
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise SkillError(f"Skill '{name}' resolves outside {root}")
    size = path.stat().st_size
    if size > MAX_SKILL_BYTES:
        raise SkillError(f"Skill '{name}' is {size:,} bytes; the limit is {MAX_SKILL_BYTES:,}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SkillError(f"Skill '{name}' is not UTF-8 text") from exc
