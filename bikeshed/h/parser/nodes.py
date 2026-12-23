# pylint: disable=protected-access
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field

from ... import messages as m
from ... import t
from .. import elements
from ..tree import PROMOTED_BS_ATTRS, Element

if t.TYPE_CHECKING:
    from .stream import Stream  # pylint: disable=cyclic-import

TagNodeT: t.TypeAlias = "StartTag | EndTag | SelfClosedTag | RawElement | SafeElement"


_APOS_START_WORD_RE = re.compile(r"'\w")
_APOS_WORD_CHAR_RE = re.compile(r"\w")
_APOS_START_SPACE_RE = re.compile(r"'\s")


def _replaceWordApostrophes(text: str) -> str:
    """Replace ASCII apostrophes flanked by word characters with curly right single quotes."""
    parts: list[str] = []
    start = 0
    length = len(text)
    idx = text.find("'")
    while idx != -1:
        if 0 < idx < length - 1 and _APOS_WORD_CHAR_RE.match(text, idx - 1) and _APOS_WORD_CHAR_RE.match(text, idx + 1):
            parts.append(text[start:idx])
            parts.append("’")
            start = idx + 1
        idx = text.find("'", idx + 1)
    if not parts:
        return text
    parts.append(text[start:])
    return "".join(parts)


_NAMED_ESCAPES: dict[str, str] = {
    "lt": "<",
    "amp": "&",
    "apos": "'",
    "quot": '"',
}
_ESCAPE_RE = re.compile(r"&(?:#x([^;]*);|#([^;]*);|(lt|amp|apos|quot);)")

_EMPTY_FROZEN_CLASSES: frozenset[str] = frozenset()


def _replaceEscape(match: re.Match[str]) -> str:
    """Decode a single numeric or basic named HTML entity match."""
    hexDigits, decDigits, named = match.groups()
    if hexDigits is not None or decDigits is not None:
        digits, base = (hexDigits, 16) if hexDigits is not None else (decDigits, 10)
        try:
            return chr(int(digits, base))
        except ValueError:
            m.die(f"Couldn't parse the HTML escape '{match.group(0)}'.")
            return match.group(0)
    return _NAMED_ESCAPES[named]


def unescapeHtml(text: str) -> str:
    """Unescape numeric and basic named (`&lt;`, `&amp;`, `&apos;`, `&quot;`) HTML character references in `text`."""
    if "&" not in text:
        return text
    return _ESCAPE_RE.sub(_replaceEscape, text)


def buildElementFromRawAttrs(
    tag: str,
    rawAttrs: t.Mapping[str, str] | None,
    *,
    unescape: bool = True,
) -> Element:
    """
    Construct an `Element` from raw attribute pairs, partitioning HTML attributes,
    CSS classes, promoted `bs-*` slots, and `rareBs` in a single pass with optional
    HTML entity unescaping and XML namespace prefix stripping.
    """
    el = Element.newEmpty(tag)
    if not rawAttrs:
        return el
    attrs: dict[str, str] | None = None
    rareBs: dict[str, str] | None = None
    promotedBs = PROMOTED_BS_ATTRS
    for k, v in rawAttrs.items():
        val = unescapeHtml(v) if (unescape and "&" in v) else v
        if k in promotedBs:
            # Keep in sync with `PROMOTED_BS_ATTRS` in `bikeshed/h/tree.py` and `sortAttrs()` below.
            if k == "bs-lt":
                el.bsLt = val
            elif k == "bs-autolink-syntax":
                el.bsAutolinkSyntax = val
            elif k == "bs-link-for":
                el.bsLinkFor = val
            elif k == "bs-line-number":
                el.lineNumber = val
            elif k == "bs-nohighlight":
                el.bsNohighlight = True
            elif k == "bs-silently-dedup":
                el.bsSilentlyDedup = True
            elif k == "bs-deco":
                el.bsDeco = True
            elif k == "bs-ignore":
                el.bsIgnore = True
            elif k == "bs-parse-context":
                el.parseContext = val
            else:
                msg = f"Unhandled promoted bs-* attr: {k}"
                raise AssertionError(msg)
        elif k == "class":
            # First-wins if both `class` and a namespaced `ns:class` appear.
            if el.classes is None:
                el.classes = set(val.split()) if val else set()
        elif k and k[0] == "b" and k.startswith("bs-"):
            if rareBs is None:
                rareBs = {k: val}
            else:
                rareBs[k] = val
        else:
            if ":" in k:
                _, _, k = k.partition(":")
                if k == "class":
                    if el.classes is None:
                        el.classes = set(val.split()) if val else set()
                    continue
                if k in promotedBs:
                    # Safe while `el.attrs`/`el.rareBs` are still None: promoted attrs only write direct slots.
                    el.set(k, val)
                    continue
                if k and k[0] == "b" and k.startswith("bs-"):
                    if rareBs is None:
                        rareBs = {k: val}
                    else:
                        rareBs[k] = val
                    continue
            if attrs is None:
                attrs = {k: val}
            else:
                attrs[k] = val
    el.attrs = attrs
    el.rareBs = rareBs
    return el


