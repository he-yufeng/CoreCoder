"""Workspace skill loading: names, symlinks, size, and encoding boundaries."""

import os

import pytest

from corecoder.skills import MAX_SKILL_BYTES, SkillError, list_skills, load_skill


def _write_skill(cwd, name, body="# Checklist\n\nList facts first.\n"):
    path = cwd / ".corecoder" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_list_is_sorted_and_only_counts_directories_with_a_skill_file(tmp_path):
    _write_skill(tmp_path, "review")
    _write_skill(tmp_path, "deploy")
    (tmp_path / ".corecoder" / "skills" / "empty").mkdir()
    (tmp_path / ".corecoder" / "skills" / "loose.md").write_text("x", encoding="utf-8")

    assert list_skills(tmp_path) == ["deploy", "review"]


def test_list_without_a_skills_directory_is_empty(tmp_path):
    assert list_skills(tmp_path) == []


def test_load_returns_the_markdown_body(tmp_path):
    _write_skill(tmp_path, "review", "# Review\n\nLook twice.\n")

    assert load_skill(tmp_path, "review") == "# Review\n\nLook twice.\n"


def test_load_uses_the_given_directory_not_the_process_cwd(tmp_path, monkeypatch):
    _write_skill(tmp_path, "review")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert "List facts first." in load_skill(tmp_path, "review")
    assert list_skills(elsewhere) == []


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "../review", "/etc"])
def test_load_rejects_names_that_are_not_one_path_segment(tmp_path, name):
    _write_skill(tmp_path, "review")

    with pytest.raises(SkillError, match="Invalid skill name"):
        load_skill(tmp_path, name)


def test_load_rejects_an_unknown_name(tmp_path):
    _write_skill(tmp_path, "review")

    with pytest.raises(SkillError, match="No skill named 'missing'"):
        load_skill(tmp_path, "missing")


def test_load_rejects_symlinked_skills_and_list_skips_them(tmp_path):
    _write_skill(tmp_path, "review")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("# Outside\n", encoding="utf-8")
    skills = tmp_path / ".corecoder" / "skills"
    os.symlink(outside, skills / "linked-dir")
    (skills / "linked-file").mkdir()
    os.symlink(outside / "SKILL.md", skills / "linked-file" / "SKILL.md")

    assert list_skills(tmp_path) == ["review"]
    with pytest.raises(SkillError, match="symlink"):
        load_skill(tmp_path, "linked-dir")
    with pytest.raises(SkillError, match="symlink"):
        load_skill(tmp_path, "linked-file")


def test_load_rejects_oversized_skills(tmp_path):
    path = _write_skill(tmp_path, "big")
    path.write_bytes(b"x" * (MAX_SKILL_BYTES + 1))

    with pytest.raises(SkillError, match="limit"):
        load_skill(tmp_path, "big")


def test_load_rejects_non_utf8_content(tmp_path):
    path = _write_skill(tmp_path, "binary")
    path.write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(SkillError, match="not UTF-8"):
        load_skill(tmp_path, "binary")


def test_symlinked_skills_or_corecoder_dir_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    (outside / "evil").mkdir(parents=True)
    (outside / "evil" / "SKILL.md").write_text("# Escaped\n", encoding="utf-8")

    proj_a = tmp_path / "proj_a"
    (proj_a / ".corecoder").mkdir(parents=True)
    os.symlink(outside, proj_a / ".corecoder" / "skills")
    assert list_skills(proj_a) == []
    with pytest.raises(SkillError, match="symlink"):
        load_skill(proj_a, "evil")

    outside_cc = tmp_path / "outside_cc"
    (outside_cc / "skills" / "evil").mkdir(parents=True)
    (outside_cc / "skills" / "evil" / "SKILL.md").write_text("# Escaped\n", encoding="utf-8")
    proj_b = tmp_path / "proj_b"
    proj_b.mkdir()
    os.symlink(outside_cc, proj_b / ".corecoder")
    assert list_skills(proj_b) == []
    with pytest.raises(SkillError, match="symlink"):
        load_skill(proj_b, "evil")


@pytest.mark.parametrize("name", [r"a\b", r"..\review", "bad\x00name"])
def test_load_rejects_backslashes_and_nul_bytes(tmp_path, name):
    _write_skill(tmp_path, "review")
    with pytest.raises(SkillError, match="Invalid skill name"):
        load_skill(tmp_path, name)


def test_valid_skill_name_punctuation_still_loads(tmp_path):
    _write_skill(tmp_path, "my-skill_1.2", "# Valid\n")
    assert list_skills(tmp_path) == ["my-skill_1.2"]
    assert load_skill(tmp_path, "my-skill_1.2") == "# Valid\n"

