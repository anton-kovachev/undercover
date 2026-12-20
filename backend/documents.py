"""The governed documents the backend serves as text, kept in the documents table."""

import re
from pathlib import Path
from typing import Any

import yaml

from backend.database import Database

FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
POLICY_WORDING = "policy_wording"
CLAIMS_MANUAL = "claims_manual"
DOCUMENT_FILES = {
    POLICY_WORDING: "policy_wording.md",
    CLAIMS_MANUAL: "claims_manual.md",
}


def parse_document(text: str) -> tuple[dict[str, Any], str]:
    """Split a governed document into its front matter and body."""
    match = FRONT_MATTER.match(text)
    if match is None:
        raise ValueError("A governed document starts with front matter")
    return yaml.safe_load(match.group(1)), text[match.end() :]


class DocumentRepository:
    """Reads and writes the policy wording and the claims manual."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def load(self, context_dir: Path) -> None:
        """Save both documents from the governed files, with their versions."""
        for source, file in DOCUMENT_FILES.items():
            text = (context_dir / file).read_text(encoding="utf-8")
            meta, body = parse_document(text)
            origin = meta["source"]
            self._db.execute(
                "INSERT OR REPLACE INTO documents "
                "(source, file, version, system, owner, reviewed, text) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    source,
                    file,
                    str(meta["version"]),
                    origin["system"],
                    origin["owner"],
                    str(origin["reviewed"]),
                    body.strip(),
                ),
            )

    def text(self, source: str) -> str | None:
        """Return one document's text, if it has been loaded."""
        row = self._db.fetch_one(
            "SELECT text FROM documents WHERE source = ?", (source,)
        )
        return str(row["text"]) if row else None

    def version(self, source: str) -> str | None:
        """Return one document's version, if it has been loaded."""
        row = self._db.fetch_one(
            "SELECT version FROM documents WHERE source = ?", (source,)
        )
        return str(row["version"]) if row else None
