"""HTML lexical and tag-level parsing: tags, attributes, shortcuts, char refs, comments, doctypes, raw elements, and datablocks."""

from __future__ import annotations

import re
from enum import Enum

from ... import config, t
from ... import messages as m
from .. import elements
from ..tree import Element
from . import macros, preds
from .indents import findLineEnd, nextLinePos, skipHws
from .nodes import (
    Comment,
    Doctype,
    EndTag,
    ParserNode,
    RawElement,
    SafeText,
    SelfClosedTag,
    StartTag,
    buildElementFromRawAttrs,
)
from .preds import charRefs
from .result import Err, Ok
from .stream import Stream

if t.TYPE_CHECKING:
    from .result import OkT, ResultT


_DATABLOCK_CLASSES = frozenset(
    (
        "simpledef",
        "propdef",
        "descdef",
        "elementdef",
        "argumentdef",
        "railroad",
        "biblio",
        "anchors",
        "link-defaults",
        "ignored-specs",
        "info",
        "highlight-grammar",
        "include",
        "include-code",
        "include-raw",
    ),
)

ATTR_SHORTCUTS = {
    "export": "data-export",
    "noexport": "data-noexport",
    "link-spec": "bs-link-spec",
    "data-link-spec": "bs-link-spec",
    "spec": "bs-link-spec",
    "link-status": "bs-link-status",
    "data-link-status": "bs-link-status",
    "status": "bs-link-status",
    "dfn-for": "data-dfn-for",
    "link-for": "bs-link-for",
    "data-link-for": "bs-link-for",
    "link-for-hint": "bs-link-for-hint",
    "data-link-for-hint": "bs-link-for-hint",
    "dfn-type": "data-dfn-type",
    "dfn-force": "bs-dfn-force",
    "data-dfn-force": "bs-dfn-force",
    "force": "bs-dfn-force",
    "section": "bs-section",
    "data-section": "bs-section",
    "attribute-info": "bs-attribute-info",
    "data-attribute-info": "bs-attribute-info",
    "dict-member-info": "bs-dict-member-info",
    "data-dict-member-info": "bs-dict-member-info",
    "local-lt": "data-local-lt",
    "algorithm": "data-algorithm",
    "ignore": "bs-ignore",
    "data-var-ignore": "bs-ignore",
    "highlight": "bs-highlight",
    "nohighlight": "bs-nohighlight",
    "line-numbers": "bs-line-numbers",
    "no-line-numbers": "bs-no-line-numbers",
    "line-start": "bs-line-start",
    "line-highlight": "bs-line-highlight",
    "nocrossorigin": "bs-nocrossorigin",
    "data-opaque": "bs-opaque",
    "caniuse": "bs-caniuse",
    "no-autosize": "bs-no-autosize",
    "include-if": "bs-include-if",
    "exclude-if": "bs-exclude-if",
    "tracking-vector": "bs-tracking-vector",
    "heading": "bs-heading",
    "oldids": "bs-oldids",
    "assert": "bs-assert",
    "skip-existence-check": "bs-skip-existence-check",
    "pathprefix": "bs-pathprefix",
    "data-remote-issue-id": "bs-remote-issue-id",
    "data-no-self-link": "bs-no-self-link",
    "data-silently-dedup": "bs-silently-dedup",
    "data-okay-to-fail": "bs-okay-to-fail",
    "data-biblio-type": "bs-biblio-type",
    "data-biblio-status": "bs-biblio-status",
    "data-biblio-display": "bs-biblio-display",
    "data-biblio-obsolete": "bs-biblio-obsolete",
    "boilerplate": "bs-boilerplate",
    "data-no-idl": "bs-no-idl",
    "data-no-cddl": "bs-no-cddl",
    "data-cddl-module": "bs-cddl-module",
    "data-deco": "bs-deco",
}

_ASCII_TAGNAME_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9._-]*")
_HTML_TAG_PEEK_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9._-]*)")
_ASCII_ATTRNAME_RE = re.compile(r"[a-zA-Z0-9._:-]+")
# U+00B7 (MIDDLE DOT) is the lowest non-ASCII XML NameChar accepted by `preds.isTagnameChar()`,
# so any char below it not matched by the ASCII regex cannot extend a tag or attribute name.
_MIN_NON_ASCII_NAME_CHAR = "\xb7"
# Characters allowed immediately after an opening tag name in `peekHtmlTagAt()` (`[` starts an attr-list macro).
_TAG_PEEK_FOLLOW_CHARS = frozenset(" \t\n\x0c>/[")
_UNQUOTED_ATTR_STOP_RE = re.compile(r"[\t\n\x0c >\"'<`&]")
_COMMENT_END_RE = re.compile(r"--(!?)>")
_SVG_DOCTYPE_RE = re.compile(r"\s+svg(?![\w-])", re.I)
_DATABLOCK_PRE_STOP_RE = re.compile(r"</pre>|&")
_BS_MACRO_SCAN_RE = re.compile(
    r"<!--|<(?P<tag>[a-zA-Z][a-zA-Z0-9._-]*)(?=[\t\n\x0c />])|</bs-macro>|^[ \t]*(?P<fence>`{3,}|~{3,})",
    re.I | re.M,
)
_BS_MACRO_RAW_CLOSE_RES: dict[str, t.Pattern] = {tag: re.compile(rf"</{tag}>", re.I) for tag in elements.RAW_ELEMENTS}
_BS_MACRO_OPAQUE_SCAN_RES: dict[str, t.Pattern] = {}
_METADATA_PRE_END_RE = re.compile(r"</pre>(.*)")
_METADATA_XMP_END_RE = re.compile(r"</xmp>(.*)")


