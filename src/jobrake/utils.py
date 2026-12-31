"""Shared parsing and search-argument helpers."""

import base64
import functools
import inspect
import itertools
import logging
import math
import re
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from html import unescape
from types import NoneType, UnionType
from typing import TYPE_CHECKING, Annotated, Any, NamedTuple, Union, get_args, get_origin, overload
from urllib.parse import SplitResult, urlsplit

from jobrake.countries import alpha2
from jobrake.fetchkit import RetryingFetcher

if TYPE_CHECKING:
    from bs4 import BeautifulSoup
    from bs4.element import PageElement, Tag

logger = logging.getLogger(__name__)

# A site's name in a message. Logger names, progress labels, and the CLI use the site's key.
SITE_NAMES = {
    "academictransfer": "AcademicTransfer",
    "adzuna": "Adzuna",
    "aea": "AEA JOE",
    "ashby": "Ashby",
    "avature": "Avature",
    "cornerstone": "Cornerstone",
    "econjobmarket": "EconJobMarket",
    "greenhouse": "Greenhouse",
    "icims": "iCIMS",
    "indeed": "Indeed",
    "inomics": "INOMICS",
    "lever": "Lever",
    "linkedin": "LinkedIn",
    "personio": "Personio",
    "reliefweb": "ReliefWeb",
    "smartrecruiters": "SmartRecruiters",
    "stepstone": "StepStone",
    "successfactors": "SuccessFactors",
    "uncareers": "UN Careers",
    "wellfound": "Wellfound",
    "workable": "Workable",
    "workday": "Workday",
    "xing": "XING",
}


def site_name(site: str) -> str:
    """Return the display name for a site, falling back to its key if unknown."""
    return SITE_NAMES.get(site, site)


# Ah, an astute human! Welcome. (^_~)
_RAKE = b"Bring a rake."


def unrake(text: str) -> str:
    """Decode a masked public client string."""
    return bytes(a ^ b for a, b in zip(base64.b85decode(text), itertools.cycle(_RAKE))).decode()


_BLOCK_TAGS = (
    "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "table", "tr", "br",
)  # fmt: skip
# Characters that render as nothing and can split a word or reverse a run of text. ZWJ, ZWNJ,
# and the LRM and RLM marks stay, because Persian, Arabic, and Indic text use them.
_INVISIBLE = re.compile("[\u00ad\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069]")
# A browser reads a closing br tag as a line break, and html.parser drops it
# (https://html.spec.whatwg.org/multipage/parsing.html#parsing-main-inbody).
_CLOSING_BR = re.compile(r"</br\s*>", re.IGNORECASE)
# A character that is still escaped after parsing, because the site sent it escaped twice. The
# semicolon is required: unescape alone would also read the "&sect" in a URL's "&section=2".
_ESCAPED = re.compile(r"&#?\w+;")


def _decode(match: re.Match[str]) -> str:
    """Decode an escaped character, but keep a word that only starts like one (``&region;``)."""
    decoded = unescape(match[0])
    return match[0] if decoded.endswith(";") and decoded != ";" else decoded


def decode_escaped(text: str) -> str:
    """Decode the characters a plain text still holds escaped, such as ``&amp;``."""
    return _ESCAPED.sub(_decode, text)


def parse_html(html: str) -> "BeautifulSoup":
    """Parse an HTML string with the standard-library parser."""
    from bs4 import BeautifulSoup  # noqa: PLC0415  deferred for CLI startup

    return BeautifulSoup(html, "html.parser")


def _style(tag: "Tag") -> dict[str, str]:
    """Read a tag's inline declarations, the last one winning for each property."""
    css = re.sub(r"/\*.*?\*/", "", str(tag.get("style", "")), flags=re.DOTALL)
    declarations = (part.partition(":") for part in css.split(";"))
    return {
        name.strip().lower(): value.strip().lower().removesuffix("!important").strip()
        for name, _, value in declarations
    }


