# pylint: disable=protected-access
from __future__ import annotations

import itertools
import re
from dataclasses import InitVar, dataclass, field
from typing import ClassVar

from ... import messages as m
from ... import t
from .. import elements
from ..tree import PROMOTED_BS_ATTRS, Element

if t.TYPE_CHECKING:
    from .stream import Stream  # pylint: disable=cyclic-import

TagNodeT: t.TypeAlias = "StartTag | EndTag | SelfClosedTag | RawElement | SafeElement"


class BlockParent(t.NamedTuple):
    """An active Markdown-synthesized block element recorded on `TagStack._blockParents`."""

    depth: int
    tag: str


class ParentContext(t.NamedTuple):
    """The `(parentTag, grandparentTag)` pair for direct-child container validation."""

    parent: str | None
    grandparent: str | None


type ShorthandSigils = tuple[str, str]


_APOS_START_WORD_RE = re.compile(r"'\w")
_APOS_WORD_CHAR_RE = re.compile(r"\w")
_APOS_IN_WORD_RE = re.compile(r"(?<=\w)'(?=\w)")
_APOS_START_SPACE_RE = re.compile(r"'\s")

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
    """Base class for text nodes (`RawText` and `SafeText`)."""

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
            self.text = _APOS_IN_WORD_RE.sub("’", self.text)
        return self


@dataclass(slots=True)
class EmphDelim(RawText):
    """A candidate `*` Markdown emphasis delimiter run emitted during inline scanning and resolved later."""

    canOpen: bool = False
    canClose: bool = False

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
    return "-" in tagname and tagname not in blockElements


def escapeHTML(text: str) -> str:
    """Escape `&` and `<` as numeric character references for HTML text serialization."""
    return text.replace("&", "&#38;").replace("<", "&#60;")


def escapeAttr(text: str) -> str:
    """Escape `&` and `"` as numeric character references for double-quoted HTML attributes."""
    return text.replace("&", "&#38;").replace('"', "&#34;")


_TAG_CONTEXT_REQS: dict[str, tuple[str, ...]] = {
    "td": ("tr", "table"),
    "th": ("tr", "table"),
    "col": ("colgroup", "table"),
    "tr": ("table",),
    "tbody": ("table",),
    "thead": ("table",),
    "tfoot": ("table",),
    "caption": ("table",),
    "colgroup": ("table",),
    "figcaption": ("figure",),
    "legend": ("fieldset",),
    "fieldset": ("form",),
    "dt": ("dl",),
    "dd": ("dl",),
}


_AUTO_CLOSE_START_TAGS = (
    elements.AUTO_CLOSE_P_START_ELEMENTS
    | frozenset(elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS)
    | frozenset(elements.AUTO_CLOSE_START_RULES)
)
_AUTO_CLOSE_END_TAGS = elements.AUTO_CLOSE_P_END_ELEMENTS | frozenset(elements.AUTO_CLOSE_END_RULES)
_DIRECT_PARENT_CONTAINERS = frozenset({"ol", "ul", "dl", "div"})