class HtmlTagPeek(t.NamedTuple):
    """Read-only peek result from `peekHtmlTagAt()`."""

    isClose: bool
    tagName: str
    afterName: int


def isDatablock(tag: StartTag, loc: str) -> str | None:
    """Return the single Bikeshed datablock class on `tag`, or `None` (logging an error if multiple match)."""
    classes = tag.getClasses()
    if not classes:
        return None
    types = [x for x in classes if isDatablockClass(x)]
    if len(types) == 0:
        return None
    elif len(types) == 1:
        return types[0]
    else:
        m.die(
            "Found {} classes on the <{}>, so can't tell which to process the block as. Please use only one.".format(
                config.englishFromList((f"'{x}'" for x in types), "and"),
                tag.tag,
            ),
            lineNum=loc,
        )
        return None


def isDatablockClass(text: str) -> bool:
    """Return True if `text` is a recognized Bikeshed datablock class name."""
    return text in _DATABLOCK_CLASSES


def parseStartTag(
    s: Stream,
    start: int,
    parseRepoLink: t.Callable[[Stream, int, str, int], ResultT[list[ParserNode]]] | None = None,
) -> ResultT[StartTag | SelfClosedTag | list[ParserNode]]:
    """Parse an HTML start tag (or void/self-closed tag, or `<org/repo#123>` repository link) at `start`."""
    chars = s.chars
    length = s.length
    if start >= length or chars[start] != "<":
        return Err(start)
    nameStart = start + 1
    match = _ASCII_TAGNAME_RE.match(chars, nameStart)
    if match is None:
        return Err(start)
    i = match.end()
    if i < length and chars[i] >= _MIN_NON_ASCII_NAME_CHAR:
        while i < length and preds.isTagnameChar(chars[i]):
            i += 1
    tagname = chars[nameStart:i].lower()

    # Fast path for attribute-less start tags (e.g. `<p>`, `<li>`, `<code>`, `<var>`).
    if i < length and chars[i] == ">":
        endPos = i + 1
        el = Element.newEmpty(tagname)
        if tagname in elements.VOID_ELEMENTS:
            return Ok(SelfClosedTag.fromElement(el, s, start, endPos), endPos)
        return Ok(StartTag.fromElement(el, s, start, endPos), endPos)

    # At this point it might be an <org/repo#123> repo link,
    # so guard against that before going further.
    if i < length and chars[i] == "/" and s.config.repositoryLinks and parseRepoLink is not None:
        repoLink, repoEnd, _ = parseRepoLink(s, i + 1, tagname, start)
        if repoLink:
            return Ok(repoLink, repoEnd)
        # If that failed, this'll just hit the "bad self-closing syntax" error path,
        # which is fine, so let it just run its course.

    # After this point we're committed to a start tag,
    # so failure will really be a parse error.

    attrs, i, _ = parseAttributeList(s, i)
    if attrs is None:
        return Err(start)

    wsChars = preds.WHITESPACE_CHARS
    while i < length and chars[i] in wsChars:
        i += 1

    if i < length and chars[i] == "/":
        if (
            i + 1 < length
            and chars[i + 1] == ">"
            and (
                tagname in ("br", "link", "meta")
                or preds.isXMLishTagname(tagname)
                or (s.config.rawHtml and tagname in elements.VOID_ELEMENTS)
            )
        ):
            if attrs and not s.config.rawHtml:
                canonicalizeShortcuts(tagname, attrs, s, start)
            domEl = buildElementFromRawAttrs(tagname, attrs) if attrs else Element.newEmpty(tagname)
            return Ok(SelfClosedTag.fromElement(domEl, s, start, i + 2), i + 2)
        elif tagname in elements.VOID_ELEMENTS:
            m.die(f"Void element (<{tagname}>) with a spurious trailing /.", lineNum=s.loc(start))
            i += 1
            # Skip past and handle it normally
        else:
            m.die(
                f"Invalid use of self-closing syntax (trailing / on start tag) on a non-XML element (<{tagname}>).",
                lineNum=s.loc(start),
            )
            i += 1
            # Again, just skip it and keep going.

    if i < length and chars[i] == ">":
        if attrs and not s.config.rawHtml:
            canonicalizeShortcuts(tagname, attrs, s, start)
        domEl = buildElementFromRawAttrs(tagname, attrs) if attrs else Element.newEmpty(tagname)
        if tagname in elements.VOID_ELEMENTS:
            return Ok(SelfClosedTag.fromElement(domEl, s, start, i + 1), i + 1)
        return Ok(StartTag.fromElement(domEl, s, start, i + 1), i + 1)

    if i >= length:
        m.die(f"Tag <{tagname}> wasn't closed at end of file.", lineNum=s.loc(start))
        return Err(start)

    # If I can, guess at what the 'garbage' is so I can display it.
    # Only look at next 20 chars, tho, so I don't spam the console.
    next20 = chars[i : i + 20]
    if ">" in next20 or " " in next20:
        garbageEnd = min(config.safeIndex(next20, ">", 20), config.safeIndex(next20, " ", 20))
        m.die(
            f"While trying to parse a <{tagname}> start tag, ran into some unparseable stuff ({next20[:garbageEnd]}).",
            lineNum=s.loc(i),
        )
    else:
        m.die(f"While trying to parse a <{tagname}> start tag, ran into some unparseable stuff.", lineNum=s.loc(i))
    return Err(start)


