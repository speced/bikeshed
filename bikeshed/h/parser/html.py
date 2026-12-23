"""HTML lexical and tag-level parsing: tags, attributes, char refs, comments, doctypes, lookahead, and raw element bodies."""

from __future__ import annotations

import re
import unicodedata
from enum import Enum

from ... import t
from .. import elements
from ..tree import Element
from . import macros, preds
from .indents import findLineEnd, nextLinePos, skipHws
from .nodes import (
    Comment,
    Doctype,
    EndTag,
    ParserNode,
    SafeText,
    SelfClosedTag,
    StartTag,
    buildElementFromRawAttrs,
)
from .preds import charRefs
from .result import Err, Ok
from .shortcuts import canonicalizeShortcuts
from .stream import Stream

if t.TYPE_CHECKING:
    from ...messages import MessagesState
    from .result import OkT, ResultT


_ASCII_TAGNAME_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9._-]*")
_HTML_TAG_PEEK_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9._-]*)")
_ASCII_ATTRNAME_RE = re.compile(r"[a-zA-Z0-9._:-]+")
# U+00B7 (MIDDLE DOT) is the lowest non-ASCII XML NameChar accepted by `preds.isTagnameChar()`,
# so any char below it not matched by the ASCII regex cannot extend a tag or attribute name.
_MIN_NON_ASCII_NAME_CHAR = "\xb7"
# Characters allowed immediately after an opening tag name in `peekHtmlTagAt()` (`[` starts an attr-list macro).
_TAG_PEEK_FOLLOW_CHARS = frozenset(" \t\n\x0c>/[")
_CURLY_QUOTES = frozenset("\u2018\u2019\u201c\u201d")
_UNQUOTED_ATTR_STOP_RE = re.compile(r"[\t\n\x0c >\"'<`&\u2018\u2019\u201c\u201d]")
_COMMENT_END_RE = re.compile(r"--(!?)>")
_SVG_DOCTYPE_RE = re.compile(r"\s+svg(?:$|[^\w-])", re.I)
_DATABLOCK_PRE_STOP_RE = re.compile(r"</pre>|&")


class HtmlTagPeek(t.NamedTuple):
    """Read-only peek result from `peekHtmlTagAt()`."""

    isClose: bool
    tagName: str
    afterName: int


