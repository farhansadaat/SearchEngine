"""
Utility functions for text processing and HTML handling.

Tokenization is deliberately simple and deterministic: lowercase, split on
anything that is not a letter or digit, drop stopwords. The same function is
used at index time and query time, which is the property that actually
matters for lexical retrieval.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

# NLTK's English stopword list, bundled so tokenization needs no runtime
# download. Contractions are omitted because the tokenizer splits on
# apostrophes ("don't" -> "don", "t"), and both halves are listed here.
ENGLISH_STOPWORDS: frozenset[str] = frozenset(
    """
    i me my myself we our ours ourselves you your yours yourself yourselves he
    him his himself she her hers herself it its itself they them their theirs
    themselves what which who whom this that these those am is are was were be
    been being have has had having do does did doing a an the and but if or
    because as until while of at by for with about against between into through
    during before after above below to from up down in out on off over under
    again further then once here there when where why how all any both each few
    more most other some such no nor not only own same so than too very s t can
    will just don should now d ll m o re ve y ain aren couldn didn doesn hadn
    hasn haven isn ma mightn mustn needn shan shouldn wasn weren won wouldn
    """.split()
)

# A token is a maximal run of Unicode letters/digits (underscore excluded).
_TOKEN_RE = re.compile(r"[^\W_]+")
_WHITESPACE_RE = re.compile(r"\s+")


class TextProcessor:
    """Handles text processing tasks."""

    def __init__(self, remove_stopwords: bool = True, language: str = "english"):
        """
        Initialize text processor.

        Args:
            remove_stopwords: Whether to remove stopwords
            language: Language for stopwords (only "english" is bundled)
        """
        if remove_stopwords and language != "english":
            raise ValueError(f"No stopword list bundled for language: {language!r}")
        self.remove_stopwords = remove_stopwords
        self.language = language
        self.stopwords_set: frozenset[str] = (
            ENGLISH_STOPWORDS if remove_stopwords else frozenset()
        )

    def tokenize(self, text: str) -> list[str]:
        """
        Tokenize text into lowercase alphanumeric words.

        Hyphenated or dotted terms are split into their parts
        ("state-of-the-art" -> "state", "art" after stopword removal).

        Args:
            text: Text to tokenize

        Returns:
            List of tokens in document order
        """
        tokens = _TOKEN_RE.findall(text.lower())
        if self.remove_stopwords:
            tokens = [t for t in tokens if t not in self.stopwords_set]
        return tokens

    def clean_text(self, text: str) -> str:
        """
        Clean text by collapsing runs of whitespace.

        Args:
            text: Text to clean

        Returns:
            Cleaned text
        """
        return _WHITESPACE_RE.sub(" ", text).strip()


@dataclass
class ParsedHTML:
    """Everything the crawler needs from one HTML page, from a single parse."""

    title: str = ""
    text: str = ""
    headings: list[str] = field(default_factory=list)
    description: str = ""
    links: list[str] = field(default_factory=list)


class HTMLProcessor:
    """Handles HTML parsing and content extraction."""

    _NON_CONTENT_TAGS = ("script", "style", "noscript", "template")

    @staticmethod
    def parse(html: str, base_url: str = "") -> ParsedHTML:
        """
        Parse HTML once and extract title, text, headings, description, links.

        Args:
            html: HTML content
            base_url: Base URL for resolving relative links (links are
                skipped when empty)

        Returns:
            ParsedHTML with all extracted fields
        """
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return ParsedHTML()

        result = ParsedHTML()

        title_tag = soup.find("title")
        if title_tag:
            result.title = title_tag.get_text().strip()

        meta = soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            result.description = str(meta["content"])

        for heading in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
            heading_text = heading.get_text().strip()
            if heading_text:
                result.headings.append(heading_text)

        if base_url:
            links: set[str] = set()
            for anchor in soup.find_all("a", href=True):
                absolute_url = urljoin(base_url, str(anchor["href"])).split("#")[0]
                if absolute_url.startswith("http"):
                    links.add(absolute_url)
            result.links = sorted(links)

        for tag in soup(HTMLProcessor._NON_CONTENT_TAGS):
            tag.decompose()
        # Body only: <title> lives in <head> and is indexed separately with a
        # boost, so including it here would count it one extra time.
        content_root = soup.body or soup
        # A separator keeps "<p>foo</p><p>bar</p>" from merging into "foobar".
        result.text = _WHITESPACE_RE.sub(" ", content_root.get_text(separator=" ")).strip()
        return result

    @staticmethod
    def extract_text(html: str) -> str:
        """Extract visible plain text from HTML."""
        return HTMLProcessor.parse(html).text

    @staticmethod
    def extract_title(html: str) -> str:
        """Extract the <title> from HTML."""
        return HTMLProcessor.parse(html).title

    @staticmethod
    def extract_headings(html: str) -> list[str]:
        """Extract all h1-h6 headings from HTML."""
        return HTMLProcessor.parse(html).headings

    @staticmethod
    def extract_description(html: str) -> str:
        """Extract the meta description from HTML."""
        return HTMLProcessor.parse(html).description

    @staticmethod
    def extract_links(html: str, base_url: str) -> list[str]:
        """Extract absolute http(s) links (fragments removed, deduplicated)."""
        return HTMLProcessor.parse(html, base_url).links


class URLProcessor:
    """Handles URL processing and validation."""

    SKIP_EXTENSIONS = (".pdf", ".zip", ".exe", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".mp4")

    @staticmethod
    def is_valid_url(url: str) -> bool:
        """Return True if the string has a scheme and a network location."""
        try:
            result = urlparse(url)
            return bool(result.scheme and result.netloc)
        except Exception:
            return False

    @staticmethod
    def normalize_url(url: str) -> str:
        """
        Normalize URL for duplicate detection.

        Strips whitespace, the fragment, and a trailing slash on non-root paths.
        """
        url = url.strip().split("#")[0]
        if url.endswith("/") and url.count("/") > 3:
            url = url.rstrip("/")
        return url

    @staticmethod
    def get_domain(url: str) -> str:
        """Extract the network location (domain) from a URL."""
        try:
            return urlparse(url).netloc
        except Exception:
            return ""

    @staticmethod
    def should_follow_link(current_url: str, link_url: str, follow_external: bool = False) -> bool:
        """
        Determine if a link should be followed.

        Args:
            current_url: Current page URL
            link_url: Link URL to check
            follow_external: Whether to follow links to other domains

        Returns:
            True if link should be followed
        """
        if not URLProcessor.is_valid_url(link_url):
            return False
        if not follow_external and (
            URLProcessor.get_domain(current_url) != URLProcessor.get_domain(link_url)
        ):
            return False
        return not link_url.lower().endswith(URLProcessor.SKIP_EXTENSIONS)