# Common HTML attributes that can never be Bikeshed shortcuts, allowing single-attr tags to skip
# `canonicalizeShortcuts()`. Invariant: every entry must stay disjoint from `ATTR_SHORTCUTS`,
# `config.dfnTypes`, `config.linkTypes`, and contextual attrs (`for`, `lt`, `data-lt`, `link-type`,
# `data-link-type`, `type`).
_NON_SHORTCUT_ATTRS = frozenset(
    (
        "class",
        "id",
        "href",
        "src",
        "style",
        "rel",
        "alt",
        "colspan",
        "rowspan",
        "role",
        "aria-label",
        "lang",
        "dir",
        "tabindex",
    ),
)


def canonicalizeShortcuts(tag: str, attrs: dict[str, str], s: Stream, start: int) -> None:
    """Rewrite Bikeshed shorthand attributes (like `export`, `for`, `lt`, and boolean dfn/link types) to canonical `bs-*`/`data-*` names in place."""
    if not attrs:
        return
    if len(attrs) == 1 and next(iter(attrs)) in _NON_SHORTCUT_ATTRS:
        return
    # NOTE: Ordering matters below — `ATTR_SHORTCUTS` renames (`ignore` -> `bs-ignore`,
    # `attribute-info` -> `bs-attribute-info`, etc.) and `dfnTypes` expansion (`data-dfn-type`)
    # must run before the contextual `for` checks at the bottom.
    toRename: list[tuple[str, str]] | None = None
    for oldAttr in attrs:
        if (newAttr := ATTR_SHORTCUTS.get(oldAttr)) is not None:
            if toRename is None:
                toRename = [(oldAttr, newAttr)]
            else:
                toRename.append((oldAttr, newAttr))
    if toRename is not None:
        for oldAttr, newAttr in toRename:
            attrs[newAttr] = attrs.pop(oldAttr)

    # Some of these attrs conflict with existing real attributes on some elements.
    # Instead, limit the search/transforms to the relevant elements.
    if tag in config.dfnElements:
        for dfnType, val in attrs.items():
            if dfnType in config.dfnTypes:
                if val == "":
                    del attrs[dfnType]
                    attrs["data-dfn-type"] = dfnType
                    break
                elif dfnType == "type" and val in config.dfnTypes:
                    m.die(
                        f"You used type={val}, which isn't valid. Instead use just {val} as a boolean attribute, or dfn-type={val}.",
                        lineNum=s.loc(start),
                    )
                    del attrs["type"]
                    break

    if tag in ("a", "l"):
        for linkType in attrs:
            if linkType in config.linkTypes:
                del attrs[linkType]
                attrs["data-link-type"] = linkType
                break

    if tag in ("a", "l", "bs-link"):
        if "link-type" in attrs:
            attrs["data-link-type"] = attrs.pop("link-type")
    else:
        if "link-type" in attrs:
            attrs["bs-link-type"] = attrs.pop("link-type")
        if "data-link-type" in attrs:
            attrs["bs-link-type"] = attrs.pop("data-link-type")

    if tag in config.dfnElements:
        if "lt" in attrs:
            attrs["data-lt"] = attrs.pop("lt")
    else:
        if "lt" in attrs:
            attrs["bs-lt"] = attrs.pop("lt")
        if "data-lt" in attrs:
            attrs["bs-lt"] = attrs.pop("data-lt")

    if tag in ("a", "l") and "for" in attrs:
        attrs["bs-link-for"] = attrs.pop("for")

    if (
        (tag == "dfn" and "bs-ignore" not in attrs)
        or (tag in ("h2", "h3", "h4", "h5", "h6") and "data-dfn-type" in attrs)
    ) and "for" in attrs:
        attrs["data-dfn-for"] = attrs.pop("for")

    if tag == "span" and ("bs-attribute-info" in attrs or "bs-dict-member-info" in attrs) and "for" in attrs:
        attrs["bs-for"] = attrs.pop("for")


def parseTagName(s: Stream, start: int) -> ResultT[str]:
    """Parse an HTML/XML tag name at `start` and return it lowercased."""
    chars = s.chars
    match = _ASCII_TAGNAME_RE.match(chars, start)
    if not match:
        return Err(start)
    end = match.end()
    length = s.length
    if end < length and chars[end] >= _MIN_NON_ASCII_NAME_CHAR:
        while end < length and preds.isTagnameChar(chars[end]):
            end += 1
    return Ok(chars[start:end].lower(), end)


