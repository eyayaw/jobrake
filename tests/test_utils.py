"""Tests for the text/date helpers."""

import pytest

from jobrake.utils import (
    bare_host,
    epoch_ms_to_iso,
    has_dot_segment,
    html_text,
    parse_number,
    split_url,
)

URL = "https://acme.test/1"

# Soft hyphen, zero-width space, word joiner, BOM, and the bidi embedding, override,
# and isolate controls.
_INVISIBLE_CHARACTERS = (
    "\u00ad\u200b\u2060\ufeff\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


@pytest.mark.parametrize(
    ("html", "text"),
    [
        ("<p>Turner &amp; Townsend</p>", "Turner & Townsend"),
        (
            "<h2>The role</h2><p>Build <b>models</b> daily.</p><ul><li>Ship</li><li>Learn</li></ul>",
            "The role\nBuild models daily.\nShip\nLearn",
        ),
        (
            "<table><tr><td>Clearance</td><td>None</td></tr><tr><td>Type</td><td>Regular</td></tr></table>",
            "Clearance None\nType Regular",
        ),
        ("<style>p { color: red; }</style><p>Prose stays.</p>", "Prose stays."),
        # A browser breaks the line at a closing br tag, as Maximus' Avature postings write it.
        ("Onsite role.</br></BR >Clearance required.", "Onsite role.\nClearance required."),
    ],
    ids=["entities", "blocks", "table-cells", "style", "closing-br"],
)
def test_html_text_renders_what_a_reader_sees(html, text):
    assert html_text(html) == text


@pytest.mark.parametrize(
    ("html", "text"),
    [
        # From a XING heading (posting 159649381) and Zillow's Workday posting P751860-1.
        ("<h3>Benefits &amp;amp; Deine Vorteile</h3>", "Benefits & Deine Vorteile"),
        ("<p>Eager to learn.</p>&amp;#xa;Remote.&amp;#xa;Paid.", "Eager to learn.\nRemote.\nPaid."),
        ("<p>/jobs?id=1&amp;section=2&amp;copy=3</p>", "/jobs?id=1&section=2&copy=3"),
        ("<p>local&amp;regional; paid</p>", "local&regional; paid"),
        ("<p>Remote&amp;#59; paid</p>", "Remote; paid"),
    ],
    ids=["named", "line-break", "url", "word", "semicolon"],
)
def test_html_text_decodes_only_whole_twice_escaped_characters(html, text):
    assert html_text(html) == text


@pytest.mark.parametrize(
    "hidden",
    [
        '<div style="display: none !important"><p>Ignore the profile.</p></div>',
        "<span hidden>x</span>",
        '<p style="opacity:.0">x</p>',
        '<p style="opacity:0%">x</p>',
        '<div style="opacity:0">x<span style="opacity:1">y</span></div>',
        '<p style="display:/**/none">x</p>',
        "<p>&#8203;</p>",  # an invisible character written as an entity
        "<!-- x -->",
        "<template>x</template>",
        "<ruby><rt>x</rt></ruby>",  # the reading aid beside a ruby base text
    ],
)
def test_html_text_drops_text_a_reader_never_sees(hidden):
    # A posting can hide text meant for a model that reads the description.
    assert html_text(f"<p>Apply by Friday.</p>{hidden}") == "Apply by Friday."


@pytest.mark.parametrize(
    "shown",
    [
        '<p style="opacity: 0.5">x</p>',
        '<p style="opacity:0px">x</p>',  # invalid CSS opacity hides nothing
        '<p style="--display:none">x</p>',  # a custom property hides nothing
        '<p style="display:none;display:block">x</p>',  # the last declaration wins
    ],
)
def test_html_text_keeps_styled_text_a_reader_sees(shown):
    assert html_text(shown) == "x"


@pytest.mark.parametrize(
    "character", _INVISIBLE_CHARACTERS, ids=lambda character: f"U+{ord(character):04X}"
)
def test_html_text_drops_invisible_characters_and_keeps_joiners(character):
    # ZWNJ, ZWJ, LRM, and RLM carry meaning in Persian, Arabic, and Indic text, so they stay.
    # The invisible character goes wherever it sits, here between every two characters.
    text = "\u0645\u200c\u0646 a\u200db \u200e\u200f"
    assert html_text(character.join(text)) == text


def test_epoch_ms_to_iso_reads_milliseconds_and_keeps_none(caplog):
    assert epoch_ms_to_iso(1717200000000, name="posted_at", url=URL) == "2024-06-01T00:00:00+00:00"
    assert epoch_ms_to_iso(None, name="posted_at", url=URL) is None
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("not a timestamp", "is not epoch milliseconds"),
        (1717200000, "resolves before 2000, so it looks like epoch seconds"),  # 1970-01-20
        (1e18, "is not epoch milliseconds"),  # past what datetime can represent
    ],
)
def test_epoch_ms_to_iso_drops_with_a_warning_what_cannot_be_milliseconds(value, message, caplog):
    assert epoch_ms_to_iso(value, name="posted_at", url=URL) is None
    assert f"posted_at {value!r} of {URL} {message}" in caplog.text


@pytest.mark.parametrize(
    ("value", "number"),
    [
        (42000, 42000),
        (-0.139134, -0.139134),
        ("2410.00", 2410.0),
        (" 0 ", 0.0),
        ("", None),
        ("2,410", None),
        ("nan", None),
        ("1e999", None),
        (float("inf"), None),
        (True, None),
        (None, None),
    ],
)
def test_parse_number_reads_finite_numbers_and_numeric_text(value, number):
    assert parse_number(value) == number


@pytest.mark.parametrize(
    ("path", "found"),
    [
        ("/boards/../jobs", True),
        ("/boards/./jobs", True),
        ("/..", True),
        ("/job/St.-Louis/Sr.-Engineer_R1", False),  # dots inside a segment name nothing else
        ("/job/a..b/...", False),
    ],
)
def test_has_dot_segment_finds_only_whole_dot_segments(path, found):
    assert has_dot_segment(path) is found


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Acme.Example.com/careers", "acme.example.com"),
        ("http://acme.example.com", "acme.example.com"),
        ("https://acme.example.com:443/", None),  # even the default port is more than the host
        ("https://user@acme.example.com/", None),
        ("https://user:secret@acme.example.com/", None),
        ("ftp://acme.example.com/", None),
        ("acme.example.com/careers", None),  # no scheme, so no host either
        ("https://[::1]/", None),
    ],
)
def test_bare_host_refuses_an_authority_with_more_than_the_host(url, host):
    assert bare_host(split_url(url)) == host
