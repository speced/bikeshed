from __future__ import annotations

import re

from .. import t

if t.TYPE_CHECKING:
    from typing import Literal

    type TokenKind = Literal[0, 1, 2, 3, 4, 5, 6, 7]

    class IDLUIProtocol(t.Protocol):
        def error(self, detail: str, lineNum: int | None = None) -> None: ...

        def note(self, detail: str, lineNum: int | None = None) -> None: ...

        def formatLineNum(self, localNum: int) -> str | None: ...


# Sentinel for an absent token index in AST nodes and parser helpers.
NO_TOK: t.Final[int] = -1

# Integer token kind constants for fast O(1) comparisons in hot loops.
TOK_EOF: t.Literal[0] = 0
TOK_IDENT: t.Literal[1] = 1
TOK_KEYWORD: t.Literal[2] = 2
TOK_PUNCT: t.Literal[3] = 3
TOK_INT: t.Literal[4] = 4
TOK_FLOAT: t.Literal[5] = 5
TOK_STRING: t.Literal[6] = 6
TOK_OTHER: t.Literal[7] = 7

# Exact WebIDL keyword set (matches widlparser's SYMBOL_IDENTS).
KEYWORDS: frozenset[str] = frozenset(
    {
        "any",
        "async",
        "async_iterable",
        "async_sequence",
        "attribute",
        "ArrayBuffer",
        "bigint",
        "boolean",
        "byte",
        "ByteString",
        "callback",
        "const",
        "constructor",
        "creator",
        "DataView",
        "deleter",
        "dictionary",
        "DOMString",
        "double",
        "enum",
        "Error",
        "false",
        "float",
        "Float16Array",
        "Float32Array",
        "Float64Array",
        "FrozenArray",
        "getter",
        "implements",
        "includes",
        "Infinity",
        "-Infinity",
        "inherit",
        "Int8Array",
        "Int16Array",
        "Int32Array",
        "interface",
        "iterable",
        "legacycaller",
        "legacyiterable",
        "long",
        "maplike",
        "mixin",
        "namespace",
        "NaN",
        "null",
        "object",
        "ObservableArray",
        "octet",
        "optional",
        "or",
        "partial",
        "Promise",
        "readonly",
        "record",
        "required",
        "sequence",
        "setlike",
        "setter",
        "short",
        "static",
        "stringifier",
        "true",
        "typedef",
        "Uint8Array",
        "Uint16Array",
        "Uint32Array",
        "Uint8ClampedArray",
        "undefined",
        "unrestricted",
        "unsigned",
        "USVString",
    },
)

PRIMITIVE_SIMPLE_KEYWORDS: frozenset[str] = frozenset(
    {"undefined", "boolean", "byte", "octet", "bigint"},
)
FLOAT_KEYWORDS: frozenset[str] = frozenset({"float", "double"})
BUFFER_TYPES: frozenset[str] = frozenset(
    {
        "ArrayBuffer",
        "DataView",
        "Int8Array",
        "Int16Array",
        "Int32Array",
        "Uint8Array",
        "Uint16Array",
        "Uint32Array",
        "Uint8ClampedArray",
        "Float16Array",
        "Float32Array",
        "Float64Array",
    },
)
STRING_TYPES: frozenset[str] = frozenset({"ByteString", "DOMString", "USVString"})
OBJECT_TYPES: frozenset[str] = frozenset({"object", "Error"})
GENERIC_SEQUENCE_TYPES: frozenset[str] = frozenset(
    {"sequence", "async_sequence", "FrozenArray", "ObservableArray"},
)
SPECIAL_KEYWORDS: frozenset[str] = frozenset({"getter", "setter", "creator", "deleter", "legacycaller"})
CONST_BOOL_NULL_KEYWORDS: frozenset[str] = frozenset({"true", "false", "null"})
FLOAT_LITERAL_KEYWORDS: frozenset[str] = frozenset({"-Infinity", "Infinity", "NaN"})
ARGUMENT_NAME_KEYWORDS: frozenset[str] = frozenset(
    {
        "async",
        "attribute",
        "callback",
        "const",
        "constructor",
        "deleter",
        "dictionary",
        "enum",
        "getter",
        "includes",
        "inherit",
        "interface",
        "iterable",
        "maplike",
        "namespace",
        "partial",
        "required",
        "setlike",
        "setter",
        "static",
        "stringifier",
        "typedef",
        "unrestricted",
    },
)
ATTRIBUTE_NAME_KEYWORDS: frozenset[str] = frozenset({"async", "required"})
OPERATION_NAME_KEYWORDS: frozenset[str] = frozenset({"includes"})

