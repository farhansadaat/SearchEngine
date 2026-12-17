"""Crawler tests against a real local HTTP server (no network access needed)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from aiohttp import web
from aiohttp.test_utils import TestServer

from searchengine.config import CrawlerConfig
from searchengine.crawler.web_crawler import WebCrawler


@dataclass
class SiteStats:
    in_flight: int = 0
    max_in_flight: int = 0
    hits: list[str] = field(default_factory=list)


def _make_site(stats: SiteStats) -> web.Application:
    async def handler(request: web.Request) -> web.Response:
        path = request.path
        if path == "/robots.txt":
            return web.Response(text="User-agent: *\nDisallow: /private\n")
        stats.hits.append(path)
        stats.in_flight += 1
        stats.max_in_flight = max(stats.max_in_flight, stats.in_flight)
        await asyncio.sleep(0.05)
        stats.in_flight -= 1
        links = {
            "/": ["/a", "/b", "/c", "/d", "/private/secret"],
            "/a": ["/a/deep"],
        }.get(path, [])
        body = "".join(f'<a href="{link}">{link}</a>' for link in links)
        return web.Response(
            text=f"<html><head><title>{path}</title></head><body>{body}</body></html>",
            content_type="text/html",
        )

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    return app


def _crawl(**overrides: object) -> tuple[list[str], SiteStats]:
    stats = SiteStats()

    async def run() -> list[str]:
        server = TestServer(_make_site(stats))
        await server.start_server()
        try:
            cfg = CrawlerConfig(
                seed_urls=[str(server.make_url("/"))],
                max_workers=4,
                request_delay=0.0,
                retry_attempts=0,
                **overrides,  # type: ignore[arg-type]
            )
            pages = await WebCrawler(cfg).crawl()
            return sorted(p.title for p in pages)
        finally:
            await server.close()

    return asyncio.run(run()), stats


def test_crawl_respects_robots_txt_and_depth() -> None:
    titles, stats = _crawl(max_depth=1)
    assert titles == ["/", "/a", "/b", "/c", "/d"]
    assert "/private/secret" not in stats.hits  # disallowed by robots.txt
    assert "/a/deep" not in stats.hits  # depth 2 > max_depth 1


def test_crawl_follows_links_up_to_max_depth() -> None:
    titles, _ = _crawl(max_depth=2)
    assert "/a/deep" in titles


def test_crawl_stops_at_max_pages() -> None:
    titles, _ = _crawl(max_pages=3)
    assert len(titles) == 3


def test_workers_fetch_concurrently() -> None:
    # The original crawler's workers exited as soon as the queue was empty,
    # which it is while the seed page is being fetched, so only one worker
    # ever ran and max concurrency was 1.
    _, stats = _crawl(max_depth=1)
    assert stats.max_in_flight > 1