def parseAttributeList(s: Stream, start: int) -> ResultT[dict[str, str]]:
    """Parse zero or more HTML attributes (and attribute-list macros) inside a start tag."""
    chars = s.chars
    length = s.length
    wsChars = preds.WHITESPACE_CHARS
    asciiAttrChars = preds.ASCII_ATTRNAME_CHARS
    asciiAttrMatch = _ASCII_ATTRNAME_RE.match
    minNonAscii = _MIN_NON_ASCII_NAME_CHAR
    rawHtml = s.config.rawHtml
    i = start
    while i < length and chars[i] in wsChars:
        i += 1
    attrs: dict[str, str] = {}
    while i < length:
        startAttr = i
        ch = chars[i]

        # Macros are allowed in attr list context, *if* they expand to an attribute list.
        if not rawHtml and ch == "[":
            macroAttrs, i, _ = macros.parseMacroToAttrs(s, i, parseAttributeList)
            if macroAttrs is None:
                break
            macroName = chars[startAttr:i]
            for k, v in macroAttrs.items():
                if k in attrs:
                    m.die(
                        f"Attribute '{k}', coming from the {macroName} macro, already exists on the element.",
                        lineNum=s.loc(startAttr),
                    )
                    continue
                attrs[k] = v
        else:
            # Fast path for common ASCII boolean attributes and entity-free quoted attributes;
            # non-ASCII names, unquoted values, and entity-containing values fall back to `parseAttribute()`.
            attrName: str | None = None
            attrValue = ""
            if ch in asciiAttrChars:
                match = asciiAttrMatch(chars, i)
                assert match is not None
                nameEnd = match.end()
                if nameEnd >= length or chars[nameEnd] < minNonAscii:
                    j = nameEnd
                    while j < length and chars[j] in wsChars:
                        j += 1
                    if j < length and chars[j] == "=":
                        j += 1
                        while j < length and chars[j] in wsChars:
                            j += 1
                        if j < length and (chars[j] == '"' or chars[j] == "'"):
                            qCh = chars[j]
                            vStart = j + 1
                            qEnd = chars.find(qCh, vStart)
                            if qEnd != -1 and chars.find("&", vStart, qEnd) == -1:
                                attrName = chars[i:nameEnd]
                                attrValue = chars[vStart:qEnd]
                                i = qEnd + 1
                    else:
                        attrName = chars[i:nameEnd]
                        i = nameEnd
            elif ch < minNonAscii or not preds.isAttrNameChar(ch):
                break
            if attrName is None:
                attr, i, _ = parseAttribute(s, i)
                if attr is None:
                    break
                attrName, attrValue = attr
            if attrName in attrs:
                if rawHtml:
                    # Per HTML5, keep the first occurrence of duplicate attributes in raw HTML mode.
                    wsStart = i
                    while i < length and chars[i] in wsChars:
                        i += 1
                    if i == wsStart:
                        break
                    continue
                m.die(f"Attribute '{attrName}' appears twice in the tag.", lineNum=s.loc(startAttr))
                return Err(start)
            if not rawHtml and "[" in attrValue:
                attrValue = macros.replaceMacrosInText(
                    text=attrValue,
                    s=s,
                    start=i,
                    context=f"attribute {attrName}='...'",
                )
            attrs[attrName] = attrValue

        wsStart = i
        while i < length and chars[i] in wsChars:
            i += 1
        if i == wsStart:
            # We're definitely done, just see if it should be an error or not.
            if i >= length:
                # At the end of a macro, most likely
                # (or the doc ended with an unclosed tag, so I'll catch that later)
                break
            if chars[i] in ("/", ">"):
                # End of a tag
                break
            m.die(
                f"Expected whitespace between attributes. ({chars[startAttr : i + 5]}...)",
                lineNum=s.loc(i),
            )
            break
    return Ok(attrs, i)


def parseAttribute(s: Stream, start: int) -> ResultT[tuple[str, str]]:
    """Parse a single HTML attribute (`name` or `name=value`) at `start`."""
    chars = s.chars
    length = s.length
    match = _ASCII_ATTRNAME_RE.match(chars, start)
    i = match.end() if match else start
    if i < length and chars[i] >= _MIN_NON_ASCII_NAME_CHAR:
        while i < length and preds.isAttrNameChar(chars[i]):
            i += 1
    if i == start:
        return Err(start)

    # Committed to an attribute

    attrName = chars[start:i]
    endOfName = i
    wsChars = preds.WHITESPACE_CHARS
    while i < length and chars[i] in wsChars:
        i += 1
    if i < length and chars[i] == "=":
        i += 1
    else:
        return Ok((attrName, ""), endOfName)

    # Now committed to a value too

    while i < length and chars[i] in wsChars:
        i += 1

    if i < length and (chars[i] == '"' or chars[i] == "'"):
        attrValue, i, _ = parseQuotedAttrValue(s, i)
    else:
        attrValue, i, _ = parseUnquotedAttrValue(s, i)
    if attrValue is None:
        m.die(f"Garbage after {attrName}=.", lineNum=s.loc(i))
        return Err(start)

    return Ok((attrName, attrValue), i)


def parseQuotedAttrValue(s: Stream, start: int) -> ResultT[str]:
    """Parse a single- or double-quoted HTML attribute value, normalizing character references."""
    chars = s.chars
    endChar = chars[start]
    i = start + 1
    endIndex = chars.find(endChar, i)
    if endIndex == -1:
        m.die("Quoted attribute was never closed", lineNum=s.loc(start))
        return Err(start)
    ampIndex = chars.find("&", i, endIndex)
    if ampIndex == -1:
        return Ok(chars[i:endIndex], endIndex + 1)
    val = chars[i:ampIndex]
    while True:
        ch, i, _ = parseCharRef(s, ampIndex, context=CharRefContext.Attr)
        if ch is None:
            val += "&"
            i = ampIndex + 1
        else:
            val += printChAsCharRef(ch)
        # Re-find the closing quote if a `&bs";` / `&bs';` escape consumed the previous `endIndex`.
        if i > endIndex:
            endIndex = chars.find(endChar, i)
            if endIndex == -1:
                m.die("Quoted attribute was never closed", lineNum=s.loc(start))
                return Err(start)
        ampIndex = chars.find("&", i, endIndex)
        if ampIndex == -1:
            return Ok(val + chars[i:endIndex], endIndex + 1)
        val += chars[i:ampIndex]