def _zero(value: str | None) -> bool:
    """Return whether a CSS number or percentage is zero, such as ``0``, ``.0``, or ``0%``."""
    number = re.fullmatch(r"(\d*\.?\d+)%?", value or "")
    return number is not None and float(number[1]) == 0


def _hidden(tag: "Tag") -> bool:
    """Return whether ``html_text`` leaves out a tag with everything inside it."""
    if tag.name in ("style", "script") or tag.has_attr("hidden"):
        return True
    if not tag.has_attr("style"):
        return False
    style = _style(tag)
    return style.get("display") == "none" or _zero(style.get("opacity"))


def _visible(soup: "BeautifulSoup") -> Iterator[str]:
    """Yield the text a reader sees, with a line break on each side of a block tag."""
    from bs4.element import CData, NavigableString, Tag  # noqa: PLC0415  deferred for CLI startup

    # Inserting the breaks into the tree would search a tag's siblings each time, which is slow in
    # a long description. An explicit stack also reads tags nested past the recursion limit.
    stack: list[PageElement | str] = [soup]
    while stack:
        node = stack.pop()
        if isinstance(node, Tag):
            if _hidden(node):
                continue
            around = "\n" if node.name in _BLOCK_TAGS else ""
            yield around
            stack.append(" " if node.name in ("td", "th") else around)
            stack.extend(reversed(node.contents))
        # Comments, templates, and ruby annotations are subclasses of NavigableString.
        elif type(node) in (str, NavigableString, CData):
            yield str(node)


def html_text(html: str) -> str:
    """
    Extract the text a reader sees from an HTML fragment.

    Block tags become line breaks. Inline tags join without spaces. Style and script bodies,
    elements hidden by the ``hidden`` attribute or by an inline ``display: none`` or zero
    ``opacity``, invisible characters, and empty lines are omitted. No other inline property is
    read and a stylesheet's classes are not resolved, so text hidden another way stays.

    A character that the site escaped twice, such as ``&amp;amp;``, is decoded too.
    """
    if not html:
        return ""
    soup = parse_html(_CLOSING_BR.sub("<br>", html))
    text = _INVISIBLE.sub("", decode_escaped("".join(_visible(soup))))
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def tag_text(tag: "Tag") -> str:
    """Return a tag's text with each run of whitespace collapsed to one space."""
    return " ".join(tag.get_text().split())


class Option(NamedTuple):
    """One argument a site function declares after the fetcher, as ``Annotated[kind, help]``."""

    kind: object  # str, int, bool, or list[str]
    optional: bool  # whether the annotation adds ``| None``
    help: str
    default: object  # inspect.Parameter.empty for a required argument
    positional: bool  # whether it is the text a lookup or postings() takes before its options


# Each type a site function may declare, with its description and its check.
# bool is a subclass of int, so an int option rejects it.
_TYPES: dict[object, tuple[str, Callable[[object], bool]]] = {
    str: ("a string", lambda value: isinstance(value, str)),
    int: ("an integer", lambda value: isinstance(value, int) and not isinstance(value, bool)),
    bool: ("a boolean", lambda value: isinstance(value, bool)),
    list[str]: (
        "a list of strings",
        lambda value: isinstance(value, list) and all(isinstance(item, str) for item in value),
    ),
}

# Options that keep one meaning on every site that declares them, with their smallest value.
_MINIMUMS = {"results": 1, "radius": 0, "max_age_hours": 1}


