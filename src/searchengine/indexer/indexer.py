"""
Indexing engine for building and managing the inverted index.

Data layout:
    InvertedIndex.index: term -> {doc_id -> (frequency, positions)}

Using a dict keyed by doc_id (instead of a list of postings) guarantees one
posting per (term, document) pair, so document frequency is simply
``len(index[term])`` and TF lookup is O(1).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING, Any

from searchengine.config import IndexerConfig, config
from searchengine.utils.text_processor import TextProcessor

if TYPE_CHECKING:
    from searchengine.crawler.web_crawler import PageContent

logger = logging.getLogger(__name__)

# (doc_id, frequency, positions) — the public posting shape.
Posting = tuple[int, int, list[int]]


class InvertedIndex:
    """In-memory positional inverted index."""

    def __init__(self) -> None:
        """Initialize an empty index."""
        self._reset()

    def _reset(self) -> None:
        """Clear all postings and documents."""
        self.index: dict[str, dict[int, tuple[int, list[int]]]] = defaultdict(dict)
        self.documents: dict[int, dict[str, Any]] = {}  # doc_id -> metadata
        self.doc_lengths: dict[int, int] = {}  # doc_id -> number of indexed tokens

    @property
    def document_count(self) -> int:
        """Number of documents in the index (N in IDF formulas)."""
        return len(self.documents)

    def add_document(self, doc_id: int, doc_metadata: dict[str, Any]) -> None:
        """
        Add (or replace) document metadata.

        Args:
            doc_id: Document ID
            doc_metadata: Document metadata (url, title, ...)
        """
        self.documents[doc_id] = doc_metadata
        self.doc_lengths.setdefault(doc_id, 0)

    def remove_document(self, doc_id: int) -> None:
        """Remove a document and all of its postings (used when re-indexing)."""
        self.documents.pop(doc_id, None)
        self.doc_lengths.pop(doc_id, None)
        empty_terms = []
        for term, postings in self.index.items():
            if postings.pop(doc_id, None) is not None and not postings:
                empty_terms.append(term)
        for term in empty_terms:
            del self.index[term]

    def index_terms(self, doc_id: int, terms: list[str]) -> None:
        """
        Index a sequence of terms for a document.

        May be called several times for the same document (e.g. title, then
        headings, then body). Calls are merged into a single posting per
        term, and positions continue from where the previous call stopped so
        they stay unique and increasing.

        Args:
            doc_id: Document ID
            terms: Terms in document order
        """
        offset = self.doc_lengths.get(doc_id, 0)
        for position, term in enumerate(terms, start=offset):
            frequency, positions = self.index[term].get(doc_id, (0, []))
            positions.append(position)
            self.index[term][doc_id] = (frequency + 1, positions)
        self.doc_lengths[doc_id] = offset + len(terms)

    def get_postings(self, term: str) -> list[Posting]:
        """
        Get postings for a term.

        Args:
            term: Search term

        Returns:
            List of (doc_id, frequency, positions), one entry per document
        """
        postings = self.index.get(term)
        if not postings:
            return []
        return [(doc_id, freq, positions) for doc_id, (freq, positions) in postings.items()]

    def document_frequency(self, term: str) -> int:
        """Number of documents containing the term."""
        return len(self.index.get(term, {}))

    def term_frequency(self, term: str, doc_id: int) -> int:
        """Occurrences of the term in the document (0 if absent)."""
        posting = self.index.get(term, {}).get(doc_id)
        return posting[0] if posting else 0

    def save_to_json(self, path: str) -> None:
        """
        Save index to a JSON file.

        Args:
            path: File path
        """
        data = {
            "documents": self.documents,
            "doc_lengths": self.doc_lengths,
            "index": {term: self.get_postings(term) for term in self.index},
        }
        with open(path, "w") as f:
            json.dump(data, f)
        logger.info("Index saved to %s", path)

    def load_from_json(self, path: str) -> None:
        """
        Load index from a JSON file, replacing current contents.

        JSON object keys are always strings, so document IDs are converted
        back to int here.

        Args:
            path: File path
        """
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.error("Error loading index from %s: %s", path, e)
            return

        self._reset()
        self.documents = {int(k): v for k, v in data["documents"].items()}
        for term, postings in data["index"].items():
            for doc_id, freq, positions in postings:
                self.index[term][int(doc_id)] = (int(freq), list(positions))
        if "doc_lengths" in data:
            self.doc_lengths = {int(k): int(v) for k, v in data["doc_lengths"].items()}
        else:  # index files written before doc_lengths existed
            for postings_by_doc in self.index.values():
                for doc_id, (freq, _) in postings_by_doc.items():
                    self.doc_lengths[doc_id] = self.doc_lengths.get(doc_id, 0) + freq
        logger.info("Index loaded from %s", path)


class DatabaseManager:
    """Manages the SQLite database that stores crawled documents."""

    def __init__(self, db_path: str):
        """
        Initialize database manager and create the schema if needed.

        Args:
            db_path: Path to database file
        """
        self.db_path = db_path
        self.connection = sqlite3.connect(db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self._init_database()

    def _init_database(self) -> None:
        """Initialize database schema."""
        with self.connection:
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT UNIQUE NOT NULL,
                    title TEXT,
                    text TEXT,
                    headings TEXT,
                    description TEXT,
                    crawl_time TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT)"
            )
        logger.info("Database initialized at %s", self.db_path)

    def insert_document(
        self,
        url: str,
        title: str,
        text: str,
        headings: list[str],
        description: str,
        crawl_time: datetime,
    ) -> int:
        """
        Insert a document, or update it if the URL is already stored.

        The previous ``INSERT OR IGNORE`` returned a meaningless lastrowid
        for an existing URL, so re-crawled pages silently failed to index.

        Returns:
            The document's ID, or -1 on database error
        """
        try:
            with self.connection:
                row = self.connection.execute(
                    """
                    INSERT INTO documents (url, title, text, headings, description, crawl_time)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        title = excluded.title,
                        text = excluded.text,
                        headings = excluded.headings,
                        description = excluded.description,
                        crawl_time = excluded.crawl_time
                    RETURNING id
                    """,
                    (url, title, text, json.dumps(headings), description, crawl_time.isoformat()),
                ).fetchone()
            return int(row["id"])
        except sqlite3.Error as e:
            logger.error("Error inserting document %s: %s", url, e)
            return -1

    def get_document(self, doc_id: int) -> dict[str, Any]:
        """
        Get a document by ID.

        Returns:
            Document fields, or an empty dict if not found
        """
        row = self.connection.execute(
            "SELECT id, url, title, text, headings, description, crawl_time "
            "FROM documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        if row is None:
            return {}
        doc = dict(row)
        doc["headings"] = json.loads(doc["headings"] or "[]")
        return doc

    def close(self) -> None:
        """Close database connection."""
        self.connection.close()


class Indexer:
    """Main indexing engine: stores pages in SQLite and builds the inverted index."""

    def __init__(self, config_obj: IndexerConfig | None = None, db_path: str | None = None):
        """
        Initialize indexer.

        Args:
            config_obj: Indexer configuration (defaults to global config)
            db_path: SQLite path (defaults to the configured data directory)
        """
        self.config = config_obj or config.indexer
        self.text_processor = TextProcessor(
            remove_stopwords=self.config.remove_stopwords, language=self.config.language
        )
        self.inverted_index = InvertedIndex()
        self.db = DatabaseManager(db_path or str(config.get_full_db_path()))

    def index_page(self, page_content: PageContent) -> int | None:
        """
        Store and index a single page.

        Title and heading tokens are indexed ``int(boost)`` times, which
        multiplies their term frequency.

        Returns:
            The document ID, or None on failure
        """
        db_id = self.db.insert_document(
            page_content.url,
            page_content.title,
            page_content.text,
            page_content.headings,
            page_content.description,
            page_content.crawl_time,
        )
        if db_id <= 0:
            logger.warning("Failed to insert document: %s", page_content.url)
            return None

        index = self.inverted_index
        index.remove_document(db_id)  # no-op unless this URL was indexed before
        index.add_document(
            db_id,
            {
                "url": page_content.url,
                "title": page_content.title,
                "description": page_content.description,
                "crawl_time": page_content.crawl_time.isoformat(),
            },
        )

        title_tokens = self.text_processor.tokenize(page_content.title)
        for _ in range(int(self.config.index_title_boost)):
            index.index_terms(db_id, title_tokens)

        heading_tokens = self.text_processor.tokenize(" ".join(page_content.headings))
        for _ in range(int(self.config.index_heading_boost)):
            index.index_terms(db_id, heading_tokens)

        index.index_terms(db_id, self.text_processor.tokenize(page_content.text))
        logger.debug("Indexed document %d: %s", db_id, page_content.url)
        return db_id

    def index_pages(self, pages: list[PageContent]) -> int:
        """
        Index multiple pages.

        Returns:
            Number of successfully indexed pages
        """
        indexed_count = sum(1 for page in pages if self.index_page(page) is not None)
        logger.info("Indexed %d/%d pages", indexed_count, len(pages))
        return indexed_count

    def save_index(self) -> None:
        """Save index to disk."""
        self.inverted_index.save_to_json(str(config.get_full_index_path()))

    def load_index(self) -> None:
        """Load index from disk."""
        self.inverted_index.load_from_json(str(config.get_full_index_path()))

    def close(self) -> None:
        """Close indexer resources."""
        self.db.close()