def parseUnquotedAttrValue(s: Stream, start: int) -> ResultT[str]:
    """Parse an unquoted HTML attribute value up to whitespace or `>`, normalizing character references."""
    i = start
    val = ""
    while match := _UNQUOTED_ATTR_STOP_RE.search(s.chars, i):
        stopIndex = match.start()
        ch = s.chars[stopIndex]
        if ch == ">" or ch in preds.WHITESPACE_CHARS:
            val += s.chars[i:stopIndex]
            i = stopIndex
            break
        if ch in "\"'<`":
            m.die(
                f"Character {ch} (at {s.loc(stopIndex)}) is invalid in unquoted attribute values.",
                lineNum=s.loc(start),
            )
            return Err(start)
        # Otherwise ch == "&"
        val += s.chars[i:stopIndex]
        ref, i, _ = parseCharRef(s, stopIndex, context=CharRefContext.Attr)
        if ref is None:
            val += "&"
            i = stopIndex + 1
        else:
            val += printChAsCharRef(ref)
    else:
        val += s.chars[i:]
        i = s.length
    if i == start:
        m.die("Missing attribute value.", lineNum=s.loc(start))
        return Err(start)
    return Ok(val, i)


def printChAsCharRef(ch: str | SafeText) -> str:
    """
    * If passed a str (which should have been the value of a char ref),
        prints it back into char refs for normalization purposes.
        (Sometimes more than one, as some char refs are multi-char.)
    * If passed a SafeText (which should have been the result of a *failed*
        char ref parsing, giving some portion of the bad char ref),
        just stringifies it, since that'll give an escaped & at least.
    """
    if isinstance(ch, str):
        return "".join(f"&#{ord(x)};" for x in ch)
    else:
        return str(ch)


class CharRefContext(Enum):
    """Parsing context controlling whether `&name=` is left unparsed as a query parameter."""

    Attr = "Attr"
    NonAttr = "NonAttr"
    DatablockPre = "DatablockPre"


