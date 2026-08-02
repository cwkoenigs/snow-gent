"""Skill loading with progressive disclosure.

A skill is a markdown file with YAML frontmatter. Only the frontmatter (name +
description) goes into the system prompt; the body is loaded on demand via the
`load_skill` tool.

This is the same pattern Claude Code uses, and the reason is context economy:
five skills at ~800 tokens each would be 4k tokens burned on every single
triage call, most of it irrelevant to the error at hand. The catalogue costs
~150 tokens and the model pulls only what it needs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    when_to_use: str
    body: str
    path: Path


class SkillLibrary:
    def __init__(self, skills: dict[str, Skill]) -> None:
        self._skills = skills

    @classmethod
    def load(cls, root: Path) -> SkillLibrary:
        skills: dict[str, Skill] = {}
        if not root.exists():
            log.warning("skills directory %s does not exist; running without skills", root)
            return cls(skills)

        for path in sorted(root.glob("*/SKILL.md")):
            try:
                skill = _parse(path)
            except Exception:  # noqa: BLE001 - a malformed skill must not stop startup
                log.exception("failed to parse skill at %s; skipping", path)
                continue
            if skill.name in skills:
                log.warning("duplicate skill name %r at %s; keeping the first", skill.name, path)
                continue
            skills[skill.name] = skill

        log.info("loaded %d skills from %s: %s", len(skills), root, sorted(skills))
        return cls(skills)

    def catalogue(self) -> str:
        """The line-per-skill index that goes into the system prompt."""
        if not self._skills:
            return "(no skills available)"
        return "\n".join(
            f"- {s.name}: {s.description} Use when: {s.when_to_use}"
            for s in sorted(self._skills.values(), key=lambda s: s.name)
        )

    def names(self) -> list[str]:
        return sorted(self._skills)

    def body(self, name: str) -> str:
        skill = self._skills.get(name)
        if skill is None:
            raise KeyError(f"unknown skill {name!r}; available: {self.names()}")
        return skill.body

    def __len__(self) -> int:
        return len(self._skills)


def _parse(path: Path) -> Skill:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise ValueError(f"{path} has no YAML frontmatter")

    _, frontmatter, body = text.split("---", 2)
    meta = yaml.safe_load(frontmatter) or {}

    name = meta.get("name") or path.parent.name
    description = meta.get("description")
    if not description:
        raise ValueError(f"{path} frontmatter is missing 'description'")

    return Skill(
        name=str(name),
        description=str(description).strip(),
        when_to_use=str(meta.get("when_to_use", "")).strip(),
        body=body.strip(),
        path=path,
    )