def sortAttrs(node: StartTag | SelfClosedTag, *, addLineInfo: bool = True) -> t.Iterator[tuple[str, str]]:
    """Yield unescaped `(name, value)` pairs lazily with `bs-line-number` first, `class` last, and others alphabetical."""
    if addLineInfo and node.s is not None and node.s.config.rawHtml:
        addLineInfo = False
    el = node._el
    # Keep promoted `bs-*` slot emission in sync with `PROMOTED_BS_ATTRS` in `bikeshed/h/tree.py`.
    if el.lineNumber is not None:
        yield "bs-line-number", el.lineNumber
    elif addLineInfo and node.loc:
        yield "bs-line-number", node.loc

    other: dict[str, str] = {}
    if el.attrs:
        other.update(el.attrs)
    if el.rareBs:
        other.update(el.rareBs)
    if el.bsAutolinkSyntax is not None:
        other["bs-autolink-syntax"] = el.bsAutolinkSyntax
    if el.bsDeco:
        other["bs-deco"] = ""
    if el.bsIgnore:
        other["bs-ignore"] = ""
    if el.bsLinkFor is not None:
        other["bs-link-for"] = el.bsLinkFor
    if el.bsLt is not None:
        other["bs-lt"] = el.bsLt
    if el.bsNohighlight:
        other["bs-nohighlight"] = ""
    if el.parseContext is not None:
        other["bs-parse-context"] = el.parseContext
    elif addLineInfo and node.context:
        other["bs-parse-context"] = node.context
    if el.bsSilentlyDedup:
        other["bs-silently-dedup"] = ""

    for k in sorted(other):
        yield k, other[k]

    if el.classes is not None:
        yield "class", " ".join(sorted(el.classes)) if el.classes else ""


def startTagStrFromNode(node: StartTag | SelfClosedTag) -> str:
    """Serialize a tag node's opening tag with canonically sorted, escaped attributes."""
    s = f"<{node.tag}"
    for k, v in sortAttrs(node):
        s += f' {k}="{escapeAttr(v)}"'
    s += ">"
    return s


@dataclass(slots=True)
class ParserNode:
    """Base class for all nodes emitted by the HTML/Markdown parser, carrying optional source span info."""

    s: Stream | None = field(default=None, repr=False, kw_only=True)
    start: int = field(default=0, repr=False, kw_only=True)
    end: int = field(default=0, repr=False, kw_only=True)

    @property
    def line(self) -> int:
        """Return the 1-based starting line number of this node."""
        return self.s.line(self.start) if self.s is not None else 1

    @property
    def endLine(self) -> int:
        """Return the 1-based ending line number of this node."""
        return self.s.line(self.end) if self.s is not None else 1

    @property
    def loc(self) -> str:
        """Return the formatted starting `line:col` location (or `""` for synthetic nodes)."""
        return self.s.loc(self.start) if self.s is not None else ""

    @property
    def context(self) -> str | None:
        """Return the source context label from this node's stream, if any."""
        return self.s.context if self.s is not None else None

    @property
    def height(self) -> int:
        """Return the number of newlines spanned by this node."""
        if self.start == self.end or self.s is None:
            return 0
        return self.s.line(self.end) - self.s.line(self.start)

    def __str__(self) -> str:
        """Serialize this node to HTML."""
        raise NotImplementedError


