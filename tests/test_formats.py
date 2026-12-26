"""The format inventory, and the guarantee that it stays honest.

The point of splitting formats into VERIFIED / SUPPORTED / DECLARED is that
the first tier is a promise. These tests make it one: an extension cannot sit
in VERIFIED unless something in this repository actually exercises it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis_dedup import formats
from jarvis_dedup.cli import main

REPO = Path(__file__).parent.parent


def test_verified_and_supported_do_not_overlap():
    """An extension belongs to exactly one tier, or the tiers mean nothing."""
    verified = {e for f in formats.VERIFIED for e in f.extensions}
    supported = {e for f in formats.SUPPORTED for e in f.extensions}
    assert verified & supported == set()


def test_every_verified_extension_is_actually_exercised():
    """VERIFIED claims CI covers it. Hold it to that, from a clean checkout.

    `input/` is deliberately NOT consulted. It is gitignored, so it holds
    whatever documents the person running this happens to have - which
    means a test that counts it passes locally and proves nothing to
    anyone else. An earlier version did exactly that, and CI caught
    `.xlsx` sitting in VERIFIED on the strength of one private corpus.
    """
    haystack = " ".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in (*(REPO / "tests").glob("*.py"),
                     *(REPO / "scripts").glob("*.py"))
    )
    for extension in formats.verified_extensions():
        bare = extension.lstrip(".")
        assert extension in haystack or bare in haystack, (
            f"{extension} is listed as VERIFIED but nothing in tests/ or "
            f"scripts/ exercises it. Either add coverage, or move it to "
            f"SUPPORTED - VERIFIED has to mean CI proves it."
        )


def test_ocr_extensions_are_flagged_as_such():
    assert formats.is_ocr_extension(".png")
    assert formats.is_ocr_extension(".JPG")        # case-insensitive
    assert not formats.is_ocr_extension(".docx")


def test_image_formats_in_verified_are_marked_ocr():
    """An image cannot yield text any other way, so it must be flagged."""
    for fmt in formats.VERIFIED:
        if fmt.media_type.startswith("image/"):
            assert any(formats.is_ocr_extension(e) for e in fmt.extensions)


def test_supported_extensions_includes_verified():
    assert set(formats.verified_extensions()) <= set(formats.supported_extensions())


def test_render_works_without_a_server():
    """`formats` must be useful offline; only --live needs Tika."""
    out = formats.render()
    assert "VERIFIED" in out
    assert "SUPPORTED" in out
    assert ".docx" in out
    assert "format-blind" in out            # the cross-format point is made
    assert "formats --live" in out


def test_render_columns_do_not_collide():
    """A note must never be glued to the extension list beside it.

    `.odt .ods .odp` + `OpenDocument` once rendered as `.odt .ods .odpOpen-
    Document`, because the column width was hardcoded narrower than the
    longest entry. This pins the alignment instead of the width.
    """
    rendered = formats.render()
    known = {e for f in (*formats.VERIFIED, *formats.SUPPORTED)
             for e in f.extensions} | set(formats.OCR_EXTENSIONS)

    checked = 0
    for line in rendered.splitlines():
        if not line.startswith("    ."):
            continue
        body = line[4:]
        # Everything up to the first double space is the extension column;
        # every token in it must be a real extension, not a note glued on.
        head = body.split("  ", 1)[0]
        for token in head.split():
            assert token in known, f"note collided with extensions: {line!r}"
        checked += 1

    assert checked >= len(formats.VERIFIED), "no rows were actually checked"


def test_render_includes_live_server_details():
    out = formats.render({"version": "Apache Tika 9.9.9", "media_types": 7,
                          "parsers": 3, "ocr": True})
    assert "Apache Tika 9.9.9" in out
    assert "AVAILABLE" in out


def test_render_warns_loudly_when_ocr_is_missing():
    """A Tika without Tesseract returns empty text instead of failing."""
    out = formats.render({"version": "Apache Tika 9.9.9", "ocr": False})
    assert "NOT INSTALLED" in out
    assert "images will yield NO text" in out


def test_formats_command_exits_clean(capsys):
    assert main(["formats"]) == 0
    assert "VERIFIED" in capsys.readouterr().out


def test_live_flag_reports_a_missing_server_rather_than_guessing(capsys):
    code = main(["formats", "--live", "--tika-url", "http://127.0.0.1:1"])
    assert code == 2
    assert "Cannot reach Tika" in capsys.readouterr().err


@pytest.mark.parametrize("extension", [".docx", ".pdf", ".txt", ".png", ".jpg"])
def test_the_headline_cross_format_set_is_verified(extension: str):
    """These five are what the README's cross-format claim rests on."""
    assert extension in formats.verified_extensions()


