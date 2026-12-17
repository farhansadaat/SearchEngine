"""Regression tests for tokenization and HTML parsing fixes."""

from searchengine.utils.text_processor import HTMLProcessor, TextProcessor


def test_hyphenated_terms_are_kept_as_parts() -> None:
    # word_tokenize kept "state-of-the-art" as one token, which the
    # alphanumeric filter then dropped entirely.
    tokens = TextProcessor(remove_stopwords=False).tokenize("state-of-the-art models")
    assert tokens == ["state", "of", "the", "art", "models"]


def test_tokenize_is_unicode_aware() -> None:
    assert TextProcessor(remove_stopwords=False).tokenize("Gödel's theorem") == [
        "gödel",
        "s",
        "theorem",
    ]


def test_contraction_fragments_are_stopwords() -> None:
    assert TextProcessor().tokenize("don't stop") == ["stop"]


def test_unsupported_stopword_language_raises() -> None:
    try:
        TextProcessor(language="klingon")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_extract_text_does_not_merge_adjacent_blocks() -> None:
    text = HTMLProcessor.extract_text("<p>foo</p><p>bar</p><script>x=1</script>")
    assert text == "foo bar"


def test_parse_extracts_all_fields_in_one_pass() -> None:
    html = """<html><head><title> T </title>
    <meta name="description" content="desc"></head>
    <body><h2>Head</h2><a href="/a#frag">a</a><a href="/a">dup</a>
    <a href="mailto:x@y.z">mail</a></body></html>"""
    parsed = HTMLProcessor.parse(html, "https://example.com/start")
    assert parsed.title == "T"
    assert parsed.description == "desc"
    assert parsed.headings == ["Head"]
    assert parsed.links == ["https://example.com/a"]


def test_body_text_excludes_head_title() -> None:
    html = "<html><head><title>Title</title></head><body><p>Body</p></body></html>"
    assert HTMLProcessor.extract_text(html) == "Body"