@dataclass(slots=True)
class Text(ParserNode):
    """Base class for text nodes (`RawText`, `SafeText`, and `EmphDelim`)."""

    text: str

    def __str__(self) -> str:
        """Serialize this text node to HTML."""
        raise NotImplementedError


@dataclass(slots=True)
class RawText(Text):
    """Raw source text that may already contain HTML entities and is serialized verbatim."""

    def __str__(self) -> str:
        """Return the raw text unchanged."""
        return self.text

    @classmethod
    def fromParts(cls, s: Stream | None, start: int, end: int, text: str) -> RawText:
        """Fast-path constructor bypassing dataclass `__init__` on hot parser paths."""
        node = object.__new__(cls)
        node.s = s
        node.start = start
        node.end = end
        node.text = text
        return node

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, text: str | None = None) -> t.Self:
        """Construct a `RawText` node tied to `s[start:end]` (or explicit `text`)."""
        node = object.__new__(cls)
        node.s = s
        node.start = start
        node.end = end
        node.text = s.chars[start:end] if text is None else text
        return node

    @classmethod
    def fromSafeText(cls, node: SafeText) -> t.Self:
        """Convert a `SafeText` node into an already-escaped `RawText` node."""
        out = object.__new__(cls)
        out.s = node.s
        out.start = node.start
        out.end = node.end
        out.text = str(node)
        return out

    def curlifyApostrophes(self, lastNode: ParserNode | None) -> RawText:
        """Convert straight apostrophes in contractions and possessives (including after `</var>`) to `’`."""
        if "'" not in self.text:
            return self
        if self.text[0] == "'":
            if _APOS_START_WORD_RE.match(self.text):
                if isinstance(lastNode, (EndTag, RawElement, SafeElement, SelfClosedTag)):
                    self.text = "’" + self.text[1:]
                elif isinstance(lastNode, RawText) and lastNode.text and _APOS_WORD_CHAR_RE.match(lastNode.text[-1]):
                    self.text = "’" + self.text[1:]
            elif (
                isinstance(lastNode, EndTag)
                and lastNode.tag == "var"
                and (
                    _APOS_START_SPACE_RE.match(self.text)
                    # Inline line parsing stops before "\n", so a line-ending `|var|'` leaves self.text == "'".
                    or (self.text == "'" and self.s is not None and self.s[self.end] == "\n")
                )
            ):
                self.text = "’" + self.text[1:]
        if "'" in self.text:
            self.text = _replaceWordApostrophes(self.text)
        return self


@dataclass(slots=True)
class EmphDelim(Text):
    """A candidate `*` Markdown emphasis delimiter run emitted during inline scanning and resolved later."""

    canOpen: bool = False
    canClose: bool = False

    def __str__(self) -> str:
        """Return the raw delimiter run unchanged."""
        return self.text

    @classmethod
    def fromDelim(cls, s: Stream, start: int, end: int, *, canOpen: bool, canClose: bool) -> EmphDelim:
        """Construct an `EmphDelim` for the `*` run `s[start:end]` with CommonMark flanking flags."""
        return cls(
            s=s,
            start=start,
            end=end,
            text=s.chars[start:end],
            canOpen=canOpen,
            canClose=canClose,
        )


@dataclass(slots=True)
class SafeText(Text):
    """Plain text whose `<` and `&` characters are HTML-escaped when serialized."""

    def __str__(self) -> str:
        """Return the HTML-escaped text."""
        return escapeHTML(self.text)

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, text: str | None = None) -> t.Self:
        """Construct a `SafeText` node tied to `s[start:end]` (or explicit `text`)."""
        return cls(
            s=s,
            start=start,
            end=end,
            text=s.chars[start:end] if text is None else text,
        )


@dataclass(slots=True)
class Doctype(ParserNode):
    """An HTML `<!doctype ...>` declaration node."""

    data: str

    def __str__(self) -> str:
        """Return the doctype declaration text."""
        return self.data

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, data: str) -> t.Self:
        """Construct a `Doctype` node tied to `s[start:end]`."""
        return cls(
            s=s,
            start=start,
            end=end,
            data=data,
        )