def test_docs_list_the_same_verified_extensions():
    """FORMATS.md must not drift from the code it documents."""
    doc = (REPO / "FORMATS.md").read_text(encoding="utf-8")
    for extension in formats.verified_extensions():
        assert extension in doc, f"{extension} missing from FORMATS.md"


# ---------------------------------------------------------------------------
# README accuracy
# ---------------------------------------------------------------------------
def test_readme_edit_tolerance_table_matches_the_formula():
    """The published table must be what the formula actually yields.

    README prints how many word edits survive each threshold. That is not
    illustrative - someone will size their threshold from it - so it is
    derived here from e <= S(1-T) / (k(1+T)) and compared row by row.
    """
    import math
    import re

    k = 5                                     # the documented shingle size
    expected = {}
    for words in (200, 500, 2000, 10000):
        shingles = words - k + 1
        expected[words] = [
            math.floor(shingles * (1 - t) / (k * (1 + t)))
            for t in (0.95, 0.90, 0.85)
        ]

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for words, tolerances in expected.items():
        label = f"{words:,} words" if words >= 1000 else f"{words} words"
        row = re.search(rf"^\| {re.escape(label)} \|(.+)$", readme, re.M)
        assert row, f"no table row for {label} in README.md"
        published = [int(c.strip()) for c in row.group(1).strip(" |").split("|")]
        assert published == tolerances, (
            f"{label}: README says {published}, formula gives {tolerances}"
        )


def test_readme_has_no_relative_links():
    """README is the PyPI landing page, where a relative link 404s.

    pyproject.toml sets `readme = "README.md"`, so this exact file is
    rendered at pypi.org/project/jarvis-dedup. A link like
    `[FORMATS.md](FORMATS.md)` resolves against pypi.org there and dies.
    v0.3.0 shipped with ten of them, and PyPI does not allow a release to
    be replaced - the fix had to go out as 0.3.1. Hence this guard.
    """
    import re

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    relative = sorted(set(re.findall(r"\]\((?!https?://|#)([^)]+)\)", readme)))
    assert not relative, (
        "README.md contains links that will 404 on PyPI; make them absolute "
        f"(https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/...): {relative}"
    )


def test_readme_links_point_at_files_that_exist():
    """An absolute link is only an improvement if the target is real."""
    import re

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    base = "https://github.com/drona-jarvis-org/jarvis-dedup/blob/main/"
    missing = [
        target for target in re.findall(rf"\]\({re.escape(base)}([^)#]+)\)", readme)
        if not (REPO / target).exists()
    ]
    assert not missing, f"README links to files that do not exist: {missing}"


def test_readme_images_are_absolute_and_present():
    """Screenshots must be absolute URLs backed by files in the repo.

    A relative image src renders on GitHub and silently breaks on PyPI -
    the same trap that broke all ten README links in 0.3.1. An absolute
    raw.githubusercontent.com URL that points at a file nobody committed
    breaks in both places, so check the file too.
    """
    import re

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    sources = re.findall(r'<img[^>]+src="([^"]+)"', readme)
    assert sources, "the README is supposed to show the report"

    relative = [s for s in sources if not s.startswith("https://")]
    assert not relative, f"relative image src breaks on PyPI: {relative}"

    prefix = ("https://raw.githubusercontent.com/drona-jarvis-org/"
              "jarvis-dedup/main/")
    missing = [
        s for s in sources
        if s.startswith(prefix) and not (REPO / s[len(prefix):]).is_file()
    ]
    assert not missing, f"README points at images not in the repo: {missing}"