def parseStartTag(
    s: Stream,
    start: int,
    parseRepoLink: t.Callable[[Stream, int, str, int], ResultT[list[ParserNode]]] | None = None,
    *,
    parseAutolink: t.Callable[[Stream, int], ResultT[list[ParserNode]]] | None = None,
    reporter: MessagesState,
) -> ResultT[StartTag | SelfClosedTag | list[ParserNode]]:
    """Parse an HTML start tag (or void/self-closed tag, `<org/repo#123>` repo link, or Markdown autolink) at `start`."""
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

    nameEnd = i
    wsChars = preds.WHITESPACE_CHARS
    if i < length and (chars[i] in wsChars or chars[i] == "["):
        attrs, i, _ = parseAttributeList(s, i, reporter=reporter)
        if attrs is None:
            return Err(start)
        while i < length and chars[i] in wsChars:
            i += 1
    else:
        attrs = {}

    if i < length and chars[i] == "/" and i + 1 < length and chars[i + 1] == ">":
        if (
            tagname in ("br", "link", "meta")
            or preds.isXMLishTagname(tagname)
            or (s.config.rawHtml and tagname in elements.VOID_ELEMENTS)
        ):
            if attrs and not s.config.rawHtml:
                canonicalizeShortcuts(tagname, attrs, s, start)
            domEl = buildElementFromRawAttrs(tagname, attrs) if attrs else Element.newEmpty(tagname)
            return Ok(SelfClosedTag.fromElement(domEl, s, start, i + 2), i + 2)
        elif tagname in elements.VOID_ELEMENTS:
            reporter.die(f"Void element (<{tagname}>) with a spurious trailing /.", lineNum=s.loc(start))
            i += 1
            # Skip past and handle it normally
        else:
            hint = ""
            if i >= nameEnd + 4 and chars[i - 3 : i] == "for" and chars[i - 4] in wsChars:
                hint = " (Did you mean for=/?)"
            reporter.die(
                f"Invalid use of self-closing syntax (trailing / on start tag) on a non-XML element (<{tagname}>).{hint}",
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
        reporter.die(f"Tag <{tagname}> wasn't closed at end of file.", lineNum=s.loc(start))
        return Err(start)

    # A letter-starting CommonMark URI/email autolink can never have `>`, whitespace, `[`, or `/>`
    # immediately after its tag-name prefix, so checking here adds zero cost to valid HTML start tags.
    if (
        i == nameEnd
        and parseAutolink is not None
        and s.config.markdownInline
        and not s.config.rawHtml
        and not s.inOpaqueElement()
    ):
        autolink, autolinkEnd, _ = parseAutolink(s, start)
        if autolink is not None:
            return Ok(autolink, autolinkEnd)

    _reportStartTagError(s, start, nameEnd, tagname, i, reporter=reporter)
    return Err(start)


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


def _attrsNoMacros(attrs: dict[str, str], parentNoMacros: bool) -> bool:
    """Return True if macro expansion is suppressed for a tag's own attributes."""
    if "bs-no-macros" in attrs or "data-no-macros" in attrs:
        return True
    if "bs-macros" in attrs:
        return False
    return parentNoMacros


def parseAttributeList(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[dict[str, str]]:
    """Parse zero or more HTML attributes (and attribute-list macros) inside a start tag."""
    chars = s.chars
    length = s.length
    wsChars = preds.WHITESPACE_CHARS
    asciiAttrChars = preds.ASCII_ATTRNAME_CHARS
    asciiAttrMatch = _ASCII_ATTRNAME_RE.match
    minNonAscii = _MIN_NON_ASCII_NAME_CHAR
    rawHtml = s.config.rawHtml
    noMacros = s.inNoMacrosElement()
    i = start
    while i < length and chars[i] in wsChars:
        i += 1
    attrs: dict[str, str] = {}
    pendingMacroAttrs: list[tuple[str, int]] | None = None
    while i < length:
        startAttr = i
        ch = chars[i]

        # Macros are allowed in attr list context, *if* they expand to an attribute list.
        if not rawHtml and ch == "[" and not _attrsNoMacros(attrs, noMacros):
            macroAttrs, i, _ = macros.parseMacroToAttrs(
                s,
                i,
                lambda subS, subI: parseAttributeList(subS, subI, reporter=reporter),
            )
            if macroAttrs is None:
                break
            macroName = chars[startAttr:i]
            for k, v in macroAttrs.items():
                if k in attrs:
                    reporter.die(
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
                attr, i, _ = parseAttribute(s, i, reporter=reporter)
                if attr is None:
                    # `ch` was already verified to be an attr-name char, so `parseAttribute()`
                    # committed to `name=` and already reported the specific value error.
                    return Err(i)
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
                reporter.die(f"Attribute '{attrName}' appears twice in the tag.", lineNum=s.loc(startAttr))
                return Err(start)
            if not rawHtml and "[" in attrValue:
                if pendingMacroAttrs is None:
                    pendingMacroAttrs = []
                pendingMacroAttrs.append((attrName, i))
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
            _reportAfterAttrError(s, startAttr, i, reporter=reporter)
            return Err(i)
    if pendingMacroAttrs is not None and not _attrsNoMacros(attrs, noMacros):
        for attrName, pos in pendingMacroAttrs:
            attrs[attrName] = macros.replaceMacrosInText(
                text=attrs[attrName],
                s=s,
                start=pos,
                context=f"attribute {attrName}='...'",
            )
    return Ok(attrs, i)


def parseAttribute(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[tuple[str, str]]:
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
        attrValue, i, _ = parseQuotedAttrValue(s, i, attrName=attrName, reporter=reporter)
    else:
        attrValue, i, _ = parseUnquotedAttrValue(s, i, attrName=attrName, reporter=reporter)
    if attrValue is None:
        return Err(start)

    return Ok((attrName, attrValue), i)


def parseQuotedAttrValue(s: Stream, start: int, *, attrName: str, reporter: MessagesState) -> ResultT[str]:
    """Parse a single- or double-quoted HTML attribute value, normalizing character references."""
    chars = s.chars
    endChar = chars[start]
    i = start + 1
    endIndex = chars.find(endChar, i)
    if endIndex == -1:
        _reportUnclosedQuotedAttr(s, start, endChar, attrName, reporter=reporter)
        return Err(start)
    ampIndex = chars.find("&", i, endIndex)
    if ampIndex == -1:
        return Ok(chars[i:endIndex], endIndex + 1)
    val = chars[i:ampIndex]
    while True:
        ch, i, _ = parseCharRef(s, ampIndex, context=CharRefContext.Attr, reporter=reporter)
        if ch is None:
            val += "&"
            i = ampIndex + 1
        else:
            val += printChAsCharRef(ch)
        # Re-find the closing quote if a `&bs";` / `&bs';` escape consumed the previous `endIndex`.
        if i > endIndex:
            endIndex = chars.find(endChar, i)
            if endIndex == -1:
                _reportUnclosedQuotedAttr(s, start, endChar, attrName, reporter=reporter)
                return Err(start)
        ampIndex = chars.find("&", i, endIndex)
        if ampIndex == -1:
            return Ok(val + chars[i:endIndex], endIndex + 1)
        val += chars[i:ampIndex]


def parseUnquotedAttrValue(s: Stream, start: int, *, attrName: str, reporter: MessagesState) -> ResultT[str]:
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
            _reportBadUnquotedAttrChar(s, start, stopIndex, ch, attrName, reporter=reporter)
            return Err(start)
        if ch in _CURLY_QUOTES:
            if not s.config.rawHtml:
                _reportBadUnquotedAttrChar(s, start, stopIndex, ch, attrName, reporter=reporter)
                return Err(start)
            val += s.chars[i : stopIndex + 1]
            i = stopIndex + 1
            continue
        # Otherwise ch == "&"
        val += s.chars[i:stopIndex]
        ref, i, _ = parseCharRef(s, stopIndex, context=CharRefContext.Attr, reporter=reporter)
        if ref is None:
            val += "&"
            i = stopIndex + 1
        else:
            val += printChAsCharRef(ref)
    else:
        val += s.chars[i:]
        i = s.length
    if i == start:
        if start >= s.length:
            reporter.die(f"Hit EOF while expecting a value for attribute '{attrName}'.", lineNum=s.loc(start))
        else:
            reporter.die(f"Missing value after '{attrName}=' (saw '>').", lineNum=s.loc(start))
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


def parseCharRef(
    s: Stream,
    start: int,
    context: CharRefContext,
    *,
    reporter: MessagesState,
) -> ResultT[str | SafeText]:
    """Parse an HTML named/numeric or Bikeshed `&bs...;` character reference at `start`."""
    if s[start] != "&":
        return Err(start)
    i = start + 1

    if s.slice(i, i + 2) == "bs":
        bsEscape, endI, _ = s.skipToSameLine(i, ";")
        if bsEscape is None:
            reporter.die(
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
            reporter.die(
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
            reporter.die(f"Character reference '{s.slice(start, i)}' didn't end in ;.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        i += 1
        ref = s.slice(start, i)
        if (resolved := charRefs.get(ref)) is None:
            reporter.die(f"'{ref}' isn't a valid character reference.", lineNum=s.loc(start))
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
            reporter.die(
                f"Saw the start of a {kind} char ref ({s.slice(start, i)}), but no {kind} digits follow it.",
                lineNum=s.loc(start),
            )
            return Ok(SafeText.fromStream(s, start, i), i)
        if s[i] != ";":
            reporter.die(f"Char ref '{s.slice(start, i)}' didn't end in ;.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        cp = int(s.slice(numStart, i), 16 if isHex else 10)
        i += 1
        if cp == 0:
            reporter.die("Char refs can't resolve to U+0000 NULL.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if cp > 0x10FFFF:
            reporter.die(f"Char ref '{s.slice(start, i)}' is outside of Unicode.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if 0xD800 <= cp <= 0xDFFF:
            reporter.die(f"Char ref '{s.slice(start, i)}' is a lone surrogate.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if preds.isNoncharacter(cp):
            reporter.die(f"Char ref '{s.slice(start, i)}' is a non-character.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        if cp == 0xD or (preds.isControl(cp) and not preds.isWhitespace(cp)):
            reporter.die(f"Char ref '{s.slice(start, i)}' is a control character.", lineNum=s.loc(start))
            return Ok(SafeText.fromStream(s, start, i), i)
        return Ok(chr(cp), i)
    else:
        return Err(start)


def parseEndTag(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[EndTag]:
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
        reporter.die("Missing end tag name. (Got </>.)", lineNum=s.loc(start))
        return Err(start)
    if i >= length:
        reporter.die("Hit EOF in the middle of an end tag.", lineNum=s.loc(start))
        return Err(start)
    tagnameOpt, i, _ = parseTagName(s, i)
    if tagnameOpt is None:
        ch = chars[i]
        snippet = _errorSnippet(chars, start, stopAtWs=False, includeGt=True)
        if ch in preds.WHITESPACE_CHARS:
            reporter.die(
                f"Unexpected whitespace after '</' in end tag (got '{snippet}'). End tags can't have whitespace before the tag name.",
                lineNum=s.loc(start),
            )
        else:
            reporter.die(
                f"Invalid end tag name starting with {_fmtChar(ch)} (got '{snippet}'). End tag names must start with an ASCII letter (if this isn't an HTML tag, escape '<' as &lt;).",
                lineNum=s.loc(start),
            )
        return Err(start)
    if tagnameOpt in elements.VOID_ELEMENTS:
        reporter.die(f"Saw an end tag </{tagnameOpt}> for a void element.", lineNum=s.loc(start))
        return Err(start)
    if i >= length:
        reporter.die(f"Hit EOF in the middle of an end tag </{tagnameOpt}>.", lineNum=s.loc(start))
        return Err(start)
    if s.config.rawHtml:
        wsChars = preds.WHITESPACE_CHARS
        while i < length and chars[i] in wsChars:
            i += 1
    if i >= length or chars[i] != ">":
        _reportEndTagTailError(s, start, tagnameOpt, i, reporter=reporter)
        return Err(start)
    i += 1
    return Ok(EndTag(s=s, start=start, end=i, tag=tagnameOpt), i)


def parseComment(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[Comment]:
    """Parse an HTML `<!-- ... -->` comment at `start`."""
    if s.slice(start, start + 2) != "<!":
        return Err(start)
    i = start + 2

    # committed
    if s.slice(i, i + 2) != "--":
        chars = s.chars
        if chars.startswith("[CDATA[", i):
            reporter.die(
                "CDATA sections ('<![CDATA[...]]>') aren't supported in HTML; remove it or escape '<' as &lt;.",
                lineNum=s.loc(start),
            )
        elif i < s.length and chars[i] == "-":
            snippet = _errorSnippet(chars, start, stopAtWs=False, includeGt=True)
            reporter.die(
                f"Malformed HTML comment '{snippet}' (comments must start with '<!--', with two hyphens).",
                lineNum=s.loc(start),
            )
        else:
            snippet = _errorSnippet(chars, start, stopAtWs=False, includeGt=True)
            reporter.die(
                f"Unexpected '<!' markup declaration '{snippet}'. HTML comments must start with '<!--' (or escape '<' as &lt;).",
                lineNum=s.loc(start),
            )
        return Err(start)
    i += 2

    dataStart = i
    match = _COMMENT_END_RE.search(s.chars, i)
    if match is None:
        if s.chars.startswith(">", i):
            reporter.die("Abruptly closed empty HTML comment ('<!-->'); write '<!---->' instead.", lineNum=s.loc(start))
        elif s.chars.startswith("->", i):
            reporter.die(
                "Abruptly closed empty HTML comment ('<!--->'); write '<!---->' instead.",
                lineNum=s.loc(start),
            )
        else:
            reporter.die("Hit EOF in the middle of a comment.", lineNum=s.loc(start))
        return Err(start)
    if match.group(1):
        reporter.die("Malformed comment - don't use a ! at the end.", lineNum=s.loc(start))
        return Err(start)
    end = match.end()
    return Ok(Comment.fromStream(s, start, end, s.slice(dataStart, match.start())), end)


def parseDoctype(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[Doctype]:
    """Parse an HTML `<!doctype ...>` declaration, rejecting non-leading doctypes in Bikeshed markup."""
    if s.slice(start, start + 2) != "<!":
        return Err(start)
    if s.slice(start + 2, start + 9).lower() != "doctype":
        return Err(start)
    endIndex = s.chars.find(">", start + 9)
    if endIndex == -1:
        reporter.die("Hit EOF in the middle of a doctype.", lineNum=s.loc(start))
        end = len(s)
    else:
        end = endIndex + 1
        # Check `startLine`/`colOffset` too because blockquote/macro substreams begin at local offset 0 mid-document.
        if start != 0 or s.startLine != 1 or s.colOffset(0) != 0:
            if _SVG_DOCTYPE_RE.match(s.slice(start + 9, endIndex)):
                reporter.die(
                    "Inline SVG fragments must not include a doctype or processing instruction.",
                    lineNum=s.loc(start),
                )
            else:
                reporter.die("Bikeshed markup does not use a doctype.", lineNum=s.loc(start))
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
        # Avoid mistaking <org/repo#123> repository links or <foo/bar@domain> email autolinks for HTML tags.
        if nextCh == "/":
            gt = chars.find(">", afterName, lineEnd)
            if gt != -1 and ("#" in (tail := chars[afterName:gt]) or "@" in tail):
                return None
    return HtmlTagPeek(isClose, match.group(2).lower(), afterName)


def trySkipCommentOrDoctypeAt(
    s: Stream,
    cStart: int,
    *,
    reporter: MessagesState | None = None,
) -> int | None:
    """If `cStart` (already past leading whitespace) starts a standalone Comment or Doctype line, return the index after its trailing newline; pass `reporter` to report invalid doctypes instead of peeking."""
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
            if reporter is not None:
                # Invoked solely to report invalid/non-leading/SVG doctype errors.
                parseDoctype(s, cStart, reporter=reporter)
            return nextLinePos(afterLineEnd, length)
    return None


def trySkipCommentOrDoctypeLine(
    s: Stream,
    lineStart: int,
    *,
    reporter: MessagesState | None = None,
) -> int | None:
    """If `lineStart` is a standalone single Comment or Doctype line (possibly multi-line), return the index after its trailing newline; pass `reporter` to report invalid doctypes instead of peeking."""
    lineEnd = findLineEnd(s, lineStart)
    cStart = skipHws(s.chars, lineStart, lineEnd)
    return trySkipCommentOrDoctypeAt(s, cStart, reporter=reporter)


def parseRawElementToEnd(s: Stream, start: int, tag: str, *, reporter: MessagesState) -> OkT[str]:
    """Read raw `<script>`, `<style>`, or `<xmp>` contents from `start` through `</tag>` (or EOF)."""
    endTag = f"</{tag}>"
    i = s.chars.find(endTag, start)
    if i == -1:
        article = "an" if tag == "xmp" else "a"
        reporter.die(f"Hit EOF in the middle of {article} <{tag}>.", lineNum=s.loc(start))
        return Ok(s.slice(start, None), len(s))
    return Ok(s.slice(start, i), i + len(endTag))


def parseTitleToEnd(
    s: Stream,
    start: int,
    *,
    reporter: MessagesState,
    noMacros: bool = False,
) -> ResultT[str]:
    """Read `<title>` contents through `</title>`, normalizing HTML character references and expanding text macros."""
    i = start
    val = ""
    startSeg = i
    while True:
        if s.eof(i):
            reporter.die("Hit EOF while the document's <title> was still open.", lineNum=s.loc(start))
            return Err(start)
        elif s.slice(i, i + 8) == "</title>":
            val += s.slice(startSeg, i)
            break
        elif s[i] == "&":
            startRef = i
            ch, i, _ = parseCharRef(s, i, context=CharRefContext.NonAttr, reporter=reporter)
            if ch is None:
                i += 1
                continue
            val += s.slice(startSeg, startRef) + printChAsCharRef(ch)
            startSeg = i
            continue
        elif s[i] == "[" and not noMacros:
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


def parseDatablockPreToEnd(s: Stream, start: int, *, reporter: MessagesState) -> ResultT[str]:
    """Read a datablock `<pre>` body through `</pre>`, normalizing named HTML entities to numeric ones for `unescapeHtml()`/`TreeBuilder`."""
    i = start
    val = ""
    startSeg = i
    while True:
        match = _DATABLOCK_PRE_STOP_RE.search(s.chars, i)
        if match is None:
            reporter.die("Hit EOF in the middle of a <pre> datablock.", lineNum=s.loc(start))
            return Err(start)
        i = match.start()
        if match.group(0) == "</pre>":
            val += s.slice(startSeg, i)
            return Ok(val, i + 6)
        startRef = i
        ch, i, _ = parseCharRef(s, i, context=CharRefContext.DatablockPre, reporter=reporter)
        if ch is None:
            i += 1
            continue
        val += s.slice(startSeg, startRef) + printChAsCharRef(ch)
        startSeg = i


# Error-path-only diagnostic helpers (kept off the parsing hot path).


def _isInvisibleOrControl(ch: str) -> bool:
    return not ch.isprintable() or unicodedata.category(ch)[0] == "C"


def _fmtChar(ch: str) -> str:
    """Format a character for diagnostics, showing code points for invisible or non-ASCII chars."""
    cp = ord(ch)
    if ch == "\n":
        return "newline (U+000A)"
    if ch == "\t":
        return "tab (U+0009)"
    if ch == " ":
        return "space (U+0020)"
    if ch == "'":
        return '"\'"'
    if 0x21 <= cp <= 0x7E:
        return f"'{ch}'"
    name = unicodedata.name(ch, "")
    if ch.isspace() or _isInvisibleOrControl(ch):
        return f"U+{cp:04X} ({name})" if name else f"U+{cp:04X}"
    detail = f"U+{cp:04X} {name}" if name else f"U+{cp:04X}"
    return f"'{ch}' ({detail})"


def _errorSnippet(
    chars: str,
    start: int,
    *,
    maxLen: int = 20,
    stopAtWs: bool = True,
    includeGt: bool = False,
) -> str:
    """Return a short, single-line snippet of `chars` starting at `start` for error messages."""
    end = min(len(chars), start + maxLen)
    i = start
    wsChars = preds.WHITESPACE_CHARS
    while i < end:
        ch = chars[i]
        if i > start:
            if ch == ">":
                return chars[start : i + 1] if includeGt else chars[start:i]
            if ch == "\n" or (stopAtWs and ch in wsChars):
                return chars[start:i]
        i += 1
    snippet = chars[start:i]
    if start + maxLen == i < len(chars):
        nextCh = chars[i]
        if nextCh == ">" and includeGt:
            return snippet + ">"
        if nextCh not in (">", "\n") and not (stopAtWs and nextCh in wsChars):
            snippet += "..."
    return snippet


def _prevTokenIsBareAttr(chars: str, nameEnd: int, i: int) -> bool:
    """Return True if the token immediately preceding whitespace before `i` is a bare (valueless) attribute name."""
    wsChars = preds.WHITESPACE_CHARS
    end = i - 1
    while end >= nameEnd and chars[end] in wsChars:
        end -= 1
    if end < nameEnd or not preds.isAttrNameChar(chars[end]):
        return False
    tokStart = end
    while tokStart > nameEnd and preds.isAttrNameChar(chars[tokStart - 1]):
        tokStart -= 1
    if tokStart <= nameEnd or chars[tokStart - 1] not in wsChars:
        return False
    before = tokStart - 1
    while before >= nameEnd and chars[before] in wsChars:
        before -= 1
    return before < nameEnd or chars[before] != "="


def _reportUnclosedQuotedAttr(
    s: Stream,
    start: int,
    endChar: str,
    attrName: str,
    *,
    reporter: MessagesState,
) -> None:
    other = "'" if endChar == '"' else '"'
    lineEnd = findLineEnd(s, start + 1)
    gtIdx = s.chars.find(">", start + 1, lineEnd)
    hint = ""
    if gtIdx != -1 and other in s.chars[start + 1 : gtIdx]:
        hint = f" (Saw {other} before '>' — mismatched quotes?)"
    reporter.die(
        f"Quoted value for attribute '{attrName}' (opened with {endChar}) was never closed.{hint}",
        lineNum=s.loc(start),
    )


def _reportBadUnquotedAttrChar(
    s: Stream,
    start: int,
    stopIndex: int,
    ch: str,
    attrName: str,
    *,
    reporter: MessagesState,
) -> None:
    chars = s.chars
    loc = s.loc(stopIndex)
    if ch in ('"', "'"):
        nxt = chars[stopIndex + 1] if stopIndex + 1 < s.length else ""
        if not nxt or nxt == ">" or nxt in preds.WHITESPACE_CHARS:
            msg = f"Unexpected {ch} in unquoted value for attribute '{attrName}' (at {loc}). Probable cause: missing opening {ch} quote."
        else:
            msg = f"Unexpected {ch} in unquoted value for attribute '{attrName}' (at {loc}). Quote the attribute value (or check for a missing quote earlier)."
    elif ch in _CURLY_QUOTES:
        msg = f"Unexpected curly quote {_fmtChar(ch)} in unquoted value for attribute '{attrName}' (at {loc}). Use straight ASCII quotes (\" or ') for HTML attributes."
    elif ch == "<":
        msg = f"Unexpected '<' in unquoted value for attribute '{attrName}' (at {loc}). Probable cause: missing '>' to close the start tag (or quote the value)."
    elif stopIndex == start:
        msg = f"Unexpected '`' starting unquoted value for attribute '{attrName}'. HTML attributes must be quoted with \" or ', not backticks."
    else:
        msg = f"Unexpected '`' in unquoted value for attribute '{attrName}' (at {loc}). Quote the attribute value with \" or '."
    reporter.die(msg, lineNum=s.loc(start))


def _reportAfterAttrError(s: Stream, startAttr: int, i: int, *, reporter: MessagesState) -> None:
    chars = s.chars
    prev = chars[startAttr:i]
    ch = chars[i]
    isBare = False
    isQuoted = False
    rawVal = ""
    quote = ""
    if prev.startswith("["):
        prevName = prev
        attrDesc = f"macro {prev}"
    else:
        eqIdx = prev.find("=")
        if eqIdx == -1:
            isBare = True
            prevName = prev
        else:
            prevName = prev[:eqIdx].rstrip()
            if prev[-1] in ('"', "'"):
                isQuoted = True
                quote = prev[-1]
                qOpen = prev.find(quote, eqIdx + 1)
                rawVal = prev[qOpen + 1 : -1]
        attrDesc = f"attribute '{prevName}'"

    if ch == "<":
        if chars.startswith("<!--", i):
            msg = (
                "Saw '<!--' inside a start tag. HTML comments aren't allowed inside tags (or a '>' is missing earlier)."
            )
        else:
            msg = f"Unexpected '<' after {attrDesc}. Probable cause: missing '>' to close the start tag."
    elif ch in ('"', "'"):
        if isQuoted:
            msg = f"Unexpected {ch} right after the quoted value of '{prevName}'. Probable cause: extra quote, or an unescaped {ch} inside the value."
        elif isBare:
            nxt = chars[i + 1] if i + 1 < s.length else ""
            if not nxt or nxt in preds.WHITESPACE_CHARS or nxt in (">", "/"):
                msg = f"Unexpected {ch} after '{prevName}'. Probable cause: missing opening {ch} quote earlier in the tag."
            else:
                msg = f"Unexpected {ch} after attribute name '{prevName}'. Probable cause: missing '=' before {ch}, or a missing matching quote earlier."
        else:
            msg = f"Unexpected {ch} after {attrDesc}. Probable cause: stray quote, or a missing matching quote earlier."
    elif ch in _CURLY_QUOTES:
        msg = f"Unexpected curly quote {_fmtChar(ch)} after '{prevName}'. Use straight ASCII quotes (\" or ') for HTML attributes."
    elif ch in (",", ";"):
        msg = f"Unexpected '{ch}' after {attrDesc}. HTML attributes are separated by whitespace, not '{ch}' (or a '>' is missing earlier)."
    elif ch.isspace():
        kind = "non-ASCII whitespace" if ord(ch) >= 0x80 else "whitespace character"
        msg = f"Unexpected {kind} {_fmtChar(ch)} after {attrDesc}. Only ASCII space, tab, newline, and form feed are allowed between HTML attributes."
    elif _isInvisibleOrControl(ch):
        msg = f"Unexpected invisible/control character {_fmtChar(ch)} after {attrDesc}."
    elif not isBare and (preds.isAttrNameChar(ch) or ch == "["):
        snippet = _errorSnippet(chars, i)
        if isQuoted and (rawVal.rstrip().endswith("=") or ">" in rawVal):
            msg = f"Expected whitespace after attribute '{prevName}', got '{snippet}'. Probable cause: missing closing {quote} on '{prevName}' (it consumed up to the {quote} at {s.loc(i - 1)})."
        else:
            msg = f"Expected whitespace between attributes (after '{prevName}', before '{snippet}')."
    elif isBare:
        snippet = _errorSnippet(chars, i)
        msg = f"Invalid character {_fmtChar(ch)} in attribute name '{prevName}' (at '{snippet}'). (Or is a '>' missing earlier in the tag?)"
    else:
        msg = f"Unexpected character {_fmtChar(ch)} after {attrDesc} (expected whitespace or '>')."
    reporter.die(msg, lineNum=s.loc(i))


def _reportAngleAutolinkError(
    s: Stream,
    start: int,
    tagname: str,
    *,
    isEmail: bool,
    reporter: MessagesState,
) -> None:
    snippet = _errorSnippet(s.chars, start, maxLen=40, includeGt=True)
    cfg = s.config
    if isEmail:
        kind = "email address"
        alt = "a mailto: link"
        invalid = "isn't a valid Markdown email autolink"
        invalidHint = "Use a mailto: link or escape '<' as &lt;."
    else:
        kind = "URL"
        alt = "an <a> element"
        invalid = (
            "isn't a valid Markdown autolink (autolinks need a valid scheme,"
            + " can't contain spaces, control characters, or '<', and must end with '>')"
        )
        invalidHint = "Use an <a> element, a Markdown [text](url) link, or escape '<' as &lt;."
    if cfg.markdownInline and not cfg.rawHtml:
        if s.inOpaqueElement():
            msg = (
                f"Looks like an angle-bracketed {kind} ('{snippet}'), which HTML parses as a <{tagname}> start tag"
                + f" (Markdown autolinks are disabled inside opaque elements). Use {alt} or escape '<' as &lt;."
            )
        else:
            msg = f"Looks like an angle-bracketed {kind} ('{snippet}'), but it {invalid}. {invalidHint}"
    elif not cfg.rawHtml:
        msg = (
            f"Looks like an angle-bracketed {kind} ('{snippet}'), which HTML parses as a <{tagname}> start tag."
            + f" Enable 'Markup Shorthands: markdown-inline yes', use {alt}, or escape '<' as &lt;."
        )
    else:
        msg = (
            f"Looks like an angle-bracketed {kind} ('{snippet}'), which HTML parses as a <{tagname}> start tag."
            + f" Use {alt} or escape '<' as &lt;."
        )
    reporter.die(msg, lineNum=s.loc(start))


def _reportStartTagError(
    s: Stream,
    start: int,
    nameEnd: int,
    tagname: str,
    i: int,
    *,
    reporter: MessagesState,
) -> None:
    chars = s.chars
    length = s.length
    ch = chars[i]
    wsChars = preds.WHITESPACE_CHARS

    if i == nameEnd and ch == ":":
        if chars.startswith("://", nameEnd) or (
            tagname == "mailto"
            and nameEnd + 1 < length
            and chars[nameEnd + 1] not in wsChars
            and chars[nameEnd + 1] != ">"
        ):
            _reportAngleAutolinkError(s, start, tagname, isEmail=False, reporter=reporter)
            return
        snippet = _errorSnippet(chars, nameEnd)
        reporter.die(
            f"Unexpected ':' in tag name '<{tagname}{snippet}'. HTML doesn't use XML namespace prefixes on tag names (if this wasn't meant to be a tag, escape '<' as &lt;).",
            lineNum=s.loc(i),
        )
        return
    if i == nameEnd and ch == "@":
        _reportAngleAutolinkError(s, start, tagname, isEmail=True, reporter=reporter)
        return
    if ch == "/":
        if i + 1 >= length:
            reporter.die(f"Tag <{tagname}> wasn't closed at end of file.", lineNum=s.loc(start))
            return
        j = i + 1
        while j < length and chars[j] in wsChars:
            j += 1
        if i + 1 < j < length and chars[j] == ">":
            msg = f"Unexpected '/' followed by whitespace in <{tagname}> start tag. Remove the space before '>' (or remove the '/')."
        else:
            snippet = _errorSnippet(chars, i, stopAtWs=False)
            msg = f"Unexpected '/' in <{tagname}> start tag (at '{snippet}'). '/' is only allowed right before '>' on self-closing tags (or did you forget to quote an attribute value or escape '<'?)."
    elif ch in ('"', "'"):
        if _prevTokenIsBareAttr(chars, nameEnd, i):
            msg = f"Saw {ch} in <{tagname}> start tag when expecting an attribute name. Probable cause: missing '=' before {ch}, or a missing matching quote earlier."
        else:
            msg = f"Saw {ch} in <{tagname}> start tag when expecting an attribute name. Probable cause: stray quote, or a missing matching quote earlier."
    elif ch in _CURLY_QUOTES:
        msg = f"Saw curly quote {_fmtChar(ch)} in <{tagname}> start tag when expecting an attribute name. Use straight ASCII quotes (\" or ') for HTML attributes."
    elif ch == "=":
        msg = f"Saw '=' in <{tagname}> start tag when expecting an attribute name. Probable cause: missing attribute name or stray '='."
    elif ch == "<":
        if chars.startswith("<!--", i):
            msg = f"Saw '<!--' inside <{tagname}> start tag. HTML comments aren't allowed inside tags (or a '>' is missing earlier)."
        else:
            msg = f"Saw '<' inside <{tagname}> start tag when expecting an attribute name or '>'. Probable cause: missing '>' to close <{tagname}> (opened at {s.loc(start)})."
    elif ch == "[":
        snippet = _errorSnippet(chars, i)
        msg = f"Saw '[' in <{tagname}> start tag (at '{snippet}'), which isn't a valid attribute-list [MACRO]. (Or is a '>' missing earlier to close <{tagname}>?)"
    elif ch.isspace():
        kind = "non-ASCII whitespace" if ord(ch) >= 0x80 else "whitespace character"
        msg = f"Unexpected {kind} {_fmtChar(ch)} in <{tagname}> start tag. Only ASCII space, tab, newline, and form feed are allowed as whitespace in HTML tags."
    elif _isInvisibleOrControl(ch):
        msg = f"Unexpected invisible/control character {_fmtChar(ch)} in <{tagname}> start tag."
    else:
        snippet = _errorSnippet(chars, i)
        msg = f"Unexpected character {_fmtChar(ch)} in <{tagname}> start tag (at '{snippet}'). Expected an attribute name or '>' (if this wasn't meant to be a tag, escape '<' as &lt;)."
    reporter.die(msg, lineNum=s.loc(i))


def _reportEndTagTailError(s: Stream, start: int, tagname: str, i: int, *, reporter: MessagesState) -> None:
    chars = s.chars
    length = s.length
    wsChars = preds.WHITESPACE_CHARS
    if i >= length:
        msg = f"Hit EOF in the middle of an end tag </{tagname}>."
    elif (ch := chars[i]) == "/":
        msg = f"Unexpected '/' in end tag </{tagname}>. End tags can't use self-closing syntax."
    elif ch == "<":
        msg = f"Saw '<' in end tag '</{tagname}' before '>'. Probable cause: missing '>' to close </{tagname}>."
    elif ch in wsChars:
        j = i
        while j < length and chars[j] in wsChars:
            j += 1
        dotHint = " (Did you type '.' instead of '>'?)" if tagname.endswith(".") else ""
        if j < length and chars[j] == ">":
            msg = f"Unexpected whitespace before '>' in end tag </{tagname}>."
        elif "\n" in chars[i:j]:
            msg = f"End tag '</{tagname}' wasn't closed with '>' before the end of the line.{dotHint}"
        elif j >= length:
            msg = f"Hit EOF in the middle of an end tag </{tagname}>."
        elif chars[j] == "/":
            msg = f"Unexpected '/' in end tag </{tagname}>. End tags can't use self-closing syntax."
        elif chars[j] == "<":
            msg = f"Saw '<' in end tag '</{tagname}' before '>'. Probable cause: missing '>' to close </{tagname}>."
        else:
            lineEnd = findLineEnd(s, j)
            gtIdx = chars.find(">", j, lineEnd)
            snippet = _errorSnippet(chars, j, stopAtWs=False)
            if preds.isAttrNameChar(chars[j]) and gtIdx != -1 and chars.find("<", j, gtIdx) == -1:
                msg = f"End tag </{tagname}> can't have attributes (saw '{snippet}')."
            else:
                msg = f"End tag '</{tagname}' wasn't closed with '>' (saw '{snippet}').{dotHint}"
    else:
        msg = f"Unexpected character {_fmtChar(ch)} after tag name in end tag '</{tagname}' (expected '>')."
    reporter.die(msg, lineNum=s.loc(start))
