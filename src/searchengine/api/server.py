"""
FastAPI web server for the search engine.

``create_app(service)`` builds the app around a ``SearchService``. Tests
inject a service built on a small in-memory index; the module-level ``app``
(used by ``uvicorn searchengine.api.server:app``) builds its service from the
configured data directory at startup.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from searchengine import __version__
from searchengine.config import config
from searchengine.indexer.indexer import Indexer
from searchengine.ranking.ranker import Ranker
from searchengine.ranking.snippets import SnippetGenerator
from searchengine.utils.text_processor import TextProcessor

logger = logging.getLogger(__name__)


class SearchResult(BaseModel):
    """Search result model."""

    title: str
    url: str
    snippet: str
    score: float


class SearchResponse(BaseModel):
    """Search response model."""

    query: str
    results: list[SearchResult]
    total_results: int
    execution_time: float


class SearchService:
    """Query processing, ranking, pagination and snippets, independent of HTTP."""

    def __init__(self, indexer: Indexer):
        """
        Args:
            indexer: Indexer whose inverted index is loaded and whose DB
                holds the document text used for snippets
        """
        self.indexer = indexer
        self.text_processor = TextProcessor()
        self.snippet_generator = SnippetGenerator()
        self.ranker = Ranker(indexer.inverted_index)

    def search(self, q: str, limit: int, offset: int) -> SearchResponse:
        """Run a query and return one page of results."""
        start = time.perf_counter()
        query_terms = self.text_processor.tokenize(q)
        ranked = self.ranker.rank(query_terms) if query_terms else []
        page = self.ranker.format_results(ranked[offset : offset + limit])

        results = []
        for result in page:
            doc = self.indexer.db.get_document(result["doc_id"])
            snippet = self.snippet_generator.generate_snippet(doc.get("text", ""), query_terms)
            results.append(
                SearchResult(
                    title=result["title"], url=result["url"], snippet=snippet, score=result["score"]
                )
            )
        return SearchResponse(
            query=q,
            results=results,
            total_results=len(ranked),  # all matches, not just this page
            execution_time=time.perf_counter() - start,
        )

    @classmethod
    def from_config(cls) -> SearchService:
        """Build a service from the index and database in the data directory."""
        indexer = Indexer()
        indexer.load_index()
        return cls(indexer)


def create_app(service: SearchService | None = None) -> FastAPI:
    """
    Create the FastAPI application.

    Args:
        service: Search service to use; built from config at startup if None
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if getattr(app.state, "service", None) is None:
            app.state.service = SearchService.from_config()
        yield

    app = FastAPI(
        title="Search Engine API",
        description="Lexical, dense and hybrid web search with a RAG answer endpoint",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.service = service

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"error": "Internal server error"})

    def get_service(request: Request) -> SearchService:
        svc: SearchService = request.app.state.service
        return svc

    @app.get("/", tags=["health"])
    async def root() -> dict[str, str]:
        """Liveness check."""
        return {"status": "ok", "message": "Search Engine API is running", "version": __version__}

    @app.get("/search", response_model=SearchResponse, tags=["search"])
    def search(
        request: Request,
        q: str = Query(..., min_length=1, max_length=200, description="Search query"),
        limit: int = Query(20, ge=1, le=100, description="Results per page"),
        offset: int = Query(0, ge=0, description="Number of results to skip"),
    ) -> SearchResponse:
        """Search for documents (synchronous def: FastAPI runs it in a threadpool)."""
        return get_service(request).search(q, limit, offset)

    @app.get("/stats", tags=["stats"])
    async def stats(request: Request) -> dict[str, int]:
        """Index statistics."""
        index = get_service(request).indexer.inverted_index
        return {
            "total_documents": index.document_count,
            "index_size": len(index.index),
            "max_results_per_query": config.api.max_results,
        }

    @app.get("/health", tags=["health"])
    async def health(request: Request) -> dict[str, object]:
        """Readiness check with index status."""
        index = get_service(request).indexer.inverted_index
        return {
            "status": "healthy" if index.document_count > 0 else "degraded",
            "indexed_documents": index.document_count,
            "terms_indexed": len(index.index),
        }

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.api.host, port=config.api.port)