_pairIdCounter = itertools.count(1)


@dataclass(slots=True)
class StartTag(ParserNode):
    """An HTML opening tag node wrapping a pre-built `Element` and optional pairing ID."""

    tag: str
    # Non-zero ID matching a manually-paired `EndTag.pairId` (0 = unpaired).
    pairId: int = 0
    _el: Element = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._el = Element.newEmpty(self.tag)

    @classmethod
    def fromElement(
        cls,
        el: Element,
        s: Stream | None = None,
        start: int = 0,
        end: int = 0,
    ) -> t.Self:
        """Fast-path constructor wrapping a pre-built `Element`."""
        node = object.__new__(cls)
        node.s = s
        node.start = start
        node.end = end
        node.tag = el._tag
        node.pairId = 0
        node._el = el
        return node

    def __str__(self) -> str:
        """Serialize this start tag to HTML."""
        return startTagStrFromNode(self)

    def getAttr(self, name: str) -> str | None:
        """Return the unescaped value of attribute `name`, or `None` if absent."""
        return self._el.get(name)

    def hasAttr(self, name: str) -> bool:
        """Return True if attribute `name` is present on this start tag."""
        return self._el.hasAttr(name)

    def setAttr(self, name: str, value: str) -> None:
        """Set attribute `name` to unescaped `value`."""
        self._el.set(name, value)

    def popAttr(self, name: str) -> str | None:
        """Remove and return the unescaped value of attribute `name`, or `None` if absent."""
        val = self._el.get(name)
        if val is not None:
            self._el.removeAttr(name)
        return val

    def transferAttrsTo(self, target: StartTag) -> None:
        """Transfer attributes from this tag onto `target`, merging CSS classes."""
        self._el.transferAttributes(target._el, mergeClass=True)

    def setTag(self, newTag: str) -> None:
        """Rename this start tag (keeping its backing `Element` in sync)."""
        self.tag = newTag
        self._el._tag = newTag

    def getClasses(self) -> t.AbstractSet[str]:
        """Return a read-only view of CSS classes on this start tag."""
        return self._el.classes if self._el.classes is not None else _EMPTY_FROZEN_CLASSES

    def addClass(self, clsName: str) -> None:
        """Add `clsName` to this start tag's class set."""
        self._el.addClass(clsName)


def makeStartTag(tagName: str, lineNumber: int, attrs: dict[str, str] | None = None) -> StartTag:
    """Create a synthetic `StartTag` backed by a pre-built `Element` with `bs-line-number` and optional `attrs`."""
    if attrs:
        el = buildElementFromRawAttrs(tagName, attrs, unescape=False)
        if el.lineNumber is None:
            el.lineNumber = str(lineNumber)
    else:
        el = Element.newEmpty(tagName)
        el.lineNumber = str(lineNumber)
    return StartTag.fromElement(el)


@dataclass(slots=True)
class SelfClosedTag(ParserNode):
    """An HTML void element or self-closed SVG/MathML tag node wrapping a pre-built `Element`."""

    tag: str
    _el: Element = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._el = Element.newEmpty(self.tag)

    @classmethod
    def fromElement(
        cls,
        el: Element,
        s: Stream | None = None,
        start: int = 0,
        end: int = 0,
    ) -> t.Self:
        """Fast-path constructor wrapping a pre-built `Element`."""
        node = object.__new__(cls)
        node.s = s
        node.start = start
        node.end = end
        node.tag = el._tag
        node._el = el
        return node

    def __str__(self) -> str:
        """Serialize as `<tag ...>` for void elements, or `<tag ...></tag>` for non-void elements."""
        s = startTagStrFromNode(self)
        if self.tag in elements.VOID_ELEMENTS:
            return s
        return s + f"</{self.tag}>"

    def getAttr(self, name: str) -> str | None:
        """Return the unescaped value of attribute `name`, or `None` if absent."""
        return self._el.get(name)


