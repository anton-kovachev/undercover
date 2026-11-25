"""Tests for targeted policy wording and manual retrieval."""

from fastapi.testclient import TestClient


def test_search_finds_the_manual_wild_animals_section(client: TestClient) -> None:
    """Manual-only terms return a focused section rather than the whole document."""
    response = client.get("/api/knowledge/search", params={"query": "wild animals"})

    assert response.status_code == 200
    results = response.json()
    assert any(
        result["source"] == "manual" and "Wild animals" in result["text"]
        for result in results
    )


def test_one_knowledge_section_can_be_read(client: TestClient) -> None:
    """Section identifiers provide stable, focused evidence reads."""
    results = client.get(
        "/api/knowledge/search", params={"query": "wild animals"}
    ).json()
    manual = next(result for result in results if result["source"] == "manual")

    response = client.get(f"/api/knowledge/{manual['source']}/{manual['section_id']}")
    assert response.status_code == 200
    assert "Wild animals" in response.json()["text"]


def test_unknown_knowledge_source_or_section_is_not_found(client: TestClient) -> None:
    """Unknown source identifiers never fall back to another document."""
    assert client.get("/api/knowledge/unknown/section").status_code == 404
    assert client.get("/api/knowledge/manual/missing").status_code == 404
