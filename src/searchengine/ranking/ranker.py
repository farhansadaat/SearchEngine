"""
Ranking and relevance scoring for search results.

TF-IDF (baseline):
    score(q, d) = sum over query terms t of  tf(t, d) * log(N / df(t))
    multiplied by ``boost_title`` when t appears in the document title.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from searchengine.config import RankingConfig
from searchengine.indexer.indexer import InvertedIndex

logger = logging.getLogger(__name__)


class TFIDFRanker:
    """TF-IDF ranking algorithm (manual implementation)."""

    def __init__(
        self, inverted_index: InvertedIndex, boost_title: float = 2.0, boost_heading: float = 1.5
    ):
        """
        Initialize TF-IDF ranker.

        The IDF cache assumes the index does not change after construction;
        build a new ranker after re-indexing.

        Args:
            inverted_index: InvertedIndex object
            boost_title: Multiplier when a query term appears in the title
            boost_heading: Reserved; heading boosting happens at index time
        """
        self.inverted_index = inverted_index
        self.boost_title = boost_title
        self.boost_heading = boost_heading
        self.idf_cache: dict[str, float] = {}

    def calculate_idf(self, term: str) -> float:
        """
        Calculate IDF = log(N / df). Returns 0.0 for unseen terms.

        Since df <= N this is never negative; a term that appears in every
        document gets IDF 0 and contributes nothing.
        """
        if term in self.idf_cache:
            return self.idf_cache[term]
        df = self.inverted_index.document_frequency(term)
        n_docs = self.inverted_index.document_count
        idf = math.log(n_docs / df) if df and n_docs else 0.0
        self.idf_cache[term] = idf
        return idf

    def calculate_tf(self, term: str, doc_id: int) -> float:
        """Raw term frequency of the term in the document."""
        return float(self.inverted_index.term_frequency(term, doc_id))

    def score_document(
        self, query_terms: list[str], doc_id: int, doc_metadata: dict[str, Any]
    ) -> float:
        """
        Score a document for a query.

        Args:
            query_terms: List of query terms
            doc_id: Document ID
            doc_metadata: Document metadata (used for the title boost)

        Returns:
            Relevance score
        """
        title = (doc_metadata.get("title") or "").lower()
        score = 0.0
        for term in query_terms:
            tfidf = self.calculate_tf(term, doc_id) * self.calculate_idf(term)
            if term.lower() in title:
                tfidf *= self.boost_title
            score += tfidf
        return score

    def rank_results(self, query_terms: list[str], doc_ids: list[int]) -> list[tuple[int, float]]:
        """
        Rank documents by relevance.

        Returns:
            (doc_id, score) pairs with score > 0, sorted by score descending
            (ties broken by doc_id for determinism)
        """
        scores = []
        for doc_id in doc_ids:
            doc_metadata = self.inverted_index.documents.get(doc_id, {})
            score = self.score_document(query_terms, doc_id, doc_metadata)
            if score > 0:
                scores.append((doc_id, score))
        scores.sort(key=lambda x: (-x[1], x[0]))
        return scores


class Ranker:
    """Main ranking engine: candidate generation + scoring + formatting."""

    SUPPORTED_ALGORITHMS = ("tfidf",)

    def __init__(self, inverted_index: InvertedIndex, config_obj: RankingConfig | None = None):
        """
        Initialize ranker.

        Args:
            inverted_index: InvertedIndex object
            config_obj: Ranking configuration (defaults to global config)

        Raises:
            ValueError: if the configured algorithm is not supported
        """
        from searchengine.config import config as default_config

        self.config = config_obj or default_config.ranking
        self.inverted_index = inverted_index
        if self.config.algorithm not in self.SUPPORTED_ALGORITHMS:
            raise ValueError(
                f"Unknown ranking algorithm {self.config.algorithm!r}; "
                f"supported: {self.SUPPORTED_ALGORITHMS}"
            )
        self.ranker = TFIDFRanker(
            inverted_index,
            boost_title=self.config.boost_title_matches,
            boost_heading=self.config.boost_heading_matches,
        )

    def rank(self, query_terms: list[str]) -> list[tuple[int, float]]:
        """
        Score every document that contains at least one query term.

        Returns:
            All (doc_id, score) pairs, best first
        """
        candidates: set[int] = set()
        for term in query_terms:
            candidates.update(self.inverted_index.index.get(term, {}).keys())
        if not candidates:
            return []
        return self.ranker.rank_results(query_terms, sorted(candidates))

    def format_results(self, ranked: list[tuple[int, float]]) -> list[dict[str, Any]]:
        """Attach URL/title/description metadata to (doc_id, score) pairs."""
        results = []
        for doc_id, score in ranked:
            meta = self.inverted_index.documents.get(doc_id, {})
            results.append(
                {
                    "doc_id": doc_id,
                    "url": meta.get("url", ""),
                    "title": meta.get("title", ""),
                    "description": meta.get("description", ""),
                    "score": score,
                }
            )
        return results

    def search(self, query_terms: list[str], max_results: int = 20) -> list[dict[str, Any]]:
        """
        Search for documents.

        Args:
            query_terms: List of (already tokenized) query terms
            max_results: Maximum number of results to return

        Returns:
            Ranked results with metadata
        """
        results = self.format_results(self.rank(query_terms)[:max_results])
        logger.info("Found %d results for query: %s", len(results), " ".join(query_terms))
        return results
