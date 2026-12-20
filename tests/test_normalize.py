from jarvis_dedup.normalize import normalize_text, shingles, tokenize


def test_normalisation_is_idempotent():
    text = "The Quick,  BROWN fox --- jumps!"
    once = normalize_text(text)
    assert once == normalize_text(once)
    assert once == "the quick brown fox jumps"


def test_cosmetic_differences_collapse():
    a = "Invoice #4471\r\nTotal: 1,200.00 USD"
    b = "invoice 4471   total   1 200 00 usd"
    assert normalize_text(a) == normalize_text(b)


def test_ligatures_nbsp_and_smart_quotes():
    a = "The ﬁnal “office” file"
    b = "The final \"office\" file"
    assert normalize_text(a) == normalize_text(b)


def test_hyphenated_line_break_is_repaired():
    assert normalize_text("dedu-\nplication") == "deduplication"


def test_non_latin_script_survives():
    assert normalize_text("你好, 世界!") == "你好 世界"


def test_empty_input():
    assert normalize_text("") == ""
    assert tokenize("") == []
    assert shingles([], 5) == []


def test_shingles_window():
    tokens = "a b c d e f".split()
    assert shingles(tokens, 5) == ["a b c d e", "b c d e f"]


def test_short_document_yields_one_shingle():
    assert shingles("a b".split(), 5) == ["a b"]