# Single master regex matching WebIDL grammar precedence:
#   Leading whitespace / line comments / block comments are consumed inside the C
#   regex engine so `finditer` only yields one Match per real token (never for trivia).
#   Branch order puts IDENT and unambiguous PUNCT first (~95% of tokens) while
#   preserving exact widlparser precedence (`FLOAT` before `INT` before `PUNCT2`
#   for `-`/`.`/`...`, and `OTHER` last).
_TOKEN_RE = re.compile(
    r"""
    (?:\s+|//[^\n\r]*|/\*[\s\S]*?\*/)*
    (?:
        ([_-]?[A-Z_a-z][0-9A-Z_a-z-]*)
        | ([,;:?()\[\]{}<=>])
        | (-?(?:(?:[0-9]+\.[0-9]*|[0-9]*\.[0-9]+)(?:[Ee][+-]?[0-9]+)?|[0-9]+[Ee][+-]?[0-9]+))
        | (-?(?:0[Xx][0-9A-Fa-f]+|0[0-7]*|[1-9][0-9]*))
        | ("[^"]*")
        | (\.\.\.|[-.])
        | ([^\s0-9A-Z_a-z])
    )
    """,
    re.VERBOSE,
)

# Map 1-based regex group index -> token kind constant (index 0 unused).
_INDEX_TO_KIND: tuple[TokenKind, ...] = (
    TOK_EOF,
    TOK_IDENT,
    TOK_PUNCT,
    TOK_FLOAT,
    TOK_INT,
    TOK_STRING,
    TOK_PUNCT,
    TOK_OTHER,
)


def stripLeadingUnderscore(name: str) -> str:
    """Strip a single WebIDL escape leading underscore from an identifier."""
    if name and name[0] == "_":
        return name[1:]
    return name