def site_options(function: Callable[..., object]) -> dict[str, Option]:
    """
    Map each argument after the fetcher to its ``Annotated`` kind, help, and default.

    The mapping keeps the signature's order.

    Raises:
        TypeError: An argument is not ``Annotated[kind, help]`` with a supported kind and nonblank
            help, or a boolean option has a default other than ``False``.
    """
    where = f"{function.__module__}.{getattr(function, '__qualname__', function)}"
    _, *params = inspect.signature(function).parameters.values()
    options = {}
    for param in params:
        if param.kind not in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY):
            raise TypeError(f"{where}: declare {param.name} as a named argument")
        if get_origin(param.annotation) is not Annotated:
            raise TypeError(f"{where}: annotate {param.name} as Annotated[kind, help]")
        kind, help_text, *_ = get_args(param.annotation)
        if not isinstance(help_text, str) or not help_text.strip():
            raise TypeError(f"{where}: give {param.name} a help string in its Annotated")
        # Before Python 3.14, ``X | None`` has origin UnionType rather than typing.Union.
        members = get_args(kind) if get_origin(kind) in (Union, UnionType) else ()
        optional = NoneType in members and len(members) == 2
        if optional:
            (kind,) = (member for member in members if member is not NoneType)
        if kind not in _TYPES:
            raise TypeError(
                f"{where}: {param.name} is {kind!r}. Use str, int, bool, or list[str], "
                "each optionally | None"
            )
        positional = param.kind is param.POSITIONAL_OR_KEYWORD
        # The CLI turns a boolean option into a flag that sets it.
        if kind is bool and not positional and param.default is not False:
            raise TypeError(f"{where}: the boolean option {param.name} must default to False")
        options[param.name] = Option(kind, optional, help_text, param.default, positional)
    return options


def _check(options: dict[str, Option], given: dict[str, object]) -> None:
    for name, value in given.items():
        option = options[name]
        if value is None and option.optional:
            continue
        description, accepts = _TYPES[option.kind]
        if not accepts(value):
            expected = description + (" or None" if option.optional else "")
            raise TypeError(f"{name} must be {expected}, got {value!r}")
        minimum = _MINIMUMS.get(name)
        if minimum is not None and isinstance(value, int) and value < minimum:
            raise ValueError(f"{name} ({value}) must be at least {minimum}")
        if name == "max_age_hours" and isinstance(value, int):
            try:
                cutoff(value)
            except OverflowError:
                raise ValueError(
                    f"{name} ({value}) reaches back before the year 1. Pass fewer hours, or "
                    "leave it out for postings of any age"
                ) from None
        # Required strings and list entries must identify something to look up.
        required = option.default is inspect.Parameter.empty
        if required and isinstance(value, str) and not value.strip():
            raise ValueError(f"{name} is blank. Pass the {option.help}")
        if isinstance(value, list) and not all(item.strip() for item in value):
            raise ValueError(f"{name} contains a blank entry. Pass the {option.help}")


# A site's own rules for its options: it takes every option, defaults included, as a keyword and
# raises ValueError for a value the site cannot use.
type Validator = Callable[..., None]


