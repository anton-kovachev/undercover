"""The documents the backend serves as text."""

import re
from pathlib import Path

from pydantic import BaseModel

from backend.settings import DATA_DIR

INSTRUCTIONS_PATH = Path(__file__).resolve().parent / "instructions.md"
POLICY_WORDING_PATH = DATA_DIR / "policy_wording.md"
CLAIMS_MANUAL_PATH = DATA_DIR / "claims_manual.md"
MINIMUM_SEARCH_TERM_LENGTH = 3


class KnowledgeSection(BaseModel):
    """One named section of a reference document."""

    source: str
    section_id: str
    title: str
    text: str


def read_instructions() -> str:
    """Return the agent's instructions."""
    return INSTRUCTIONS_PATH.read_text(encoding="utf-8")


def read_policy_wording() -> str:
    """Return the policy wording."""
    return POLICY_WORDING_PATH.read_text(encoding="utf-8")


def _section_id(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def sections(source: str) -> list[KnowledgeSection]:
    """Split one reference document into stable named sections."""
    path = POLICY_WORDING_PATH if source == "wording" else CLAIMS_MANUAL_PATH
    if source not in {"wording", "manual"}:
        raise ValueError(f"Unknown knowledge source {source}")
    parts = re.split(
        r"^#{2,3} (.+)$", path.read_text(encoding="utf-8"), flags=re.MULTILINE
    )
    return [
        KnowledgeSection(
            source=source,
            section_id=_section_id(parts[index]),
            title=parts[index],
            text=parts[index + 1].strip(),
        )
        for index in range(1, len(parts), 2)
    ]


def search_knowledge(query: str) -> list[KnowledgeSection]:
    """Find relevant manual and wording sections by their terms."""
    terms = [
        term
        for term in re.findall(r"[a-z0-9]+", query.lower())
        if len(term) >= MINIMUM_SEARCH_TERM_LENGTH
    ]
    matches = [
        section
        for source in ("wording", "manual")
        for section in sections(source)
        if any(term in f"{section.title} {section.text}".lower() for term in terms)
    ]
    return matches


def get_section(source: str, section_id: str) -> KnowledgeSection | None:
    """Return one reference section by stable source and identifier."""
    return next(
        (section for section in sections(source) if section.section_id == section_id),
        None,
    )
