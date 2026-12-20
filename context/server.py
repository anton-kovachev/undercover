"""The context layer: seven read-only tools over the governed files in this folder."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from mangum import Mangum
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

FOLDER = Path(__file__).parent
SECTION_HEADING = re.compile(r"^## (\d+)\. (.+)$", re.MULTILINE)
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
SEARCH_LIMIT = 5
MIN_WORD = 3
DOCUMENTS = {
    "policy_wording": "policy_wording.md",
    "claims_manual": "claims_manual.md",
}


@dataclass(frozen=True)
class Provenance:
    """Where a file comes from and who answers for it."""

    file: str
    system: str
    owner: str
    reviewed: str

    def header(self) -> str:
        """One line that names the file, system, owner and review date."""
        return (
            f"Source: {self.file} (system: {self.system}; owner: {self.owner}; "
            f"reviewed: {self.reviewed})"
        )


@dataclass(frozen=True)
class Section:
    """One numbered section of a governed document."""

    number: str
    title: str
    text: str


@dataclass(frozen=True)
class Document:
    """A governed document split into its numbered sections."""

    provenance: Provenance
    version: str
    sections: tuple[Section, ...]


def _yaml(name: str) -> tuple[dict[str, Any], Provenance]:
    data = yaml.safe_load((FOLDER / name).read_text(encoding="utf-8"))
    source = data["source"]
    return data, Provenance(
        name, source["system"], source["owner"], str(source["reviewed"])
    )


def _document(name: str) -> Document:
    text = (FOLDER / name).read_text(encoding="utf-8")
    match = FRONT_MATTER.match(text)
    if match is None:
        raise ValueError(f"{name} has no front matter")
    meta = yaml.safe_load(match.group(1))
    body = text[match.end() :]
    headings = list(SECTION_HEADING.finditer(body))
    sections = tuple(
        Section(
            heading.group(1),
            heading.group(2).strip(),
            body[
                heading.start() : headings[i + 1].start()
                if i + 1 < len(headings)
                else len(body)
            ].strip(),
        )
        for i, heading in enumerate(headings)
    )
    source = meta["source"]
    return Document(
        Provenance(name, source["system"], source["owner"], str(source["reviewed"])),
        str(meta["version"]),
        sections,
    )


class Library:
    """The governed files, parsed once per process."""

    def __init__(self) -> None:
        self.glossary, self.glossary_from = _yaml("glossary.yaml")
        self.dictionary, self.dictionary_from = _yaml("data_dictionary.yaml")
        self.plans, self.plans_from = _yaml("plans.yaml")
        self.rules, self.rules_from = _yaml("claim_rules.yaml")
        self.reference, self.reference_from = _yaml("reference_data.yaml")
        self.documents = {key: _document(file) for key, file in DOCUMENTS.items()}

    def lookup_term(self, term: str) -> str:
        """Define a term from the policy wording."""
        wanted = term.strip().casefold()
        for entry in self.glossary["terms"]:
            if entry["term"].casefold() == wanted:
                sections = ", ".join(str(s) for s in entry["sections"])
                return (
                    f"{self.glossary_from.header()}\n{entry['term']}: "
                    f"{entry['definition']} (policy wording section {sections})"
                )
        known = ", ".join(entry["term"] for entry in self.glossary["terms"])
        return f"{self.glossary_from.header()}\nNo term {term!r}. Terms: {known}"

    def describe_fields(self, record: str) -> str:
        """Say what each field of a record means."""
        wanted = record.strip().casefold().replace(" ", "_")
        for entry in self.dictionary["records"]:
            if entry["record"] == wanted:
                lines = [
                    f"- {field['field']}: {field['meaning']}"
                    + (
                        f" Values: {', '.join(field['values'])}."
                        if "values" in field
                        else ""
                    )
                    for field in entry["fields"]
                ]
                return "\n".join(
                    [
                        self.dictionary_from.header(),
                        f"{entry['record']}: {entry['description']}",
                        *lines,
                    ]
                )
        known = ", ".join(entry["record"] for entry in self.dictionary["records"])
        return (
            f"{self.dictionary_from.header()}\nNo record {record!r}. Records: {known}"
        )

    def get_plan(self, plan: str) -> str:
        """Give a plan's limits, waiting periods and deductible."""
        wanted = plan.strip().casefold()
        for entry in self.plans["plans"]:
            if wanted in (entry["plan"], entry["name"].casefold()):
                lines = [f"- {key}: {value}" for key, value in entry.items()]
                applies = ", ".join(self.plans["deductible_applies_to"])
                add_ons = "; ".join(
                    f"{a['add_on']}: {a['effect']}"
                    + (
                        f" Electronics limit {a['electronics_per_item_limit']}."
                        if "electronics_per_item_limit" in a
                        else ""
                    )
                    for a in self.plans["add_ons"]
                )
                return "\n".join(
                    [
                        self.plans_from.header(),
                        *lines,
                        f"The deductible applies to: {applies}.",
                        f"Add-ons: {add_ons}",
                    ]
                )
        known = ", ".join(entry["plan"] for entry in self.plans["plans"])
        return f"{self.plans_from.header()}\nNo plan {plan!r}. Plans: {known}"

    def get_claim_rules(self, rule: str) -> str:
        """Give one claims rule with its numbers and sections."""
        wanted = rule.strip().casefold().replace(" ", "_")
        for entry in self.rules["rules"]:
            if wanted in (entry["rule"], entry["name"].casefold().replace(" ", "_")):
                numbers = "; ".join(
                    f"{key}: {value}"
                    for key, value in entry.items()
                    if key not in {"rule", "name", "applies", "sections"}
                )
                return "\n".join(
                    [
                        self.rules_from.header(),
                        f"{entry['name']} ({numbers})",
                        " ".join(str(entry["applies"]).split()),
                        f"Sections: {', '.join(entry['sections'])}",
                    ]
                )
        known = ", ".join(entry["rule"] for entry in self.rules["rules"])
        return f"{self.rules_from.header()}\nNo rule {rule!r}. Rules: {known}"

    def search_reference_data(self, query: str) -> str:
        """Find outside facts such as events, places and product prices."""
        words = _words(query)
        hits: list[tuple[int, str]] = []
        for topic in self.reference["topics"]:
            for fact in topic["facts"]:
                text = " ".join(str(fact).split())
                score = _score(words, text)
                if score:
                    hits.append((score, f"[{topic['topic']}] {text}"))
        hits.sort(key=lambda hit: -hit[0])
        found = [text for _, text in hits[:SEARCH_LIMIT]]
        body = "\n".join(found) if found else "No reference data matches."
        return f"{self.reference_from.header()}\n{body}"

    def search_documents(self, query: str) -> str:
        """Find sections of the policy wording and claims manual."""
        words = _words(query)
        hits: list[tuple[int, str, Document, Section]] = []
        for key, document in self.documents.items():
            for section in document.sections:
                score = _score(words, f"{section.title} {section.text}") + 2 * _score(
                    words, section.title
                )
                if score:
                    hits.append((score, key, document, section))
        hits.sort(key=lambda hit: -hit[0])
        if not hits:
            return "No section matches. Try other words."
        return "\n".join(
            f"{document.provenance.header()} | {key} section {section.number}: "
            f"{section.title}"
            for _, key, document, section in hits[:SEARCH_LIMIT]
        )

    def read_section(self, source: str, section: str) -> str:
        """Read one numbered section of the policy wording or claims manual."""
        document = self.documents.get(source.strip().casefold().replace(" ", "_"))
        if document is None:
            return f"No document {source!r}. Documents: {', '.join(self.documents)}"
        number = section.strip().lstrip("§").rstrip(".")
        for candidate in document.sections:
            if candidate.number == number:
                return (
                    f"{document.provenance.header()}; version {document.version}\n"
                    f"{candidate.text}"
                )
        numbers = ", ".join(c.number for c in document.sections)
        return f"No section {section!r}. Sections: {numbers}"


def _words(query: str) -> list[str]:
    return [
        word
        for word in re.findall(r"[a-z0-9]+", query.casefold())
        if len(word) >= MIN_WORD
    ]


def _score(words: list[str], text: str) -> int:
    lowered = text.casefold()
    return sum(lowered.count(word) for word in words)


def build_server(
    port: int = 8006, stateless: bool = True, lambda_mode: bool = False
) -> FastMCP:
    """Build a server over the already parsed files."""
    library = LIBRARY
    security = (
        TransportSecuritySettings(enable_dns_rebinding_protection=False)
        if lambda_mode
        else None
    )
    server = FastMCP(
        "undercover-context",
        host="127.0.0.1",
        port=port,
        stateless_http=stateless,
        json_response=True,
        transport_security=security,
    )
    for function in (
        library.lookup_term,
        library.describe_fields,
        library.get_plan,
        library.get_claim_rules,
        library.search_reference_data,
        library.search_documents,
        library.read_section,
    ):
        server.tool()(function)
    return server


LIBRARY = Library()


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Answer one Lambda Function URL request with a fresh stateless server."""
    app = build_server(lambda_mode=True).streamable_http_app()
    return Mangum(app, lifespan="auto")(event, context)
