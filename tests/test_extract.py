"""Tests for Tika response merging, including the title-duplication fix."""

from jarvis_dedup.extract import TikaExtractor, _strip_duplicate_title

# Synthetic throughout: never put real identifiers in a public test suite.
BODY = "SAMPLE0000X Example Identity Card issued by the Example Authority"


def rmeta(content, title=None, content_type="application/vnd...presentation",
          parsers=("org.apache.tika.parser.DefaultParser",)):
    doc = {"X-TIKA:content": content, "Content-Type": content_type,
           "X-TIKA:Parsed-By": list(parsers)}
    if title is not None:
        doc["dc:title"] = title
    return doc


# -- the pptx bug ----------------------------------------------------------
def test_duplicate_title_block_is_removed():
    """PowerPoint copies slide text into docProps; Tika emits both."""
    text, removed = _strip_duplicate_title(f"{BODY}\n\n{BODY}", rmeta("", title=BODY))
    assert removed is True
    assert text.count(BODY) == 1


def test_title_appearing_once_is_kept():
    """A title that is not duplicated is real content - never delete it."""
    text, removed = _strip_duplicate_title(BODY, rmeta("", title=BODY))
    assert removed is False
    assert text == BODY


def test_title_absent_from_content_is_untouched():
    text, removed = _strip_duplicate_title("some body text",
                                           rmeta("", title="Unrelated Title"))
    assert removed is False
    assert text == "some body text"


def test_no_title_metadata():
    text, removed = _strip_duplicate_title(f"{BODY}\n{BODY}", rmeta(""))
    assert removed is False
    assert text.count(BODY) == 2  # genuinely repeated body text is preserved


def test_only_one_occurrence_is_removed():
    """Three copies leave two: we only ever drop the metadata-derived one."""
    text, removed = _strip_duplicate_title(f"{BODY}\n{BODY}\n{BODY}",
                                           rmeta("", title=BODY))
    assert removed is True
    assert text.count(BODY) == 2


def test_title_as_list_value():
    """Tika sometimes returns metadata values as lists."""
    text, removed = _strip_duplicate_title(f"{BODY}\n{BODY}",
                                           {"dc:title": [BODY, "other"]})
    assert removed is True
    assert text.count(BODY) == 1


def test_pptx_now_matches_its_txt_twin():
    """The whole point: doubled pptx text used to break cross-format matching."""
    pptx = TikaExtractor._merge([rmeta(f"{BODY}\n\n{BODY}", title=BODY)])
    plain = TikaExtractor._merge([rmeta(BODY, content_type="text/plain")])
    assert pptx.title_dedup is True
    assert pptx.text.split() == plain.text.split()


# -- merging ---------------------------------------------------------------
def test_merge_concatenates_embedded_documents_in_order():
    extraction = TikaExtractor._merge([
        rmeta("slide text", content_type="application/pdf"),
        rmeta("embedded attachment text"),
    ])
    assert extraction.text == "slide text\nembedded attachment text"
    assert extraction.content_type == "application/pdf"


def test_merge_detects_ocr_and_shortens_parser_names():
    extraction = TikaExtractor._merge([rmeta(
        "scanned words", content_type="image/png",
        parsers=("org.apache.tika.parser.DefaultParser",
                 "org.apache.tika.parser.ocr.TesseractOCRParser"))])
    assert extraction.ocr_used is True
    assert extraction.parsers == ["DefaultParser", "TesseractOCRParser"]


def test_merge_records_tika_exception_and_empty_input():
    doc = rmeta("")
    doc["X-TIKA:EXCEPTION:runtime"] = "java.lang.Boom: it broke\n\tat line 1"
    extraction = TikaExtractor._merge([doc])
    assert extraction.tika_exception == "java.lang.Boom: it broke"
    assert extraction.is_empty

    assert TikaExtractor._merge([]).text == ""


# -- the real pptx shape: title on one line, body one word per line ---------
NUMBERS = ["100000000001", "100000000002", "100000000003", "100000000004",
           "100000000005", "100000000006", "100000000007"]


def test_title_duplicated_across_multiple_body_lines():
    """The shape Tika actually produces for a PowerPoint slide.

    docProps stores the title as ONE line; the slide renders the same words one
    per line. Comparing whole lines misses it - the comparison must be on the
    token stream.
    """
    title = "  ".join(NUMBERS)                     # irregular spacing, one line
    body = "\n".join(NUMBERS) + "\nExample Card number"
    content = f"{title}\n\n{body}"

    text, removed = _strip_duplicate_title(content, rmeta("", title=title))
    assert removed is True
    tokens = text.split()
    assert tokens == NUMBERS + ["Example", "Card", "number"]
    assert len(tokens) == 10                        # was 17 before
    for number in NUMBERS:
        assert tokens.count(number) == 1


def test_title_run_may_contain_blank_lines():
    title = "alpha beta gamma"
    content = f"{title}\n\nalpha\n\nbeta\n\ngamma\ntail"
    text, removed = _strip_duplicate_title(content, rmeta("", title=title))
    assert removed is True
    assert text.split() == ["alpha", "beta", "gamma", "tail"]


def test_single_token_title_is_never_stripped():
    """A one-word title collides too easily with ordinary body words."""
    content = "Report\nsome body\nReport"
    text, removed = _strip_duplicate_title(content, rmeta("", title="Report"))
    assert removed is False
    assert text == content


def test_title_matching_is_case_insensitive():
    content = "Alpha Beta\nsomething\nalpha beta"
    text, removed = _strip_duplicate_title(content, rmeta("", title="ALPHA BETA"))
    assert removed is True
    assert text.split() == ["something", "alpha", "beta"]


def test_partial_token_overlap_is_not_a_match():
    """A body that merely starts with the title's first words is untouched."""
    content = "alpha beta gamma\nalpha beta delta"
    text, removed = _strip_duplicate_title(content,
                                           rmeta("", title="alpha beta gamma"))
    assert removed is False
    assert text == content


# -- embedded resource markers ---------------------------------------------
def test_embedded_resource_marker_is_dropped():
    """A thumbnail with no text still emits a block containing its own path."""
    container = rmeta("real slide words here", title=None)
    thumb = {"X-TIKA:content": "/docProps/thumbnail.jpeg",
             "X-TIKA:embedded_resource_path": "/thumbnail.jpeg",
             "Content-Type": "image/jpeg"}
    extraction = TikaExtractor._merge([container, thumb])
    assert "thumbnail" not in extraction.text
    assert extraction.text == "real slide words here"


def test_embedded_resource_with_real_text_is_kept():
    container = rmeta("slide words")
    embedded = {"X-TIKA:content": "/photo.png\nOCR'd words from the picture",
                "X-TIKA:embedded_resource_path": "/photo.png",
                "Content-Type": "image/png"}
    extraction = TikaExtractor._merge([container, embedded])
    assert "OCR'd words from the picture" in extraction.text
    assert "/photo.png" not in extraction.text
