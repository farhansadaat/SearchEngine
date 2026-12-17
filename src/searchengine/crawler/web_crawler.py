"""
Asynchronous web crawler for discovering and fetching web pages.

Design: a breadth-first crawl over an ``asyncio.Queue`` of (url, depth)
items consumed by ``max_workers`` worker tasks. ``queue.join()`` waits until
every queued URL has been processed, so workers never exit just because the
queue is momentarily empty while another worker is still fetching.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
from datetime import datetime, timedelta
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import aiohttp
import certifi

from searchengine.config import CrawlerConfig, config
from searchengine.utils.text_processor import HTMLProcessor, URLProcessor

logger = logging.getLogger(__name__)


class RobotsTxtParser:
    """robots.txt checker backed by the stdlib parser, cached per host for 24h."""

    def __init__(self) -> None:
        self.cache: dict[str, RobotFileParser] = {}
        self.cache_expiry: dict[str, datetime] = {}

    async def can_fetch(self, url: str, user_agent: str, session: aiohttp.ClientSession) -> bool:
        """
        Check if URL can be fetched according to robots.txt.

        Unreachable or missing robots.txt files allow everything (the
        common convention); a 401/403 on robots.txt disallows everything.
        """
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self.cache or datetime.now() >= self.cache_expiry[origin]:
            self.cache[origin] = await self._fetch(origin, session)
            self.cache_expiry[origin] = datetime.now() + timedelta(hours=24)
        return self.cache[origin].can_fetch(user_agent, url)

    @staticmethod
    async def _fetch(origin: str, session: aiohttp.ClientSession) -> RobotFileParser:
        # parse() also marks the parser as "read"; an unread parser denies all.
        parser = RobotFileParser()
        try:
            async with session.get(
                f"{origin}/robots.txt", timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                if resp.status in (401, 403):
                    parser.parse(["User-agent: *", "Disallow: /"])
                elif resp.status == 200:
                    parser.parse((await resp.text()).splitlines())
                else:
                    parser.parse([])  # no robots.txt: everything allowed
        except (TimeoutError, aiohttp.ClientError) as e:
            logger.debug("Could not fetch robots.txt for %s: %s", origin, e)
            parser.parse([])
        return parser


class PageContent:
    """A crawled page with its extracted fields (HTML is parsed once)."""

    def __init__(self, url: str, html: str, status_code: int = 200):
        """
        Initialize page content.

        Args:
            url: Page URL
            html: HTML content
            status_code: HTTP status code
        """
        parsed = HTMLProcessor.parse(html, url)
        self.url = url
        self.html = html
        self.status_code = status_code
        self.title = parsed.title
        self.text = parsed.text
        self.headings = parsed.headings
        self.description = parsed.description
        self.links = parsed.links
        self.crawl_time = datetime.now()


class WebCrawler:
    """Asynchronous breadth-first web crawler."""

    def __init__(self, config_obj: CrawlerConfig | None = None):
        """
        Initialize web crawler.

        Args:
            config_obj: Crawler configuration (defaults to global config)
        """
        self.config = config_obj or config.crawler
        self.visited_urls: set[str] = set()
        self.crawled_pages: list[PageContent] = []
        self.robots_parser = RobotsTxtParser()
        self.session: aiohttp.ClientSession | None = None
        self._queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        self._reserved = 0  # pages claimed by workers, so we never exceed max_pages
        self._url_patterns = [re.compile(p) for p in self.config.allowed_url_patterns]

    def _is_allowed(self, url: str) -> bool:
        """Apply the optional allow-list of URL regexes (empty list allows all)."""
        return not self._url_patterns or any(p.search(url) for p in self._url_patterns)

    async def fetch_page(self, url: str) -> PageContent | None:
        """
        Fetch a single HTML page, retrying with exponential backoff.

        Returns:
            PageContent if successful, None otherwise
        """
        if not self.session:
            return None
        headers = {"User-Agent": self.config.user_agent}
        for attempt in range(self.config.retry_attempts + 1):
            try:
                async with self.session.get(
                    url, timeout=aiohttp.ClientTimeout(total=self.config.timeout), headers=headers
                ) as resp:
                    if resp.status != 200:
                        logger.warning("Failed to fetch %s: status %d", url, resp.status)
                        return None
                    if "html" not in resp.headers.get("Content-Type", "text/html"):
                        logger.debug("Skipping non-HTML %s", url)
                        return None
                    html = await resp.text()
                    logger.info("Fetched %s", url)
                    return PageContent(url, html, resp.status)
            except (TimeoutError, aiohttp.ClientError) as e:
                logger.warning("Error fetching %s (attempt %d): %s", url, attempt + 1, e)
                if attempt < self.config.retry_attempts:
                    await asyncio.sleep(self.config.retry_backoff**attempt)
        return None

    def _enqueue(self, url: str, depth: int) -> None:
        url = URLProcessor.normalize_url(url)
        if url in self.visited_urls or not self._is_allowed(url):
            return
        self.visited_urls.add(url)
        self._queue.put_nowait((url, depth))

    async def _process(self, url: str, depth: int) -> None:
        if self._reserved >= self.config.max_pages:
            return
        if (
            self.config.respect_robots_txt
            and self.session is not None
            and not await self.robots_parser.can_fetch(url, self.config.user_agent, self.session)
        ):
            logger.info("Skipped %s (robots.txt)", url)
            return
        self._reserved += 1
        page = await self.fetch_page(url)
        if page is None:
            self._reserved -= 1  # failed fetches don't count toward max_pages
            return
        self.crawled_pages.append(page)
        if depth < self.config.max_depth:
            for link in page.links:
                if URLProcessor.should_follow_link(url, link, self.config.follow_external_links):
                    self._enqueue(link, depth + 1)

    async def crawl_worker(self) -> None:
        """Worker coroutine: process queue items until cancelled."""
        while True:
            url, depth = await self._queue.get()
            try:
                await self._process(url, depth)
            except Exception:  # one bad page must not kill the worker
                logger.exception("Unexpected error processing %s", url)
            finally:
                self._queue.task_done()
            await asyncio.sleep(self.config.request_delay)

    async def crawl(self) -> list[PageContent]:
        """
        Crawl from the seed URLs until the frontier is exhausted or
        ``max_pages`` pages have been fetched.

        Returns:
            List of crawled pages
        """
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(limit=self.config.max_workers, ssl=ssl_context)
        async with aiohttp.ClientSession(connector=connector) as session:
            self.session = session
            for seed in self.config.seed_urls:
                self._enqueue(seed, 0)
            workers = [
                asyncio.create_task(self.crawl_worker()) for _ in range(self.config.max_workers)
            ]
            await self._queue.join()
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            self.session = None

        logger.info("Crawling completed. Total pages: %d", len(self.crawled_pages))
        return self.crawled_pages
