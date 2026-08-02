"""Skill loading — including the shipped skills, which must actually parse."""

from pathlib import Path

import pytest

from snow_gent.skills import SkillLibrary

REPO_SKILLS = Path(__file__).resolve().parents[1] / "skills"


def test_shipped_skills_all_parse():
    lib = SkillLibrary.load(REPO_SKILLS)
    assert len(lib) >= 5, f"expected the shipped skills to load, got {lib.names()}"


def test_catalogue_is_compact():
    """The catalogue goes into every prompt, so it must stay small."""
    catalogue = SkillLibrary.load(REPO_SKILLS).catalogue()
    assert len(catalogue) < 2000, "skill catalogue is too large for a per-call prompt"


def test_bodies_are_retrievable():
    lib = SkillLibrary.load(REPO_SKILLS)
    for name in lib.names():
        assert lib.body(name).strip()


def test_unknown_skill_raises(tmp_path):
    with pytest.raises(KeyError):
        SkillLibrary.load(REPO_SKILLS).body("no-such-skill")


def test_missing_directory_degrades_gracefully(tmp_path):
    """A missing skills mount must not stop the agent from starting."""
    lib = SkillLibrary.load(tmp_path / "nope")
    assert len(lib) == 0
    assert lib.catalogue() == "(no skills available)"


def test_malformed_skill_is_skipped_not_fatal(tmp_path):
    (tmp_path / "good").mkdir()
    (tmp_path / "good" / "SKILL.md").write_text(
        "---\nname: good\ndescription: fine\nwhen_to_use: always\n---\nbody"
    )
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "SKILL.md").write_text("no frontmatter here")

    lib = SkillLibrary.load(tmp_path)
    assert lib.names() == ["good"]


def test_frontmatter_without_description_is_rejected(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "SKILL.md").write_text("---\nname: x\n---\nbody")
    assert len(SkillLibrary.load(tmp_path)) == 0
