# Learning Notes

Plain-language notes on every concept in this project, plus interview
questions with answers. Sections are added as each milestone is built.

Contents:
1. Inverted index and TF-IDF (M0)
2. The bugs found in the original code, and what they teach (M0)
3. Async crawling (M0)
4. Testing strategy (M0)
5. BM25 vs. TF-IDF (M2)
6. Chunking (M2)
7. Embeddings and vector search (M3)
8. Reciprocal Rank Fusion and re-ranking (M4)
9. Evaluation: nDCG, MRR, Recall@k (M5)
10. RAG, citations and hallucination (M6–M7)

---

## 1. Inverted index and TF-IDF

**Inverted index.** A book's index maps a word to the pages it appears on. An
inverted index does the same for documents:

```
"neural" -> {doc 3: (tf=4, positions=[10, 57, 90, 133]), doc 8: (tf=1, positions=[2])}
```

To answer a query you only look at the documents in the postings lists of the
query terms, instead of scanning every document. The positions are what make
phrase queries ("neural network" as adjacent words) possible.

In this project the postings for a term are a dict keyed by `doc_id`. That
guarantees **one posting per (term, document)**, so:
- document frequency `df(t)` = `len(index[t])`
- term frequency lookup is O(1)

**TF-IDF.** The score of a document for a query is a sum over query terms:

    score(q, d) = Σ_t  tf(t, d) · log(N / df(t))

- `tf(t, d)`: how often the term occurs in the document. More occurrences
  suggest the document is more about the term.
- `idf(t) = log(N / df(t))`: rare terms are more informative. "the" appears
  everywhere, so it tells you nothing; "backpropagation" is very specific.
- `N` is the number of documents.

**Weaknesses of plain TF-IDF** (and the reasons BM25 exists, see section 5):
1. **TF grows without bound.** A page that says "python" 200 times scores 100x a
   page that says it twice, although it isn't 100x more relevant.
2. **No length normalization.** Long pages contain more of every word, so they
   win too often.
3. **A term in every document gets IDF = log(1) = 0.** It contributes nothing,
   even though it matched. We hit this in tests: in a tiny corpus where every
   doc contains "learning", TF-IDF scores every doc 0 and returns no results.

**Field boosting.** Words in a page's title are a strong signal. Here title
tokens are indexed twice (`index_title_boost = 2`), which doubles their TF, and
the ranker multiplies a term's score by `boost_title` when it is in the title.

## 2. Bugs found in the original code (good interview stories)

Each was reproduced on the original code, then fixed with a regression test.

| Bug | Symptom | Root cause | Fix |
|---|---|---|---|
| Tests never ran | `ModuleNotFoundError` at collection, 0 tests run | Files uploaded flat; imports expected packages | `src/` package layout + `pyproject.toml` |
| Negative IDF | 2 docs titled "python": 6 postings, IDF = log(2/6) = -1.10, search returned nothing | Title boost called `index_terms` repeatedly, each call appending a *new* posting for the same doc, so df > N | Postings keyed by doc_id; repeated calls merge |
| Results lost titles after restart | Empty title/URL for every result | JSON object keys are always strings; `documents.get(3)` misses `"3"` | Convert keys back to int when loading |
| Hyphenated terms unsearchable | "state-of-the-art" never indexed | `word_tokenize` kept it as one token; an alphanumeric filter then dropped it | Regex tokenizer that splits on non-alphanumerics |
| "Concurrent" crawler ran 1 request at a time | Max in-flight requests = 1 with 4 workers | Workers looped `while queue:` and exited when the queue was empty, which it is while the seed page is being fetched | `asyncio.Queue` + `queue.join()` |
| `max_depth` ignored | Crawled depth-2 pages with `max_depth=1` | Config value never read | Track depth per queued URL |
| Wrong `total_results` | Reported the page size, not the match count | `len(results[:limit+offset])` | Count all ranked matches |
| TLS disabled | `ssl=False` on every request | | Verify with certifi CA bundle |

**Interview takeaway:** "I wrote a failing test that reproduces the bug before
fixing it." The test proves the bug existed and stops it from coming back.

## 3. Async crawling

Crawling is **I/O-bound**: almost all the time is spent waiting for the network.
`asyncio` lets one thread keep many requests in flight. While one coroutine
awaits a response, others run.

The pattern used is a **worker pool over a queue**:
- `asyncio.Queue` holds `(url, depth)` items (the "frontier").
- N worker tasks loop forever: `get()` → fetch → enqueue new links → `task_done()`.
- `await queue.join()` returns when every item that was ever put has been
  marked done. Then the workers are cancelled.

Why not `while queue: ...`? Because "the queue is empty right now" does not
mean "the crawl is finished". Another worker may be about to add 50 links.
`join()` tracks unfinished *work*, not queue length.

Politeness: obey robots.txt (stdlib `RobotFileParser`), set a User-Agent, wait
`request_delay` between requests per worker, and limit connections per host.

## 4. Testing strategy

- **Unit tests** for pure logic (tokenizer, index, TF-IDF).
- **Crawler tests against a real local HTTP server** (`aiohttp.test_utils.TestServer`),
  so they exercise real HTTP, robots.txt and concurrency without the internet.
- **API tests** with FastAPI's `TestClient` and an **injected** service built on a
  small in-memory index (dependency injection via `create_app(service)`).
- CI runs Ruff (lint + format), mypy (all functions must be typed) and pytest
  on Python 3.11 and 3.12.

---

## Interview questions

**Q: What is an inverted index and why is it fast?**
A map from each term to the documents containing it. A query touches only the
postings lists of its terms, so the cost depends on how many documents match,
not on the corpus size.

**Q: Why use log in IDF?**
It dampens the effect. A term in 1 of 1,000,000 documents shouldn't be a
million times more important than a term in every document; log makes the
weight grow slowly with rarity.

**Q: What does it mean if IDF comes out negative?**
That df > N, which is impossible if df is counted correctly. Here it
revealed duplicate postings for the same document.

**Q: Why is the crawler async instead of multithreaded?**
The work is I/O-bound. Coroutines are cheaper than threads, and asyncio avoids
the locking that shared state (visited set, frontier) would need across threads.
CPU-heavy parsing would be the case for processes or threads.

**Q: How do you know when an async crawl is finished?**
When no URL is queued *and* no worker is processing one. `asyncio.Queue.join()`
tracks exactly that via `task_done()`.

**Q: How did you test the API without a real index?**
The app is built by a factory that takes a `SearchService`. Tests pass a service
built over a few in-memory pages, so they are fast and deterministic.