def parseCharRef(s: Stream, start: int, context: CharRefContext) -> ResultT[str | SafeText]:
    """Parse an HTML named/numeric or Bikeshed `&bs...;` character reference at `start`."""
    if s[start] != "&":
        return Err(start)
    i = start + 1

    if s.slice(i, i + 2) == "bs":
        bsEscape, endI, _ = s.skipToSameLine(i, ";")
        if bsEscape is None:
            m.die(
                "Saw the start of an &bs...; escape, but couldn't find the ending semicolon. If this wasn't intended, escape the & with &amp;",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, start + 3), start + 3)
        i = endI + 1
        if len(bsEscape) == 3 and bsEscape[2] in "`~!@#$%^&*()-_=+[]{}\\|:'\"<>,./?":
            return Ok(bsEscape[2], i)
        elif len(bsEscape) == 2 and s.slice(start, start + 5) == "&bs;;":
            # handling &bs;; to escape a semicolon...
            return Ok(";", i + 1)
        elif bsEscape == "bs<<":
            return Ok("«", i)
        elif bsEscape == "bs>>":
            return Ok("»", i)
        elif bsEscape == "bs->":
            return Ok("→", i)
        else:
            m.die(
                f"&{bsEscape}; isn't a valid Bikeshed character reference. See <https://speced.github.io/bikeshed/#bs-charref>.",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, i), i)
    elif preds.isASCIIAlphanum(s[i]):
        i += 1
        while preds.isASCIIAlphanum(s[i]):
            i += 1
        if s[i] == "=":
            if context is CharRefContext.Attr or context is CharRefContext.DatablockPre:
                # HTML allows you to write <a href="?foo&bar=baz">
                # without escaping the ampersand, even if it matches
                # a named charRef so long as there's an `=` after it.
                return Err(start)
            elif context is CharRefContext.NonAttr:
                pass
            else:
                t.assert_never(context)
        if s[i] != ";":
            m.die(f"Character reference '{s.slice(start, i)}' didn't end in ;.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        i += 1
        ref = s.slice(start, i)
        if (resolved := charRefs.get(ref)) is None:
            m.die(f"'{ref} isn't a valid character reference.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        return Ok(resolved, i)
    elif s[i] == "#":
        i += 1
        isHex = s[i] in ("x", "X")
        if isHex:
            i += 1
        numStart = i
        digitPred = preds.isHexDigit if isHex else preds.isDigit
        while digitPred(s[i]):
            i += 1
        if i == numStart:
            kind = "hex" if isHex else "decimal"
            m.die(
                f"Saw the start of a {kind} char ref ({s.slice(start, i)}), but no {kind} digits follow it.",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, i), i)
        if s[i] != ";":
            m.die(f"Char ref '{s.slice(start, i)}' didn't end in ;.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        cp = int(s.slice(numStart, i), 16 if isHex else 10)
        i += 1
        if cp == 0:
            m.die("Char refs can't resolve to U+0000 NULL.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if cp > 0x10FFFF:
            m.die(f"Char ref '{s.slice(start, i)}' is outside of Unicode.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if 0xD800 <= cp <= 0xDFFF:
            m.die(f"Char ref '{s.slice(start, i)}' is a lone surrogate.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if preds.isNoncharacter(cp):
            m.die(f"Char ref '{s.slice(start, i)}' is a non-character.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if cp == 0xD or (preds.isControl(cp) and not preds.isWhitespace(cp)):
            m.die(f"Char ref '{s.slice(start, i)}' is a control character.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        return Ok(chr(cp), i)
    else:
        return Err(start)


def parseEndTag(s: Stream, start: int) -> ResultT[EndTag]:
    """Parse an HTML closing tag (`</tag>`) at `start`."""
    chars = s.chars
    length = s.length
    if start + 1 >= length or chars[start] != "<" or chars[start + 1] != "/":
        return Err(start)
    i = start + 2

    # Fast path for standard ASCII closing tags (`</tag>`).
    match = _ASCII_TAGNAME_RE.match(chars, i)
    if match is not None:
        end = match.end()
        if end < length and chars[end] == ">":
            tagname = chars[i:end].lower()
            if tagname not in elements.VOID_ELEMENTS:
                return Ok(EndTag.fromParts(s, start, end + 1, tagname), end + 1)

    # committed now

    if i < length and chars[i] == ">":
        m.die("Missing end tag name. (Got </>.)", lineNum=s.loc(start))
        return Err(start)
    if i >= length:
        m.die("Hit EOF in the middle of an end tag.", lineNum=s.loc(start))
        return Err(start)
    tagnameOpt, i, _ = parseTagName(s, i)
    if tagnameOpt is None:
        m.die("Garbage in an end tag.", lineNum=s.loc(start))
        return Err(start)
    if tagnameOpt in elements.VOID_ELEMENTS:
        m.die(f"Saw an end tag </{tagnameOpt}> for a void element.", lineNum=s.loc(start))
        return Err(start)
    if i >= length:
        m.die(f"Hit EOF in the middle of an end tag </{tagnameOpt}>.", lineNum=s.loc(start))
        return Err(start)
    if s.config.rawHtml:
        wsChars = preds.WHITESPACE_CHARS
        while i < length and chars[i] in wsChars:
            i += 1
    if i >= length or chars[i] != ">":
        m.die(f"Garbage after the tagname in </{tagnameOpt}>.", lineNum=s.loc(start))
        return Err(start)
    i += 1
    return Ok(EndTag(s=s, start=start, end=i, tag=tagnameOpt), i)


def parseComment(s: Stream, start: int) -> ResultT[Comment]:
    """Parse an HTML `<!-- ... -->` comment at `start`."""
    if s.slice(start, start + 2) != "<!":
        return Err(start)
    i = start + 2

    # committed
    if s.slice(i, i + 2) != "--":
        m.die(f"Malformed HTML comment '{s.slice(start, start+10)}'.", lineNum=s.loc(start))
        return Err(start)
    i += 2

    dataStart = i
    match = _COMMENT_END_RE.search(s.chars, i)
    if match is None:
        m.die("Hit EOF in the middle of a comment.", lineNum=s.loc(start))
        return Err(start)
    if match.group(1):
        m.die("Malformed comment - don't use a ! at the end.", lineNum=s.loc(start))
        return Err(start)
    end = match.end()
    return Ok(Comment.fromStream(s, start, end, s.slice(dataStart, match.start())), end)


def parseDoctype(s: Stream, start: int) -> ResultT[Doctype]:
    """Parse an HTML `<!doctype ...>` declaration, rejecting non-leading doctypes in Bikeshed markup."""
    if s.slice(start, start + 2) != "<!":
        return Err(start)
    if s.slice(start + 2, start + 9).lower() != "doctype":
        return Err(start)
    endIndex = s.chars.find(">", start + 9)
    if endIndex == -1:
        m.die("Hit EOF in the middle of a doctype.", lineNum=s.loc(start))
        end = len(s)
    else:
        end = endIndex + 1
        # Check `startLine`/`colOffset` too because blockquote/macro substreams begin at local offset 0 mid-document.
        if start != 0 or s.startLine != 1 or s.colOffset(0) != 0:
            if _SVG_DOCTYPE_RE.match(s.slice(start + 9, endIndex)):
                m.die(
                    "Inline SVG fragments must not include a doctype or processing instruction.",
                    lineNum=s.loc(start),
                )
            else:
                m.die("Bikeshed markup does not use a doctype.", lineNum=s.loc(start))
    node = Doctype.fromStream(s, start, end, s.slice(start, end))
    return Ok(node, end)


def peekHtmlTagAt(s: Stream, cStart: int, lineEnd: int) -> HtmlTagPeek | None:
    """Read-only peek returning `HtmlTagPeek(isClose, lowerTagName, afterName)` if `cStart` begins an HTML tag, else `None`."""
    chars = s.chars
    if cStart >= lineEnd or chars[cStart] != "<":
        return None
    match = _HTML_TAG_PEEK_RE.match(chars, cStart)
    if match is None:
        return None
    afterName = match.end()
    if afterName >= s.length:
        return None
    isClose = bool(match.group(1))
    nextCh = chars[afterName]
    if isClose:
        closePos = skipHws(chars, afterName, lineEnd)
        if closePos >= lineEnd or chars[closePos] != ">":
            return None
    else:
        if nextCh not in _TAG_PEEK_FOLLOW_CHARS:
            return None
        # Avoid mistaking <org/repo#123> repository links for HTML tags.
        if nextCh == "/":
            gt = chars.find(">", afterName, lineEnd)
            if gt != -1 and "#" in chars[afterName:gt]:
                return None
    return HtmlTagPeek(isClose, match.group(2).lower(), afterName)


def trySkipCommentOrDoctypeAt(
    s: Stream,
    cStart: int,
    *,
    peekOnly: bool = False,
) -> int | None:
    """If `cStart` (already past leading whitespace) starts a standalone Comment or Doctype line, return the index after its trailing newline."""
    chars = s.chars
    length = s.length
    if cStart + 1 >= length or chars[cStart] != "<" or chars[cStart + 1] != "!":
        return None
    if chars.startswith("<!--", cStart):
        match = _COMMENT_END_RE.search(chars, cStart + 4)
        if match is None or match.group(1):
            return None
        afterComment = match.end()
        afterLineEnd = findLineEnd(s, afterComment)
        if skipHws(chars, afterComment, afterLineEnd) == afterLineEnd:
            return nextLinePos(afterLineEnd, length)
        return None
    if chars[cStart : cStart + 9].lower() == "<!doctype":
        gtIdx = chars.find(">", cStart + 9)
        if gtIdx == -1:
            return None
        afterDt = gtIdx + 1
        afterLineEnd = findLineEnd(s, afterDt)
        if skipHws(chars, afterDt, afterLineEnd) == afterLineEnd:
            if not peekOnly:
                # Invoked solely to report invalid/non-leading/SVG doctype errors.
                parseDoctype(s, cStart)
            return nextLinePos(afterLineEnd, length)
    return None


def trySkipCommentOrDoctypeLine(
    s: Stream,
    lineStart: int,
    *,
    peekOnly: bool = False,
) -> int | None:
    """If `lineStart` is a standalone single Comment or Doctype line (possibly multi-line), return the index after its trailing newline."""
    lineEnd = findLineEnd(s, lineStart)
    cStart = skipHws(s.chars, lineStart, lineEnd)
    return trySkipCommentOrDoctypeAt(s, cStart, peekOnly=peekOnly)


def parseRawElementToEnd(s: Stream, start: int, tag: str) -> OkT[str]:
    """Read raw `<script>`, `<style>`, or `<xmp>` contents from `start` through `</tag>` (or EOF)."""
    endTag = f"</{tag}>"
    i = s.chars.find(endTag, start)
    if i == -1:
        article = "an" if tag == "xmp" else "a"
        m.die(f"Hit EOF in the middle of {article} <{tag}>.", lineNum=s.loc(start))
        return Ok(s.slice(start, None), len(s))
    return Ok(s.slice(start, i), i + len(endTag))


def _skipFencedCodeBlockInScan(chars: str, length: int, fence: str, afterFence: int) -> int:
    """Advance past a fenced code block starting with `fence` if closed; otherwise return `afterFence`."""
    lineEnd = chars.find("\n", afterFence)
    if lineEnd == -1:
        return afterFence
    if "`" in chars[afterFence:lineEnd]:
        return afterFence
    fenceChar = fence[0]
    scanPos = lineEnd + 1
    while scanPos < length:
        nextLineEnd = chars.find("\n", scanPos)
        if nextLineEnd == -1:
            nextLineEnd = length
        cPos = skipHws(chars, scanPos, nextLineEnd)
        if chars.startswith(fence, cPos):
            fEnd = cPos + len(fence)
            while fEnd < nextLineEnd and chars[fEnd] == fenceChar:
                fEnd += 1
            return fEnd
        scanPos = nextLineEnd + 1
    # Unclosed fence: resume after the opener so `parseBsMacroToEnd` still finds a later `</bs-macro>`.
    return afterFence


def _scanTagEndAndOpaqueAttr(chars: str, length: int, pos: int) -> tuple[int, bool, bool]:
    """Advance past a start tag's attribute list and closing `>`, returning `(afterGt, isSelfClosed, hasOpaqueAttr)`."""
    hasOpaqueAttr = False
    while pos < length:
        while pos < length and chars[pos] in " \t\n\r\f":
            pos += 1
        if pos >= length:
            return pos, False, hasOpaqueAttr
        ch = chars[pos]
        if ch == ">":
            return pos + 1, False, hasOpaqueAttr
        if ch == "/":
            if pos + 1 < length and chars[pos + 1] == ">":
                return pos + 2, True, hasOpaqueAttr
            pos += 1
            continue
        nameStart = pos
        while pos < length and chars[pos] not in " \t\n\r\f=/>":
            pos += 1
        if pos == nameStart:
            pos += 1
            continue
        if chars[nameStart:pos].lower() in ("bs-opaque", "data-opaque"):
            hasOpaqueAttr = True
        while pos < length and chars[pos] in " \t\n\r\f":
            pos += 1
        if pos < length and chars[pos] == "=":
            pos += 1
            while pos < length and chars[pos] in " \t\n\r\f":
                pos += 1
            if pos < length and chars[pos] in ('"', "'"):
                quote = chars[pos]
                qEnd = chars.find(quote, pos + 1)
                pos = length if qEnd == -1 else qEnd + 1
            else:
                while pos < length and chars[pos] not in " \t\n\r\f>":
                    pos += 1
    return pos, False, hasOpaqueAttr


def _skipOpaqueTagInScan(chars: str, length: int, start: int, tagName: str) -> int:
    """Advance past the matching `</tagName>` for an opaque element opened at `start`, or return `start` if unclosed."""
    if rawCloseRe := _BS_MACRO_RAW_CLOSE_RES.get(tagName):
        closeMatch = rawCloseRe.search(chars, start)
        return closeMatch.end() if closeMatch is not None else start
    scanRe = _BS_MACRO_OPAQUE_SCAN_RES.get(tagName)
    if scanRe is None:
        scanRe = re.compile(rf"<!--|<(/?){re.escape(tagName)}(?=[\t\n\x0c />])", re.I)
        _BS_MACRO_OPAQUE_SCAN_RES[tagName] = scanRe
    depth = 1
    pos = start
    while True:
        match = scanRe.search(chars, pos)
        if match is None:
            return start
        if match.group(0) == "<!--":
            endComment = chars.find("-->", match.end())
            if endComment == -1:
                return start
            pos = endComment + 3
        elif match.group(1):
            gt = chars.find(">", match.end())
            if gt == -1:
                return start
            depth -= 1
            pos = gt + 1
            if depth == 0:
                return pos
        else:
            afterGt, isSelfClosed, _ = _scanTagEndAndOpaqueAttr(chars, length, match.end())
            if not isSelfClosed:
                depth += 1
            pos = afterGt


def parseBsMacroToEnd(s: Stream, start: int, startTag: StartTag) -> ResultT[str]:
    """Read a `<bs-macro>` body from `start` through its matching `</bs-macro>`, skipping comments, opaque elements, and code fences."""
    chars = s.chars
    length = s.length
    opaqueTags = s.openEls.opaqueTags
    depth = 1
    pos = start
    while True:
        match = _BS_MACRO_SCAN_RE.search(chars, pos)
        if match is None:
            m.die("<bs-macro> element was never closed.", lineNum=startTag.loc)
            return Err(start)
        tok = match.group(0).lower()
        if tok == "<!--":
            endComment = chars.find("-->", match.end())
            if endComment == -1:
                m.die("<bs-macro> element was never closed.", lineNum=startTag.loc)
                return Err(start)
            pos = endComment + 3
        elif tok == "</bs-macro>":
            depth -= 1
            if depth == 0:
                return Ok(s.slice(start, match.start()), match.end())
            pos = match.end()
        elif (fence := match.group("fence")) is not None:
            pos = _skipFencedCodeBlockInScan(chars, length, fence, match.end())
        else:
            tagName = match.group("tag").lower()
            afterGt, isSelfClosed, hasOpaqueAttr = _scanTagEndAndOpaqueAttr(chars, length, match.end())
            if tagName == "bs-macro":
                if not isSelfClosed:
                    depth += 1
                pos = afterGt
            elif (
                (tagName in opaqueTags or hasOpaqueAttr) and not isSelfClosed and tagName not in elements.VOID_ELEMENTS
            ):
                pos = _skipOpaqueTagInScan(chars, length, afterGt, tagName)
            else:
                pos = afterGt


def parseTitleToEnd(s: Stream, start: int) -> ResultT[str]:
    """Read `<title>` contents through `</title>`, normalizing HTML character references and expanding text macros."""
    i = start
    val = ""
    startSeg = i
    while True:
        if s.eof(i):
            m.die("Hit EOF while the document's <title> was still open.", lineNum=s.loc(start))
            return Err(start)
        elif s.slice(i, i + 8) == "</title>":
            val += s.slice(startSeg, i)
            break
        elif s[i] == "&":
            startRef = i
            ch, i, _ = parseCharRef(s, i, context=CharRefContext.NonAttr)
            if ch is None:
                i += 1
                continue
            val += s.slice(startSeg, startRef) + printChAsCharRef(ch)
            startSeg = i
            continue
        elif s[i] == "[":
            startMacro = i
            text, i, _ = macros.parseMacroToText(s, i)
            if text is None:
                i += 1
                continue
            val += s.slice(startSeg, startMacro) + text
            startSeg = i
            continue
        else:
            i += 1
    return Ok(val, i + 8)


def parseDatablockPreToEnd(s: Stream, start: int) -> ResultT[str]:
    """Read a datablock `<pre>` body through `</pre>`, normalizing named HTML entities to numeric ones for `unescapeHtml()`/`TreeBuilder`."""
    i = start
    val = ""
    startSeg = i
    while True:
        match = _DATABLOCK_PRE_STOP_RE.search(s.chars, i)
        if match is None:
            m.die("Hit EOF in the middle of a <pre> datablock.", lineNum=s.loc(start))
            return Err(start)
        i = match.start()
        if match.group(0) == "</pre>":
            val += s.slice(startSeg, i)
            return Ok(val, i + 6)
        startRef = i
        ch, i, _ = parseCharRef(s, i, context=CharRefContext.DatablockPre)
        if ch is None:
            i += 1
            continue
        val += s.slice(startSeg, startRef) + printChAsCharRef(ch)
        startSeg = i


def isMetadataBlock(startTag: StartTag) -> bool:
    """Return True if `startTag` is a `<pre class=metadata>` or `<xmp class=metadata>` opener."""
    if startTag.tag not in ("pre", "xmp"):
        return False
    return "metadata" in startTag.getClasses()


def parseMetadataBlockToEnd(s: Stream, start: int, startTag: StartTag, i: int) -> ResultT[RawElement]:
    """Consume an unindented `<pre/xmp class=metadata>` block through its closing tag."""
    if start != s.currentLineStart(start) or s.col(start) != 1:
        # Metadata blocks must have their start/end tags
        # on the left margin, completely unindented.
        return Err(start)
    line, i, _ = s.skipToNextLine(i)
    if line.strip() != "":
        m.die("Significant text on the same line as the metadata start tag isn't allowed.", lineNum=s.loc(start))
    contents = line
    endPattern = _METADATA_PRE_END_RE if startTag.tag == "pre" else _METADATA_XMP_END_RE
    while True:
        if s.eof(i):
            m.die("Hit EOF while trying to parse a metadata block.", lineNum=s.loc(start))
            break
        line, i, _ = s.skipToNextLine(i)
        match = endPattern.match(line)
        if not match:
            contents += line
            continue
        # Hit the end tag
        # Back up one char so we're actually ending at the end
        # of the construct, rather than on the next line.
        if line.endswith("\n"):
            i -= 1
        if match.group(1).strip() != "":
            m.die("Significant text on the same line as the metadata end tag isn't allowed.", lineNum=s.loc(i))
        break

    el = RawElement.fromStream(s, start, i, startTag, contents)
    return Ok(el, i)