class TokenStream:
    """
    Flat, offset-indexed WebIDL token stream.

    Whitespace and comments are not materialized as token objects; instead each token
    records its `[start, end)` character span in `raw`, enabling O(1) lossless slicing,
    zero-allocation lookahead/backtracking via integer `pos`, and lazy line computation.
    """

    __slots__ = ("ends", "kinds", "n", "pos", "raw", "starts", "texts", "ui")

    raw: str
    kinds: list[TokenKind]
    texts: list[str]
    starts: list[int]
    ends: list[int]
    n: int
    pos: int
    ui: IDLUIProtocol | None

    def __init__(self, text: str, ui: IDLUIProtocol | None = None) -> None:
        self.raw = text
        self.ui = ui
        kinds: list[TokenKind] = []
        texts: list[str] = []
        starts: list[int] = []
        ends: list[int] = []

        appendKind = kinds.append
        appendText = texts.append
        appendStart = starts.append
        appendEnd = ends.append
        keywords = KEYWORDS
        indexToKind = _INDEX_TO_KIND

        for match in _TOKEN_RE.finditer(text):
            idx = match.lastindex
            assert idx is not None
            tokText = match.group(idx)
            if idx == 1:
                appendKind(TOK_KEYWORD if tokText in keywords else TOK_IDENT)
            else:
                appendKind(indexToKind[idx])
            appendText(tokText)
            start, end = match.span(idx)
            appendStart(start)
            appendEnd(end)

        # Append a trailing TOK_EOF sentinel at index `self.n` (len == n + 1) so the parser
        # can index `kinds[pos]` / `texts[pos]` without bounds checks, and `lineAt(n)` maps to EOF.
        textLen = len(text)
        appendKind(TOK_EOF)
        appendText("")
        appendStart(textLen)
        appendEnd(textLen)

        self.kinds = kinds
        self.texts = texts
        self.starts = starts
        self.ends = ends
        self.n = len(kinds) - 1
        self.pos = 0

    def slice(self, startTok: int, endTok: int) -> str:
        """Return exact original source text covering tokens `[startTok, endTok)`."""
        if startTok >= endTok:
            return ""
        return self.raw[self.starts[startTok] : self.ends[endTok - 1]]

    def lineAt(self, tokIdx: int) -> int:
        """Compute 1-based line number at token `tokIdx` (counting newlines up to its start)."""
        if tokIdx <= 0:
            charPos = self.starts[0]
        elif tokIdx >= self.n:
            charPos = len(self.raw)
        else:
            charPos = self.starts[tokIdx]
        return self.raw.count("\n", 0, charPos) + 1

    def lineAfter(self, tokIdx: int) -> int:
        """
        Compute 1-based line number immediately after token `tokIdx` and its trailing trivia.
        Matches widlparser's `Tokenizer.line_number` after `_did_parse` consumes trailing whitespace.
        """
        return self.lineAt(tokIdx + 1)

    def formatLineAt(self, tokIdx: int) -> str | None:
        """Return formatted document line number (including parse context, if any) at token `tokIdx`."""
        if self.ui is None:
            return None
        return self.ui.formatLineNum(self.lineAt(tokIdx))

    def seekMatching(self, stopPuncts: tuple[str, ...]) -> int:
        """
        Advance `pos` up to and including the first token whose text is in `stopPuncts`
        (at nesting depth 0, respecting nested `()`, `{}`, `[]`), or to EOF.
        Returns the new `pos` (exclusive end of consumed tokens).
        """
        kinds = self.kinds
        texts = self.texts
        pos = self.pos
        n = self.n
        while pos < n:
            if kinds[pos] == TOK_PUNCT:
                ch = texts[pos]
                if ch in stopPuncts:
                    pos += 1
                    break
                if ch == "(":
                    self.pos = pos + 1
                    pos = self.seekMatching((")",))
                    continue
                if ch == "{":
                    self.pos = pos + 1
                    pos = self.seekMatching(("}",))
                    continue
                if ch == "[":
                    self.pos = pos + 1
                    pos = self.seekMatching(("]",))
                    continue
            pos += 1
        self.pos = pos
        return pos

    def reportSyntaxError(
        self,
        stopPuncts: tuple[str, ...] | None,
        *,
        expectedSemicolon: bool = True,
    ) -> tuple[int, int]:
        """
        Seek to `stopPuncts` (if provided) and report skipped tokens as a syntax error.
        Returns `(startTok, endTok)` of the consumed token range.
        """
        startTok = self.pos
        lineNum = self.lineAt(startTok)
        endTok = self.seekMatching(stopPuncts) if stopPuncts is not None else startTok

        if self.ui is not None:
            prefix = 'expected ";" ' if expectedSemicolon else ""
            if stopPuncts is not None:
                msgEnd = endTok
                if endTok > startTok and self.kinds[endTok - 1] == TOK_PUNCT:
                    lastCh = self.texts[endTok - 1]
                    if lastCh == ";" or (endTok - startTok > 1 and lastCh == "}"):
                        msgEnd = endTok - 1
                if msgEnd > startTok:
                    # Match widlparser's trailing trivia inclusion when skipping up to ';' or '}'
                    endChar = self.starts[msgEnd] if msgEnd < endTok else self.ends[msgEnd - 1]
                    skippedText = self.raw[self.starts[startTok] : endChar]
                    self.ui.error(f'{prefix}skipped: "{skippedText}"', lineNum)
            else:
                self.ui.error(prefix.rstrip() if prefix else "", lineNum)

        return startTok, endTok

    def reportError(self, detail: str, lineNum: int | None = None) -> None:
        """Report a semantic/validation IDL error."""
        if self.ui is not None:
            self.ui.error(detail, lineNum if lineNum is not None else self.lineAt(self.pos))

    def reportIgnored(self, startTok: int, endTok: int) -> None:
        """Report ignored legacy IDL syntax."""
        if self.ui is not None:
            text = self.slice(startTok, endTok)
            self.ui.note(f'"{text}"', self.lineAt(endTok))