@dataclass(slots=True)
class EndTag(ParserNode):
    """An HTML closing tag node, optionally linked via `pairId` to its opening `StartTag`."""

    tag: str
    # Non-zero ID matching a manually-paired `StartTag.pairId` (0 = unpaired).
    pairId: int = 0

    @classmethod
    def fromParts(
        cls,
        s: Stream | None,
        start: int,
        end: int,
        tag: str,
        pairWith: StartTag | None = None,
    ) -> EndTag:
        """Fast-path constructor bypassing dataclass `__init__` on hot parser paths."""
        node = object.__new__(cls)
        node.s = s
        node.start = start
        node.end = end
        node.tag = tag
        if pairWith is not None:
            pairId = pairWith.pairId or next(_pairIdCounter)
            pairWith.pairId = pairId
            node.pairId = pairId
        else:
            node.pairId = 0
        return node

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, tag: str | StartTag) -> t.Self:
        """Construct an `EndTag` tied to `s[start:end]`, assigning a shared `pairId` when given a `StartTag`."""
        endTag = object.__new__(cls)
        endTag.s = s
        endTag.start = start
        endTag.end = end
        if isinstance(tag, StartTag):
            endTag.tag = tag.tag
            pairId = tag.pairId or next(_pairIdCounter)
            tag.pairId = pairId
            endTag.pairId = pairId
        else:
            endTag.tag = tag
            endTag.pairId = 0
        return endTag

    def __str__(self) -> str:
        """Serialize as `</tag>`."""
        return f"</{self.tag}>"


@dataclass(slots=True)
class Comment(ParserNode):
    """An HTML `<!-- ... -->` comment node."""

    data: str

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, data: str) -> t.Self:
        """Construct a `Comment` node tied to `s[start:end]`."""
        return cls(
            s=s,
            start=start,
            end=end,
            data=data,
        )

    def __str__(self) -> str:
        """Serialize as an HTML comment with escaped body text."""
        return f"<!--{escapeHTML(self.data)}-->"


@dataclass(slots=True)
class RawElement(ParserNode):
    """An HTML raw-text element (e.g. `<script>`, `<style>`) whose body is serialized without HTML-escaping."""

    tag: str
    startTag: StartTag
    data: str

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, startTag: StartTag, data: str) -> t.Self:
        """Construct a `RawElement` node spanning `s[start:end]`."""
        return cls(
            s=s,
            start=start,
            end=end,
            tag=startTag.tag,
            startTag=startTag,
            data=data,
        )

    def __str__(self) -> str:
        """Serialize the start tag, raw body, and matching end tag."""
        return f"{self.startTag}{self.data}</{self.tag}>"


@dataclass(slots=True)
class SafeElement(ParserNode):
    """An element (e.g. `<pre>` from `<xmp>`, fenced code, or datablocks) whose literal body is HTML-escaped on output."""

    tag: str
    startTag: StartTag
    data: str

    @classmethod
    def fromStream(cls, s: Stream, start: int, end: int, startTag: StartTag, data: str) -> t.Self:
        """Construct a `SafeElement` node spanning `s[start:end]`."""
        return cls(
            s=s,
            start=start,
            end=end,
            tag=startTag.tag,
            startTag=startTag,
            data=data,
        )

    def __str__(self) -> str:
        """Serialize the start tag, HTML-escaped body, and matching end tag."""
        return f"{self.startTag}{escapeHTML(self.data)}</{self.tag}>"


class PreparsedNodes(list[ParserNode]):
    """A self-contained list of already-parsed `ParserNode`s (e.g. from `ParseConfig.nodeMacros`).

    Distinct from an ordinary `list[ParserNode]` so outer streams apply only top-level
    auto-closing and container checks against `TagStack` without re-validating internal
    tag nesting or re-running inline text post-processing.
    """

    __slots__ = ()


def isTag(node: ParserNode) -> t.TypeIs[TagNodeT]:
    """Return True if `node` represents an HTML tag or whole-element node."""
    return isinstance(node, (StartTag, EndTag, SelfClosedTag, RawElement, SafeElement))