@dataclass(slots=True)
class TagStack:
    """Tracks currently open HTML elements and shorthands for opacity checks, auto-closing, and nesting errors."""

    tags: list[TagStackEntry] = field(default_factory=list)
    opaqueTags: t.AbstractSet[str] = field(default_factory=lambda: elements.DEFAULT_OPAQUE_ELEMENTS)
    # O(1) counters avoiding linear stack scans on hot paths:
    # - `_containerCount`: open `_DIRECT_PARENT_CONTAINERS` (`ol`/`ul`/`dl`/`div`), skipping `verifyDirectParent`.
    # - `_pCount`: open `<p>` tags, skipping `AUTO_CLOSE_P_*` checks.
    # NOTE: Counter updates are inlined in `pushEntry()`, `popEntry()`, `update()`, and `inline.parseInlineNodes()`;
    # any new counter must be kept in sync across all four sites.
    _opaqueCount: int = 0
    _prodCount: int = 0
    _containerCount: int = 0
    _pCount: int = 0
    _tagCounts: dict[str, int] = field(default_factory=dict)
    # Tracks enclosing Markdown-synthesized block elements without polluting `self.tags` for HTML end-tag matching.
    _blockParents: list[BlockParent] = field(default_factory=list)
    hasEmphDelim: bool = False

    def __post_init__(self) -> None:
        if not self.opaqueTags:
            self.opaqueTags = elements.DEFAULT_OPAQUE_ELEMENTS
        elif self.opaqueTags is not elements.DEFAULT_OPAQUE_ELEMENTS:
            self.opaqueTags = elements.DEFAULT_OPAQUE_ELEMENTS | self.opaqueTags

    def printOpenTags(self, start: int = 0) -> list[str]:
        """Format currently open tags from `start` onward with their source locations for error messages."""
        return [f"{x.name} at {x.startTag.loc}" for x in self.tags[start:] if not isinstance(x, TagStackSyntheticEntry)]

    def inOpaqueElement(self) -> bool:
        """Return True if any currently open element is opaque."""
        return self._opaqueCount > 0

    def inProdElement(self) -> bool:
        """Return True if currently inside a `<pre class=prod>` CSS production element."""
        return self._prodCount > 0

    def inTagContext(self, tagName: str, stopTags: t.Collection[str] | None = None) -> bool:
        """Return True if `<tagName>` is open (and appears above any `stopTags` scoping barrier)."""
        if not self._tagCounts.get(tagName, 0):
            return False
        if not stopTags:
            return True
        # If there are stopTags, make sure the tag you're asking about
        # occurs *before* you hit a stopTag.
        for entry in reversed(self.tags):
            if entry.startTag.tag == tagName:
                return True
            if entry.startTag.tag in stopTags:
                return False
        assert False, "unreachable"

    def getDeepestFromTag(self, tagName: str) -> TagStackEntry | None:
        """Return the innermost open `TagStackEntry` matching `tagName`, or `None`."""
        for entry in reversed(self.tags):
            if entry.startTag.tag == tagName:
                return entry
        return None

    def pushEntry(self, entry: TagStackEntry) -> None:
        """Push `entry` onto the stack and update opacity, prod, and per-tag counters."""
        self.tags.append(entry)
        if entry.isOpaque:
            self._opaqueCount += 1
        if entry.isProd:
            self._prodCount += 1
        tag = entry.startTag.tag
        if tag in _DIRECT_PARENT_CONTAINERS:
            self._containerCount += 1
        elif tag == "p":
            self._pCount += 1
        self._tagCounts[tag] = self._tagCounts.get(tag, 0) + 1

    def popEntry(self, index: int = -1) -> TagStackEntry:
        """Pop the entry at `index` (default top) from the stack and update opacity, prod, and per-tag counters."""
        entry = self.tags.pop(index)
        if entry.isOpaque:
            self._opaqueCount -= 1
        if entry.isProd:
            self._prodCount -= 1
        tag = entry.startTag.tag
        if tag in _DIRECT_PARENT_CONTAINERS:
            self._containerCount -= 1
        elif tag == "p":
            self._pCount -= 1
        self._tagCounts[tag] -= 1
        return entry

    def pushSynthetic(self, startTag: StartTag) -> TagStackSyntheticEntry:
        """Push a synthetic container entry (e.g. a Markdown-generated `<ul>`/`<ol>`/`<dl>`) onto the stack."""
        entry = TagStackSyntheticEntry(startTag, self.opaqueTags)
        self.pushEntry(entry)
        return entry

    def popSynthetic(self, entry: TagStackSyntheticEntry) -> None:
        """Remove a previously pushed synthetic container `entry` from the stack, preserving any unclosed inner tags."""
        for idx in range(len(self.tags) - 1, -1, -1):
            if self.tags[idx] is entry:
                self.popEntry(idx)
                return

    def pushBlockParent(self, tagName: str, tagDepth: int | None = None) -> None:
        """Record an active Markdown-synthesized block element (`<li>`, `<dt>`, `<dd>`, `<blockquote>`, `<p>`, heading) at `tagDepth`."""
        self._blockParents.append(BlockParent(len(self.tags) if tagDepth is None else tagDepth, tagName))

    def popBlockParent(self) -> None:
        """Pop the innermost Markdown-synthesized block element recorded by `pushBlockParent()`."""
        self._blockParents.pop()

    def directParentContext(self, depth: int | None = None) -> ParentContext:
        """Return `ParentContext(parentTag, grandparentTag)` for the innermost open element at `depth` (default current top)."""
        n = len(self.tags) if depth is None else depth
        if self._blockParents and self._blockParents[-1].depth >= n:
            return ParentContext(self._blockParents[-1].tag, None)
        if n == 0:
            return ParentContext(None, None)
        parentTag = self.tags[n - 1].startTag.tag
        if n >= 2 and not (self._blockParents and self._blockParents[-1].depth >= n - 1):
            grandparentTag = self.tags[n - 2].startTag.tag
        else:
            grandparentTag = None
        return ParentContext(parentTag, grandparentTag)

    def update(self, node: ParserNode) -> None:
        """Update the open-element stack for `node`, applying HTML auto-closing and logging nesting errors."""
        # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
        if type(node) is StartTag:
            tag = node.tag
            tags = self.tags
            tagCounts = self._tagCounts
            if tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            if (
                self._containerCount
                and tags
                and tags[-1].startTag.tag in _DIRECT_PARENT_CONTAINERS
                and not (self._blockParents and self._blockParents[-1][0] >= len(tags))
            ):
                self.verifyDirectParent(tag, node)
            entry = object.__new__(TagStackEntry)
            entry.startTag = node
            el = node._el
            isOp = tag in self.opaqueTags or (el.rareBs is not None and "bs-opaque" in el.rareBs)
            isPr = tag == "pre" and el.classes is not None and "prod" in el.classes
            entry.isOpaque = isOp
            entry.isProd = isPr
            tags.append(entry)
            if isOp:
                self._opaqueCount += 1
            if isPr:
                self._prodCount += 1
            if tag in _DIRECT_PARENT_CONTAINERS:
                self._containerCount += 1
            elif tag == "p":
                self._pCount += 1
            tagCounts[tag] = tagCounts.get(tag, 0) + 1
            if tag in _TAG_CONTEXT_REQS:
                self.verifyTagContext(node)
            return
        if type(node) is EndTag:
            tag = node.tag
            tags = self.tags
            tagCounts = self._tagCounts
            if tags and tag in _AUTO_CLOSE_END_TAGS and (tag in elements.AUTO_CLOSE_END_RULES or self._pCount):
                self.autoCloseEnd(tag, node)
            if tags and tags[-1].matchesEndTag(node):
                entry = tags.pop()
                if entry.isOpaque:
                    self._opaqueCount -= 1
                if entry.isProd:
                    self._prodCount -= 1
                if tag in _DIRECT_PARENT_CONTAINERS:
                    self._containerCount -= 1
                elif tag == "p":
                    self._pCount -= 1
                tagCounts[tag] -= 1
            else:
                if tag in ("html", "head", "body", "main"):
                    # If your boilerplate closes these for safety,
                    # but they're not actually open,
                    # that's fine
                    return
                if tag in elements.HEADING_ELEMENTS:
                    # People put the wrong closing tag on headings all the time.
                    # Auto-close the nearest heading, whatever it is,
                    # and report it as an error.
                    headingStart = self.nearestHeading()
                    if headingStart and headingStart.startTag.tag != tag:
                        self.virtualCloseUntil(elements.HEADING_ELEMENTS, node)
                        m.die(
                            f"Saw a heading end tag {node}, but the current open heading is <{headingStart.startTag.tag}> (at {headingStart.startTag.loc}).",
                            lineNum=node.loc,
                        )
                        return
                for entry in reversed(self.tags):
                    # If the corresponding start tag exists on the stack, just further
                    # away, close everything between you and the start tag.
                    if entry.matchesEndTag(node):
                        m.die(
                            f"Saw an end tag {node}, but there were unclosed elements remaining before the nearest matching start tag (at {entry.startTag.loc}).\nOpen tags: {', '.join(self.printOpenTags())}",
                            lineNum=node.loc,
                        )
                        self.virtualCloseUntil([tag], node)
                        break
                else:
                    # Didn't encounter the corresponding start tag, so this is just
                    # a markup error to report.
                    openTags = self.printOpenTags()
                    openTagsMsg = f"\nOpen tags: {', '.join(openTags)}" if openTags else ""
                    m.die(
                        f"Saw an end tag {node}, but there's no open element corresponding to it.{openTagsMsg}",
                        lineNum=node.loc,
                    )
            return
        if (
            type(node) is RawText
            or type(node) is SafeText
            or type(node) is EmphDelim
            or type(node) is Comment
            or type(node) is Doctype
        ):
            return
        if type(node) is SelfClosedTag:
            tag = node.tag
            tags = self.tags
            if tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            if (
                self._containerCount
                and tags
                and tags[-1].startTag.tag in _DIRECT_PARENT_CONTAINERS
                and not (self._blockParents and self._blockParents[-1][0] >= len(tags))
            ):
                self.verifyDirectParent(tag, node)
            return
        if type(node) is RawElement or type(node) is SafeElement:
            tag = node.tag
            tags = self.tags
            if tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            if (
                self._containerCount
                and tags
                and tags[-1].startTag.tag in _DIRECT_PARENT_CONTAINERS
                and not (self._blockParents and self._blockParents[-1][0] >= len(tags))
                # `<pre class=include>` is replaced in-place with included `<li>`/`<dt>`/`<dd>` content later.
                and node.startTag.getAttr("bs-datablock-type") != "include"
            ):
                self.verifyDirectParent(tag, node)
            return
        if isinstance(node, (Text, Comment, Doctype)):
            return
        msg = f"Unexpected ParserNode subtype: {type(node).__name__}"
        raise TypeError(msg)

    def _applyPreparsedStart(self, localTags: list[str], tag: str, node: ParserNode, *, checkContainer: bool) -> bool:
        """Apply local auto-close and outer auto-close/direct-parent checks for an opening node; return False if outer stack emptied."""
        if localTags and tag in _AUTO_CLOSE_START_TAGS:
            if (
                tag in elements.AUTO_CLOSE_P_START_ELEMENTS or tag in elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS
            ) and localTags[-1] == "p":
                localTags.pop()
            if rules := elements.AUTO_CLOSE_START_RULES.get(tag):
                for closeTags, _ in rules:
                    if localTags and localTags[-1] in closeTags:
                        localTags.pop()
        if not localTags:
            if self.tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            if (
                checkContainer
                and self._containerCount
                and self.tags
                and self.tags[-1].startTag.tag in _DIRECT_PARENT_CONTAINERS
                and not (self._blockParents and self._blockParents[-1][0] >= len(self.tags))
            ):
                self.verifyDirectParent(tag, node)
            if not self.tags:
                return False
        return True

    def applyPreparsedFragment(self, nodes: t.Sequence[ParserNode]) -> None:
        """Apply top-level HTML auto-closing and container checks for a self-contained pre-parsed fragment."""
        # pylint: disable=unidiomatic-typecheck
        if not self.tags:
            return
        localTags: list[str] = []
        for node in nodes:
            nt = type(node)
            if nt is StartTag:
                assert isinstance(node, StartTag)
                if not self._applyPreparsedStart(localTags, node.tag, node, checkContainer=True):
                    return
                localTags.append(node.tag)
            elif nt is EndTag:
                assert isinstance(node, EndTag)
                tag = node.tag
                if localTags and tag in _AUTO_CLOSE_END_TAGS:
                    if tag in elements.AUTO_CLOSE_P_END_ELEMENTS and localTags[-1] == "p":
                        localTags.pop()
                    if rules := elements.AUTO_CLOSE_END_RULES.get(tag):
                        for closeTags, _ in rules:
                            if localTags and localTags[-1] in closeTags:
                                localTags.pop()
                for idx in range(len(localTags) - 1, -1, -1):
                    if localTags[idx] == tag:
                        del localTags[idx:]
                        break
            elif nt is SelfClosedTag or nt is RawElement or nt is SafeElement:
                assert isinstance(node, (SelfClosedTag, RawElement, SafeElement))
                checkContainer = (
                    isinstance(node, SelfClosedTag) or node.startTag.getAttr("bs-datablock-type") != "include"
                )
                if not self._applyPreparsedStart(localTags, node.tag, node, checkContainer=checkContainer):
                    return

    def updateShorthandOpen(self, startTag: StartTag, sigils: ShorthandSigils) -> None:
        """Push a shorthand-backed `StartTag` onto the stack as a scoping barrier."""
        self.pushEntry(TagStackShorthandEntry(startTag, self.opaqueTags, sigils))

    def updateShorthandClose(
        self,
        s: Stream,
        i: int,
        startTag: StartTag,
        sigils: ShorthandSigils,
    ) -> t.Generator[EndTag, None, None]:
        """Close a shorthand entry on the stack, reporting and auto-closing any unclosed inner elements."""
        if self.tags and self.tags[-1].startTag == startTag:
            self.popEntry()
            return
        shorthand = sigils[0] + "..." + sigils[1]
        if any(x.startTag == startTag for x in self.tags):
            m.die(
                f"{shorthand} shorthand (opened on {startTag.loc}) was closed, but there were still open elements inside of it.\nOpen tags: {', '.join(self.printOpenTags())}",
                lineNum=s.loc(i),
            )
            yield from self.virtualCloseShorthand(s, i, startTag)
        else:
            m.die(
                f"PROGRAMMING ERROR: Tried to close a {shorthand} shorthand, but there's no matching open tag on the stack of open elements. Please report this!",
                lineNum=s.loc(i),
            )

    def autoCloseStart(self, tag: str, node: ParserNode) -> None:
        """Handle valid HTML auto-closing triggered by opening `tag`."""
        # (Only valid HTML; real parsers do a lot more work.)
        if not self.tags:
            return
        if self._pCount:
            if tag in elements.AUTO_CLOSE_P_START_ELEMENTS:
                self.virtualClose(node, ("p",))
            if pScopes := elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS.get(tag):
                self.virtualClose(node, ("p",), pScopes)
        if rules := elements.AUTO_CLOSE_START_RULES.get(tag):
            for closeTags, stopTags in rules:
                self.virtualClose(node, closeTags, stopTags)

    def autoCloseStartAt(self, s: Stream, tag: str, pos: int) -> None:
        """Apply HTML auto-closing rules for a synthetic block opener `tag` at stream offset `pos`."""
        if self.tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
            self.autoCloseStart(tag, ParserNode(s=s, start=pos, end=pos))

    def autoCloseEnd(self, tag: str, node: ParserNode) -> None:
        """Handle valid HTML auto-closing triggered by closing `tag`."""
        # (Only valid HTML; real parsers do a lot more work.)
        if not self.tags:
            return
        if self._pCount and tag in elements.AUTO_CLOSE_P_END_ELEMENTS:
            self.virtualClose(node, ("p",))
        if rules := elements.AUTO_CLOSE_END_RULES.get(tag):
            for closeTags, stopTags in rules:
                self.virtualClose(node, closeTags, stopTags)

    def virtualClose(
        self,
        node: ParserNode,
        tags: t.Collection[str],
        stopTags: t.Collection[str] | None = None,
    ) -> None:
        """Pop the top tag if it matches `tags`; otherwise log an error if a matching tag is buried under unclosed elements."""
        if not self.tags:
            return
        if self.tags[-1].startTag.tag in tags:
            # If the tag is top of the stack, silently pop it.
            self.popEntry()
        else:
            # Otherwise, see if it needs popping further up, which is an error.
            for tag in tags:
                if self.inTagContext(tag, stopTags):
                    entry = self.getDeepestFromTag(tag)
                    assert entry is not None
                    m.die(
                        f"Tried to auto-close a <{tag}>, but there were unclosed elements remaining before the nearest matching start tag (at {entry.startTag.loc}).\nOpen tags: {', '.join(self.printOpenTags())}",
                        lineNum=node.loc,
                    )

    def virtualCloseUntil(self, tags: t.Collection[str], node: EndTag) -> None:
        """Pop misordered open tags up to and including one in `tags`, stopping at scoping barriers."""
        while self.tags:
            lastEntry = self.tags[-1]
            if not lastEntry.canBeClosedBy(node):
                return
            self.popEntry()
            if lastEntry.startTag.tag in tags:
                return
        m.die(
            f"PROGRAMMING ERROR: Tried to auto-close a still-open element, but the specified opening tags {tags} aren't on the stack. Please report this!",
            lineNum=node.loc,
        )

    def virtualCloseShorthand(self, s: Stream, i: int, startTag: StartTag) -> t.Generator[EndTag, None, None]:
        """Pop and yield synthetic `EndTag`s for elements left open inside a shorthand, then pop `startTag`."""
        while self.tags and self.tags[-1].startTag != startTag:
            entry = self.popEntry()
            yield EndTag.fromStream(s, i, i, entry.startTag)
        # And pop the shorthand opener
        if self.tags and self.tags[-1].startTag == startTag:
            self.popEntry()
        else:
            m.die(
                "PROGRAMMING ERROR: Tried to auto-close still-open elements in a shorthand, but the shorthand opener is no longer on the stack. Please report this!",
                lineNum=startTag.loc,
            )

    def nearestHeading(self) -> TagStackEntry | None:
        """Return the innermost open `<h1>`-`<h6>` entry on the stack, or `None`."""
        for entry in reversed(self.tags):
            if entry.startTag.tag in elements.HEADING_ELEMENTS:
                return entry
        return None

    def verifyDirectParent(
        self,
        tag: str,
        loc: str | int | ParserNode,
        parentContext: ParentContext | tuple[str | None, str | None] | None = None,
    ) -> None:
        """Log a fatal error if `tag` is an invalid direct child of an open `<ul>`, `<ol>`, `<dl>`, or `<dl> > <div>`."""
        if parentContext is None:
            n = len(self.tags)
            if self._blockParents and self._blockParents[-1].depth >= n:
                parentTag: str | None = self._blockParents[-1].tag
                grandparentTag: str | None = None
            elif n == 0:
                return
            else:
                parentTag = self.tags[n - 1].startTag.tag
                if parentTag not in ("ol", "ul", "dl", "div"):
                    return
                if parentTag == "div" and n >= 2 and not (self._blockParents and self._blockParents[-1].depth >= n - 1):
                    grandparentTag = self.tags[n - 2].startTag.tag
                else:
                    grandparentTag = None
        else:
            parentTag, grandparentTag = parentContext
        if parentTag in ("ol", "ul"):
            if tag not in ("li", "script", "template"):
                m.die(
                    f"Saw a <{tag}> that's a direct child of a <{parentTag}>",
                    lineNum=loc.loc if isinstance(loc, ParserNode) else loc,
                )
        elif parentTag == "dl":
            if tag not in ("dt", "dd", "div", "script", "template"):
                m.die(
                    f"Saw a <{tag}> that's a direct child of a <dl>",
                    lineNum=loc.loc if isinstance(loc, ParserNode) else loc,
                )
        elif parentTag == "div" and grandparentTag == "dl" and tag not in ("dt", "dd", "script", "template"):
            m.die(
                f"Saw a <{tag}> that's a direct child of a <dl>'s <div>",
                lineNum=loc.loc if isinstance(loc, ParserNode) else loc,
            )

    def verifyTagContext(self, node: StartTag) -> None:
        """Log an error if `node` requires an enclosing ancestor element (e.g. `<td>` in `<tr>`/`<table>`) that is missing."""
        if reqParents := _TAG_CONTEXT_REQS.get(node.tag):
            for parentTag in reqParents:
                if not self.inTagContext(parentTag):
                    m.die(f"Saw a <{node.tag}> that wasn't in a <{parentTag}>", lineNum=node.loc)


