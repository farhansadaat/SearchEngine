"""Regression tests for inverted-index and TF-IDF correctness bugs."""

from __future__ import annotations

from pathlib import Path

import pytest

from searchengine.config import IndexerConfig, RankingConfig
from searchengine.crawler.web_crawler import PageContent
from searchengine.indexer.indexer import Indexer, InvertedIndex
from searchengine.ranking.ranker import Ranker, TFIDFRanker


def _page(url: str, title: str, body: str) -> PageContent:
    return PageContent(url, f"<html><head><title>{title}</title></head><body>{body}</body></html>")


@pytest.fixture
def indexer(tmp_path: Path) -> Indexer:
    return Indexer(IndexerConfig(), db_path=str(tmp_path / "test.db"))


def test_title_boost_merges_into_one_posting_per_document(indexer: Indexer) -> None:
    indexer.index_pages([_page("https://a.org/1", "Python", "python is a language")])
    postings = indexer.inverted_index.get_postings("python")
    # Before the fix the title was indexed as separate postings, so the same
    # document appeared several times and df was inflated.
    assert len(postings) == 1
    _, freq, positions = postings[0]
    assert freq == 2 + 1  # title boost 2 x 1 title occurrence + 1 body occurrence
    assert positions == sorted(set(positions)), "positions must be unique and increasing"


def test_idf_is_never_negative(indexer: Indexer) -> None:
    indexer.index_pages(
        [
            _page("https://a.org/1", "Python", "python"),
            _page("https://a.org/2", "Python", "python"),
        ]
    )
    # df was 2 docs x 3 postings = 6 > N = 2, giving log(2/6) < 0.
    assert TFIDFRanker(indexer.inverted_index).calculate_idf("python") >= 0.0


def test_json_round_trip_keeps_integer_doc_ids(tmp_path: Path, indexer: Indexer) -> None:
    indexer.index_pages(
        [
            _page("https://a.org/1", "Neural networks", "deep learning"),
            _page("https://a.org/2", "Databases", "sql storage"),
        ]
    )
    path = tmp_path / "index.json"
    indexer.inverted_index.save_to_json(str(path))

    loaded = InvertedIndex()
    loaded.load_from_json(str(path))
    results = Ranker(loaded, RankingConfig()).search(["learning"])
    # JSON object keys are strings; documents.get(int_id) used to miss, so
    # every result came back with an empty title and URL.
    assert results[0]["title"] == "Neural networks"
    assert results[0]["url"] == "https://a.org/1"


def test_reindexing_same_url_replaces_previous_version(indexer: Indexer) -> None:
    assert indexer.index_pages([_page("https://a.org/1", "Old", "alpha")]) == 1
    assert indexer.index_pages([_page("https://a.org/1", "New", "beta")]) == 1
    index = indexer.inverted_index
    assert index.document_count == 1
    assert index.get_postings("alpha") == []
    assert len(index.get_postings("beta")) == 1


def test_document_lengths_are_tracked(indexer: Indexer) -> None:
    indexer.index_pages([_page("https://a.org/1", "One", "two three")])
    (doc_id,) = indexer.inverted_index.documents
    # title "one" x2 boost + body "two three"
    assert indexer.inverted_index.doc_lengths[doc_id] == 4


def test_ranker_rejects_unknown_algorithm() -> None:
    with pytest.raises(ValueError):
        Ranker(InvertedIndex(), RankingConfig(algorithm="nope"))


def test_rank_returns_all_matches_for_pagination(indexer: Indexer) -> None:
    # log(N/df) is 0 when a term is in every document, so include one
    # document without the term.
    pages = [_page(f"https://a.org/{i}", f"Doc {i}", "shared term") for i in range(5)]
    pages.append(_page("https://a.org/other", "Other", "unrelated"))
    indexer.index_pages(pages)
    ranker = Ranker(indexer.inverted_index, RankingConfig())
    assert len(ranker.rank(["shared"])) == 5
    assert len(ranker.search(["shared"], max_results=2)) == 2
