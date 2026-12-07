"""Targeted reads of policy wording and the claims manual."""

from fastapi import APIRouter, HTTPException

from backend.dependencies import SharedAccessDep
from backend.documents import KnowledgeSection, get_section, search_knowledge

router = APIRouter(prefix="/api/knowledge")


@router.get("/search", operation_id="search_knowledge")
def find_sections(query: str, _: SharedAccessDep) -> list[KnowledgeSection]:
    """Find policy wording or manual sections relevant to a query."""
    return search_knowledge(query)


@router.get("/{source}/{section_id}", operation_id="get_knowledge_section")
def read_section(source: str, section_id: str, _: SharedAccessDep) -> KnowledgeSection:
    """Read one policy wording or manual section."""
    try:
        section = get_section(source, section_id)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    if section is None:
        raise HTTPException(404, f"Knowledge section {section_id} not found")
    return section