class Checked[**P, R]:
    """
    A site function that checks every call against its annotations and its site's rules first.

    The site function receives the caller's fetcher wrapped in a ``RetryingFetcher``.

    The site function and its validator receive ``country`` as an upper-case alpha-2 code, whichever
    ISO 3166-1 code the caller passed. The signature is read once, at decoration, so a site function
    that breaks the rules of ``site_options`` fails when its module is imported. Error messages name
    the site after its module below ``jobrake.sites``.
    """

    def __init__(
        self, function: Callable[P, Awaitable[R]], validator: Validator | None = None
    ) -> None:
        functools.update_wrapper(self, function)
        # inspect reports a callable instance as sync, which misleads a caller dispatching on it.
        inspect.markcoroutinefunction(self)
        self._function = function
        self._validator = validator
        self._signature = inspect.signature(function)
        self._options = site_options(function)
        self._site = function.__module__.removeprefix("jobrake.sites.").partition(".")[0]

    async def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R:
        bound = self._verify(*args, **kwargs)
        name, fetcher = next(iter(bound.arguments.items()))
        bound.arguments[name] = RetryingFetcher(fetcher, site_name(self._site))
        return await self._function(*bound.args, **bound.kwargs)

    def check(self, **options: object) -> None:
        """
        Raise what a call with these options would raise before its first request, without calling.

        Raises:
            TypeError: An option is unknown, missing, or of the wrong type.
            ValueError: ``results``, ``radius``, or ``max_age_hours`` is below its minimum,
                ``max_age_hours`` reaches back before the year 1, a required string or a list
                entry is blank, ``board`` is ``.`` or ``..``, ``country`` is not an ISO 3166-1
                code, or the site's rules refuse a value.
        """
        self._verify(None, **options)

    def _verify(self, *args: object, **kwargs: object) -> inspect.BoundArguments:
        try:
            bound = self._signature.bind(*args, **kwargs)
        except TypeError as error:
            names = [name for name, option in self._options.items() if not option.positional]
            if names:
                listing = f". Its options are {', '.join(names)}"
            elif not self._options:
                listing = ". It takes no options"
            else:
                listing = ""
            raise TypeError(f"{self._site}: {error}{listing}") from None
        bound.apply_defaults()
        _, *given = bound.arguments.items()
        values = dict(given)
        _check(self._options, values)
        if isinstance(country := values.get("country"), str):
            if not (code := alpha2(country)):
                raise ValueError(
                    f"country {country!r} is not an ISO 3166-1 code. Pass one such as de or deu"
                )
            bound.arguments["country"] = values["country"] = code
        if self._validator is not None:
            self._validator(**values)
        # A board token becomes a path segment of the request, where a dot-segment resolves away.
        # A site that takes a URL or a subdomain has refused one above, in its own words.
        board = values.get("board")
        if isinstance(board, str) and board.strip() in {".", ".."}:
            raise ValueError(
                f"board {board!r} is not a board. Pass the {self._options['board'].help}"
            )
        return bound


@overload
def checked[**P, R](function: Callable[P, Awaitable[R]], /) -> Checked[P, R]: ...
@overload
def checked[**P, R](
    *, validator: Validator
) -> Callable[[Callable[P, Awaitable[R]]], Checked[P, R]]: ...
def checked[**P, R](
    function: Callable[P, Awaitable[R]] | None = None, /, *, validator: Validator | None = None
) -> Checked[P, R] | Callable[[Callable[P, Awaitable[R]]], Checked[P, R]]:
    """Make a site function ``Checked``, as ``@checked`` or with its site's rules."""
    if function is None:
        return functools.partial(Checked, validator=validator)
    return Checked(function)


def menu_codes(
    site: str, option: str, menu: Mapping[str, str] | Collection[str], values: list[str] | None
) -> list[str]:
    """
    Return the code of each value in a site's menu, matched by its code or its label in any case.

    ``menu`` maps each code to its label, or holds the codes alone when only a code matches.
    Space around a value is ignored.

    Raises:
        ValueError: A value names no entry. The message lists the codes in the menu's order.
    """
    pairs = menu.items() if isinstance(menu, Mapping) else ((code, code) for code in menu)
    spellings = {key.casefold(): code for code, label in pairs for key in (code, label)}
    codes = []
    for value in values or []:
        if (code := spellings.get(value.strip().casefold())) is None:
            raise ValueError(f"unknown {site} {option} {value!r}. Use one of {', '.join(menu)}")
        codes.append(code)
    return codes


def report_progress(logger: logging.Logger, label: str, done: int, total: int) -> None:
    """Log ``label done/total`` as an INFO progress record, with ``done`` capped at ``total``."""
    # A search page can carry cards past the result limit.
    done = min(done, total)
    logger.info("%s %d/%d", label, done, total, extra={"progress": (done, total)})


def finite(value: object) -> float | None:
    """Return a JSON number that fits a record field, or None for anything else."""
    # json.loads admits NaN and the infinities, which strict JSON output forbids.
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return as_int(value)


def parse_number(value: object) -> float | None:
    """Return a finite number that a site sends as a JSON number or as text, or None."""
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    return finite(value)


