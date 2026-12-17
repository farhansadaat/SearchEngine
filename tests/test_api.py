"""Endpoint tests using an injected in-memory search service."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from searchengine.api.server import SearchService, create_app
from searchengine.config import IndexerConfig
from searchengine.crawler.web_crawler import PageContent
from searchengine.indexer.indexer import Indexer


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    indexer = Indexer(IndexerConfig(), db_path=str(tmp_path / "api.db"))
    pages = [
        PageContent(
            f"https://ex.org/{i}",
            f"<html><head><title>Page {i}</title></head>"
            f"<body><p>Neural networks learn representations. Item {i}.</p></body></html>",
        )
        for i in range(5)
    ]
    pages.append(PageContent("https://ex.org/db", "<title>DB</title><body>SQL databases.</body>"))
    indexer.index_pages(pages)
    with TestClient(create_app(SearchService(indexer))) as c:
        yield c
    indexer.close()


def test_health_reports_index_size(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "healthy"
    assert body["indexed_documents"] == 6


def test_root_is_ok(client: TestClient) -> None:
    assert client.get("/").json()["status"] == "ok"


def test_search_returns_snippets(client: TestClient) -> None:
    body = client.get("/search", params={"q": "neural"}).json()
    assert body["total_results"] == 5
    first = body["results"][0]
    assert first["url"].startswith("https://ex.org/")
    assert "Neural networks" in first["snippet"]


def test_pagination_total_counts_all_matches(client: TestClient) -> None:
    page1 = client.get("/search", params={"q": "neural", "limit": 2}).json()
    page3 = client.get("/search", params={"q": "neural", "limit": 2, "offset": 4}).json()
    # total_results used to be the size of results[:limit + offset].
    assert page1["total_results"] == 5
    assert len(page1["results"]) == 2
    assert len(page3["results"]) == 1
    assert {r["url"] for r in page1["results"]}.isdisjoint({r["url"] for r in page3["results"]})


def test_stopword_only_query_returns_empty(client: TestClient) -> None:
    body = client.get("/search", params={"q": "the and of"}).json()
    assert body["results"] == [] and body["total_results"] == 0


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": ""},
        {"q": "x" * 201},
        {"q": "a", "limit": 0},
        {"q": "a", "limit": 101},
        {"q": "a", "offset": -1},
    ],
)
def test_validation_errors(client: TestClient, params: dict[str, object]) -> None:
    assert client.get("/search", params=params).status_code == 422
