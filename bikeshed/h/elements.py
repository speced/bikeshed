from __future__ import annotations

from .. import t

# HTML inline elements plus Bikeshed-internal inline placeholders (`bs-inline`, `css`, `l`, `[]`).
INLINE_ELEMENTS: frozenset[str] = frozenset(
    {
        "a",
        "abbr",
        "b",
        "bdi",
        "bdo",
        "br",
        "bs-inline",
        "cite",
        "code",
        "css",
        "data",
        "dfn",
        "em",
        "i",
        "img",
        "kbd",
        "l",
        "mark",
        "math",  # inline by default; <math display=block> is block-level
        "meter",
        "progress",
        "q",
        "ruby",
        "s",
        "samp",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "time",
        "u",
        "var",
        "wbr",
        "[]",
    },
)

VOID_ELEMENTS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "command",
        "embed",
        "hr",
        "img",
        "input",
        "keygen",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    },
)

RAW_ELEMENTS: frozenset[str] = frozenset({"xmp", "script", "style"})
DEFAULT_OPAQUE_ELEMENTS: frozenset[str] = frozenset({"pre", "xmp", "script", "style"})
DEFAULT_BLOCK_ELEMENTS: frozenset[str] = frozenset({"bs-block", "wpt-rest"})
# Elements whose contents suppress typography fixups (curly apostrophes and EOL em-dashes).
NO_TYPOGRAPHY_ELEMENTS: frozenset[str] = frozenset({"code", "kbd", "samp"})

# Elements allowed inside `<head>` before TreeBuilder implicitly transitions to `<body>`.
HEAD_ELEMENTS: frozenset[str] = frozenset(
    {
        "link",
        "meta",
        "script",
        "style",
        "title",
    },
)

HEADING_ELEMENTS: frozenset[str] = frozenset(
    {
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    },
)

# Elements whose end tag is optional in HTML5 (and omitted by the serializer where valid).
OMIT_END_TAG_ELEMENTS: frozenset[str] = frozenset(
    {
        "body",
        "col",
        "colgroup",
        "dd",
        "dt",
        "head",
        "html",
        "li",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
    },
)

# Elements whose end tag is unconditionally omitted by the serializer (`dt`/`dd` are omitted only
# when followed by another `dt`/`dd` or the end of their parent).
ALWAYS_OMIT_END_TAG_ELEMENTS: frozenset[str] = OMIT_END_TAG_ELEMENTS - {"dt", "dd"}

AUTO_CLOSE_P_START_ELEMENTS: frozenset[str] = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "center",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "hr",
        "listing",
        "main",
        "menu",
        "nav",
        "ol",
        "p",
        "plaintext",
        "pre",
        "search",
        "section",
        "summary",
        "table",
        "ul",
        "wpt",
        "wpt-rest",
        "xmp",
    },
)

AUTO_CLOSE_P_END_ELEMENTS: frozenset[str] = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "caption",
        "center",
        "dd",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hgroup",
        "html",
        "li",
        "listing",
        "main",
        "menu",
        "nav",
        "ol",
        "plaintext",
        "pre",
        "search",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
        "wpt",
        "wpt-rest",
    },
)


class AutoCloseRule(t.NamedTuple):
    """Auto-close rule: close open tags in `closeTags` without crossing any ancestor in `scopeTags`."""

    closeTags: tuple[str, ...]
    scopeTags: tuple[str, ...] | None = None


_LIST_SCOPES = ("ol", "ul")
_DL_SCOPES = ("dl",)
_TABLE_SCOPES = ("table",)
_RUBY_SCOPES = ("ruby",)
_TABLE_CELLS = ("td", "th")
_TABLE_SECTIONS = ("thead", "tbody", "tfoot", "caption", "colgroup")
_TABLE_SECTIONS_NO_COLGROUP = ("thead", "tbody", "tfoot", "caption")

# Start tags that implicitly close an open `<p>` only within a specific ancestor scope.
AUTO_CLOSE_P_SCOPED_START_ELEMENTS: dict[str, tuple[str, ...]] = {
    "li": _LIST_SCOPES,
    "dt": _DL_SCOPES,
    "dd": _DL_SCOPES,
    "td": _TABLE_SCOPES,
    "th": _TABLE_SCOPES,
    "tr": _TABLE_SCOPES,
    "thead": _TABLE_SCOPES,
    "tbody": _TABLE_SCOPES,
    "tfoot": _TABLE_SCOPES,
    "caption": _TABLE_SCOPES,
    "colgroup": _TABLE_SCOPES,
    "col": _TABLE_SCOPES,
}

# Ordered auto-close rules applied when opening a start tag.
AUTO_CLOSE_START_RULES: dict[str, tuple[AutoCloseRule, ...]] = {
    "li": (AutoCloseRule(("li",), _LIST_SCOPES),),
    "dt": (AutoCloseRule(("dt", "dd"), _DL_SCOPES),),
    "dd": (AutoCloseRule(("dt", "dd"), _DL_SCOPES),),
    "option": (AutoCloseRule(("option",)),),
    "optgroup": (AutoCloseRule(("option",)), AutoCloseRule(("optgroup",))),
    "td": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),),
    "th": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),),
    "tr": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(("caption", "colgroup"), _TABLE_SCOPES),
    ),
    "thead": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "tbody": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "tfoot": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "caption": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "colgroup": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "col": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS_NO_COLGROUP, _TABLE_SCOPES),
    ),
    "rb": (AutoCloseRule(("rb", "rp", "rt"), _RUBY_SCOPES), AutoCloseRule(("rtc",), _RUBY_SCOPES)),
    "rtc": (AutoCloseRule(("rb", "rp", "rt"), _RUBY_SCOPES), AutoCloseRule(("rtc",), _RUBY_SCOPES)),
    "rp": (AutoCloseRule(("rb", "rp", "rt"), _RUBY_SCOPES),),
    "rt": (AutoCloseRule(("rb", "rp", "rt"), _RUBY_SCOPES),),
}

# Ordered auto-close rules applied when closing an end tag.
AUTO_CLOSE_END_RULES: dict[str, tuple[AutoCloseRule, ...]] = {
    "ol": (AutoCloseRule(("li",), _LIST_SCOPES),),
    "ul": (AutoCloseRule(("li",), _LIST_SCOPES),),
    "dl": (AutoCloseRule(("dt", "dd"), _DL_SCOPES),),
    "tr": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),),
    "thead": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES), AutoCloseRule(("tr",), _TABLE_SCOPES)),
    "tbody": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES), AutoCloseRule(("tr",), _TABLE_SCOPES)),
    "tfoot": (AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES), AutoCloseRule(("tr",), _TABLE_SCOPES)),
    "table": (
        AutoCloseRule(_TABLE_CELLS, _TABLE_SCOPES),
        AutoCloseRule(("tr",), _TABLE_SCOPES),
        AutoCloseRule(_TABLE_SECTIONS, _TABLE_SCOPES),
    ),
    "rtc": (AutoCloseRule(("rt",), _RUBY_SCOPES),),
    "ruby": (AutoCloseRule(("rt", "rb", "rp"), _RUBY_SCOPES), AutoCloseRule(("rtc",), _RUBY_SCOPES)),
    "optgroup": (AutoCloseRule(("option",)),),
    "select": (AutoCloseRule(("option",)), AutoCloseRule(("optgroup",))),
}