def split_url(text: str) -> SplitResult:
    """
    Split stripped text as ``urlsplit`` does, or return an empty split for text it refuses.

    ``urlsplit`` raises ``ValueError`` for text such as an unbalanced bracket. With an empty split
    instead, a caller that checks the parts raises its own message, which names a next step.
    """
    try:
        return urlsplit(text.strip())
    except ValueError:
        return SplitResult("", "", "", "", "")


def has_dot_segment(path: str) -> bool:
    """Return whether a URL path has a ``.`` or ``..`` segment, which a client resolves away."""
    # httpx requests /boards/../jobs as /jobs, another address than the one that was checked.
    return not {".", ".."}.isdisjoint(path.split("/"))


# Hostname label per RFC 1035 / RFC 1123 (digits allowed at the start).
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def on_domain(parts: SplitResult, domain: str) -> bool:
    """
    Return whether a URL is on ``domain`` or a subdomain.

    The URL must have no credentials and no port other than 443.
    """
    try:
        port = parts.port
    except ValueError:  # a port that is not a number in range
        return False
    host = re.compile(rf"(?:{HOST_LABEL}\.)*{re.escape(domain)}")
    return (
        "@" not in parts.netloc
        and port in (None, 443)
        and bool(host.fullmatch(parts.hostname or ""))
    )


def bare_host(parts: SplitResult) -> str | None:
    """
    Return the host of an HTTP or HTTPS URL whose authority is that host alone, or None.

    A site's requests go to the host alone, so a URL whose authority carries more, such as a port
    or credentials, names another address and is refused rather than trimmed.
    """
    host = parts.hostname or ""
    bare = parts.scheme in {"http", "https"} and host and parts.netloc.lower() == host
    return host if bare else None


def as_str(value: object) -> str | None:
    """Return a JSON string, or None for anything else."""
    return value if isinstance(value, str) else None


def as_dict(value: object) -> dict[str, Any]:
    """Return a JSON object unchanged, or ``{}`` for any other value, so a ``.get`` can follow."""
    return value if isinstance(value, dict) else {}


def as_int(value: object) -> int | None:
    """Return a JSON integer, or None for anything else, ``true`` and ``false`` included."""
    # bool is an int subclass, so a bare isinstance check reads true as 1.
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def as_list(value: object) -> list[Any]:
    """Return a JSON array unchanged, or ``[]`` for any other value, so a loop can follow."""
    return value if isinstance(value, list) else []


def iso_date(value: object) -> str | None:
    """
    Reduce an ISO 8601 date or timestamp to its calendar date.

    Any value that ``datetime.fromisoformat`` cannot read, an ordinal date among them, gives
    ``None``.
    """
    if isinstance(value, str):
        with suppress(ValueError):
            return datetime.fromisoformat(value).date().isoformat()
    return None


def cutoff(max_age_hours: int | None) -> datetime | None:
    """Return the UTC moment ``max_age_hours`` before now, or ``None`` when no age is given."""
    if max_age_hours is None:
        return None
    return datetime.now(UTC) - timedelta(hours=max_age_hours)


def epoch_ms_to_iso(ms: object, *, name: str, url: object) -> str | None:
    """
    Convert a site's epoch milliseconds to an ISO 8601 UTC timestamp.

    ``None`` returns ``None``. A non-numeric value, an out-of-range value, or one before the
    year 2000 (as epoch seconds are) logs a warning naming ``name`` and ``url``, and returns
    ``None``.
    """
    if ms is None:
        return None
    number = finite(ms)
    try:
        stamp = datetime.fromtimestamp(number / 1000.0, tz=UTC) if number is not None else None
    except (ValueError, OSError, OverflowError):
        stamp = None
    if stamp is None:
        logger.warning("%s %r of %s is not epoch milliseconds", name, ms, url)
        return None
    if stamp.year < 2000:
        logger.warning(
            "%s %r of %s resolves before 2000, so it looks like epoch seconds rather than "
            "milliseconds",
            name,
            ms,
            url,
        )
        return None
    return stamp.isoformat()