def cloneParserNodes(nodes: t.Sequence[ParserNode]) -> PreparsedNodes:
    """Return a fresh copy of pre-parsed `ParserNode`s safe for repeated injection into streams/trees."""
    # pylint: disable=unidiomatic-typecheck
    out = PreparsedNodes()
    pairIdMap: dict[int, int] = {}
    for node in nodes:
        nt = type(node)
        if nt is RawText:
            assert isinstance(node, RawText)
            out.append(RawText.fromParts(node.s, node.start, node.end, node.text))
        elif nt is StartTag:
            assert isinstance(node, StartTag)
            cloned = StartTag.fromElement(node._el.clone(deep=False), node.s, node.start, node.end)
            if node.pairId:
                newPairId = pairIdMap.get(node.pairId)
                if newPairId is None:
                    newPairId = next(_pairIdCounter)
                    pairIdMap[node.pairId] = newPairId
                cloned.pairId = newPairId
            out.append(cloned)
        elif nt is EndTag:
            assert isinstance(node, EndTag)
            clonedEnd = object.__new__(EndTag)
            clonedEnd.s = node.s
            clonedEnd.start = node.start
            clonedEnd.end = node.end
            clonedEnd.tag = node.tag
            if node.pairId:
                newPairId = pairIdMap.get(node.pairId)
                if newPairId is None:
                    newPairId = next(_pairIdCounter)
                    pairIdMap[node.pairId] = newPairId
                clonedEnd.pairId = newPairId
            else:
                clonedEnd.pairId = 0
            out.append(clonedEnd)
        elif nt is SelfClosedTag:
            assert isinstance(node, SelfClosedTag)
            out.append(SelfClosedTag.fromElement(node._el.clone(deep=False), node.s, node.start, node.end))
        elif nt is SafeText:
            assert isinstance(node, SafeText)
            out.append(SafeText(s=node.s, start=node.start, end=node.end, text=node.text))
        elif nt is RawElement:
            assert isinstance(node, RawElement)
            clonedStart = StartTag.fromElement(
                node.startTag._el.clone(deep=False),
                node.startTag.s,
                node.startTag.start,
                node.startTag.end,
            )
            out.append(
                RawElement(
                    s=node.s,
                    start=node.start,
                    end=node.end,
                    tag=node.tag,
                    startTag=clonedStart,
                    data=node.data,
                ),
            )
        elif nt is SafeElement:
            assert isinstance(node, SafeElement)
            clonedStart = StartTag.fromElement(
                node.startTag._el.clone(deep=False),
                node.startTag.s,
                node.startTag.start,
                node.startTag.end,
            )
            out.append(
                SafeElement(
                    s=node.s,
                    start=node.start,
                    end=node.end,
                    tag=node.tag,
                    startTag=clonedStart,
                    data=node.data,
                ),
            )
        elif nt is EmphDelim:
            assert isinstance(node, EmphDelim)
            out.append(
                EmphDelim(
                    s=node.s,
                    start=node.start,
                    end=node.end,
                    text=node.text,
                    canOpen=node.canOpen,
                    canClose=node.canClose,
                ),
            )
        else:
            out.append(node)
    return out


def isBlockMathTag(node: TagNodeT) -> bool:
    """Return True if `node` is a `<math display=block>` tag."""
    if isinstance(node, (StartTag, SelfClosedTag)):
        tagNode: StartTag | SelfClosedTag = node
    elif isinstance(node, (RawElement, SafeElement)):
        tagNode = node.startTag
    else:
        return False
    disp = tagNode.getAttr("display")
    return disp is not None and disp.lower() == "block"


def isInlineTag(
    node: TagNodeT,
    blockElements: t.Collection[str],
    extraInline: t.Collection[str] = (),
) -> bool:
    """Return True if `node` is an inline HTML tag (considering `<math display=block>` and custom elements)."""
    tagname = node.tag
    if tagname == "math":
        return tagname not in blockElements and not isBlockMathTag(node)
    if tagname in elements.INLINE_ELEMENTS or tagname in extraInline:
        return True
    return "-" in tagname and tagname not in blockElements and tagname not in elements.DEFAULT_BLOCK_ELEMENTS


def escapeHTML(text: str) -> str:
    """Escape `&` and `<` as numeric character references for HTML text serialization."""
    return text.replace("&", "&#38;").replace("<", "&#60;")


def escapeAttr(text: str) -> str:
    """Escape `&` and `"` as numeric character references for double-quoted HTML attributes."""
    return text.replace("&", "&#38;").replace('"', "&#34;")
