# Search Engine

A web search engine built from scratch in Python: an async crawler, a positional
inverted index, TF-IDF ranking and a FastAPI service.

> **Status:** being upgraded into a hybrid (lexical + embedding) search and RAG
> system on the `feature/hybrid-rag` branch. This README covers what exists
> today; the evaluation results, architecture diagram and design write-up are
> added as each milestone lands. Learning notes: [docs/LEARNING_NOTES.md](docs/LEARNING_NOTES.md).

## Components

| Module | Responsibility |
|---|---|
| `searchengine.crawler.web_crawler` | Breadth-first async crawler (`asyncio.Queue` + N workers), robots.txt, depth/page limits, retries with backoff |
| `searchengine.utils.text_processor` | Single-pass HTML extraction (title, body text, headings, links); regex tokenizer + English stopwords |
| `searchengine.indexer.indexer` | Positional inverted index (`term -> {doc_id -> (tf, positions)}`), JSON persistence; documents stored in SQLite |
| `searchengine.ranking.ranker` | TF-IDF scoring with a title boost |
| `searchengine.ranking.snippets` | Best-matching-sentence snippets |
| `searchengine.api.server` | FastAPI app factory: `/search`, `/health`, `/stats` |

## Running

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

pytest -q                      # tests (no network needed)
ruff check src tests && mypy   # lint + type check (same as CI)

python -m searchengine.quickstart                 # crawl + index + example queries
uvicorn searchengine.api.server:app --reload      # API at http://localhost:8000/docs
```

All runtime state goes to `./data` (override with `SEARCH_ENGINE_DATA_DIR`).

## API

| Endpoint | Description |
|---|---|
| `GET /search?q=...&limit=20&offset=0` | Ranked results with snippets. `q` 1–200 chars, `limit` 1–100, `offset` ≥ 0; `total_results` counts all matches |
| `GET /health` | `healthy`, or `degraded` when the index is empty |
| `GET /stats` | Document and vocabulary counts |