@dataclass(slots=True)
class TagStackEntry:
    """An open element frame on `TagStack` with its cached opacity and CSS-production flags."""

    isBarrier: ClassVar[bool] = False

    startTag: StartTag
    opaqueTags: InitVar[t.AbstractSet[str]]
    isOpaque: bool = field(init=False)
    isProd: bool = field(init=False)

    def __post_init__(self, opaqueTags: t.AbstractSet[str]) -> None:
        """Compute `isOpaque` and `isProd` from the element's tag name, classes, and attributes."""
        st = self.startTag
        tag = st.tag
        el = st._el
        self.isOpaque = tag in opaqueTags or (el.rareBs is not None and "bs-opaque" in el.rareBs)
        self.isProd = tag == "pre" and el.classes is not None and "prod" in el.classes

    @property
    def name(self) -> str:
        """Return a human-readable `<tag>` label for error messages."""
        return "<" + self.startTag.tag + ">"

    def canBeClosedBy(self, endTag: EndTag) -> bool:
        """Return True if `endTag` is allowed to close this frame (not a barrier or mismatched `pairId`)."""
        if self.isBarrier:
            return False
        pairId = self.startTag.pairId
        return not pairId or endTag.pairId == pairId

    def matchesEndTag(self, endTag: EndTag) -> bool:
        """Return True if `endTag` directly matches and can close this frame."""
        return self.startTag.tag == endTag.tag and self.canBeClosedBy(endTag)


@dataclass(slots=True)
class TagStackShorthandEntry(TagStackEntry):
    """A `TagStackEntry` representing an inline shorthand (e.g. `[=...=]`) that scopes inner HTML tags."""

    isBarrier: ClassVar[bool] = True

    sigils: ShorthandSigils

    @property
    def name(self) -> str:
        """Return a human-readable `open...close` shorthand label for error messages."""
        return self.sigils[0] + "..." + self.sigils[1]


@dataclass(slots=True)
class TagStackSyntheticEntry(TagStackEntry):
    """A `TagStackEntry` representing a synthetic block container (e.g. Markdown `<ul>`/`<ol>`/`<dl>`).

    Provides ancestor context (such as `<dl>` for mixed HTML `<dt>`/`<dd>` items) and HTML
    auto-close scoping without being closable by stray HTML end tags.
    """

    isBarrier: ClassVar[bool] = True
