# pylint: disable=protected-access
from __future__ import annotations

import re

from ... import messages as m
from ... import t
from .. import elements
from ..tree import PROMOTED_BS_ATTRS, DocumentIndex, Element
from .nodes import (
    Comment,
    Doctype,
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
)

# This module turns a stream of already-parsed ParserNodes directly into a bespoke
# Python Element tree (and optional live DocumentIndex), handling HTML auto-closing
# and head/body placement without going through SAX or LXML.


def buildDocument(nodes: t.Iterable[ParserNode]) -> tuple[Element, Element, Element]:
    """Build a full indexed Element document from `nodes` and return `(html, head, body)`."""
    builder = TreeBuilder(indexed=True)
    consumeNodes(nodes, builder)
    return builder.finish()


def buildFragment(nodes: t.Iterable[ParserNode]) -> Element:
    """Build a detached container element (`<bs-fragment-container>`) holding parsed `nodes` in body context."""
    builder = TreeBuilder(indexed=False, fragment=True)
    consumeNodes(nodes, builder)
    return builder.finishFragment()


_NAMED_ESCAPES: dict[str, str] = {
    "lt": "<",
    "amp": "&",
    "apos": "'",
    "quot": '"',
}
_ESCAPE_RE = re.compile(r"&(?:#x([^;]*);|#([^;]*);|(lt|amp|apos|quot);)")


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


def _elementFromNode(node: StartTag | SelfClosedTag) -> Element:
    """
    Construct an `Element` directly from a parsed tag node, partitioning HTML attributes,
    CSS classes, promoted `bs-*` slots, and `rareBs` in a single pass with entity unescaping
    and XML namespace prefix stripping.
    """
    el = Element.newEmpty(node.tag)
    rawAttrs = node.attrs
    nodeClasses = node.classes
    if nodeClasses:
        el.classes = nodeClasses.copy()

    if rawAttrs:
        attrs: dict[str, str] | None = None
        rareBs: dict[str, str] | None = None
        promotedBs = PROMOTED_BS_ATTRS
        for k, v in rawAttrs.items():
            val = unescapeHtml(v) if "&" in v else v
            if k in promotedBs:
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
                else:
                    el.parseContext = val
            elif k == "class":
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

    s = node.s
    if s is not None and not s.config.rawHtml:
        if el.lineNumber is None:
            loc = s.loc(node.start)
            if loc:
                el.lineNumber = loc
        if el.parseContext is None:
            el.parseContext = s.context

    return el


def consumeNodes(nodes: t.Iterable[ParserNode], builder: TreeBuilder) -> None:
    """Feed each `ParserNode` directly into `builder`."""
    voidEls = elements.VOID_ELEMENTS
    characters = builder.characters
    startTag = builder.startTag
    endTag = builder.endTag
    selfClosedTag = builder.selfClosedTag
    for node in nodes:
        nodeType = type(node)
        if nodeType is RawText:
            text = node.text  # type: ignore[attr-defined]
            if text:
                characters(unescapeHtml(text) if "&" in text else text)
        elif nodeType is StartTag:
            el = _elementFromNode(node)  # type: ignore[arg-type]
            if el._tag in voidEls:
                selfClosedTag(el)
            else:
                startTag(el)
        elif nodeType is EndTag:
            endTag(node.tag)  # type: ignore[attr-defined]
        elif nodeType is SafeText:
            text = node.text  # type: ignore[attr-defined]
            if text:
                characters(text)
        elif nodeType is SelfClosedTag:
            selfClosedTag(_elementFromNode(node))  # type: ignore[arg-type]
        elif nodeType is RawElement or nodeType is SafeElement:
            el = _elementFromNode(node.startTag)  # type: ignore[attr-defined]
            startTag(el)
            data = node.data  # type: ignore[attr-defined]
            if data:
                characters(data)
            endTag(node.tag)  # type: ignore[attr-defined]
        elif nodeType is Comment or nodeType is Doctype:
            pass
        elif isinstance(node, RawText):
            text = node.text
            if text:
                characters(unescapeHtml(text) if "&" in text else text)
        elif isinstance(node, SafeText):
            text = node.text
            if text:
                characters(text)
        elif isinstance(node, StartTag):
            el = _elementFromNode(node)
            if el._tag in voidEls:
                selfClosedTag(el)
            else:
                startTag(el)
        elif isinstance(node, EndTag):
            endTag(node.tag)
        elif isinstance(node, SelfClosedTag):
            selfClosedTag(_elementFromNode(node))
        elif isinstance(node, (RawElement, SafeElement)):
            el = _elementFromNode(node.startTag)
            startTag(el)
            if node.data:
                characters(node.data)
            endTag(node.tag)
        elif isinstance(node, (Comment, Doctype)):
            pass
        else:
            msg = f"Unexpected parser node type: {node!r}"
            raise TypeError(msg)


_ROOT_TAGS: frozenset[str] = frozenset(("html", "head", "body"))
_AUTO_CLOSE_START_TRIGGERS: frozenset[str] = (
    elements.AUTO_CLOSE_P_START_ELEMENTS | elements.AUTO_CLOSE_START_RULES.keys()
)


class TreeBuilder:
    """Constructs a Python Element tree directly from parser events, handling HTML head/body placement and auto-closing."""

    # Note that `_tagStack` / `_elStack` never hold html/head/body; those are opened eagerly and
    # have their attributes merged onto the real elements in `finish()`.
    __slots__ = (
        "_body",
        "_bodyAttrs",
        "_curEl",
        "_elStack",
        "_head",
        "_headAttrs",
        "_html",
        "_htmlAttrs",
        "_inHead",
        "_index",
        "_rootContainer",
        "_tagStack",
    )

    _html: Element
    _head: Element
    _body: Element | None
    _rootContainer: Element
    _curEl: Element
    _index: DocumentIndex | None
    _elStack: list[Element]
    _tagStack: list[str]
    _inHead: bool
    _htmlAttrs: list[Element]
    _headAttrs: list[Element]
    _bodyAttrs: list[Element]

    def __init__(self, *, indexed: bool = True, fragment: bool = False) -> None:
        """Initialize the builder with an `<html><head>` skeleton (or a bare fragment container in body context)."""
        if fragment:
            container = Element.newEmpty("bs-fragment-container")
            self._html = container
            self._head = container
            self._body = container
            self._index = None
            self._rootContainer = container
            self._curEl = container
            self._inHead = False
        else:
            self._html = Element.newEmpty("html")
            self._index = DocumentIndex(self._html, building=True) if indexed else None
            self._head = Element.newEmpty("head")
            self._html.children.append(self._head)
            self._head.parent = self._html
            self._html._linkAppendEl(self._head)
            if self._index is not None:
                self._index.registerDuringBuild(self._head)
            self._body = None
            self._rootContainer = self._head
            self._curEl = self._head
            self._inHead = True
        self._htmlAttrs = []
        self._headAttrs = []
        self._bodyAttrs = []
        self._elStack = []
        self._tagStack = []

    def finishFragment(self) -> Element:
        """Close all open tags and return the detached `<bs-fragment-container>` element."""
        self.autoCloseAll()
        return self._rootContainer

    def finish(self) -> tuple[Element, Element, Element]:
        """Close all open tags, apply deferred root attributes, and return `(html, head, body)`."""
        if self._inHead:
            self.startBody()
        self.autoCloseAll()
        assert self._body is not None
        if self._index is not None:
            # Flip building=False before applying deferred attributes to root/head/body
            # so any attributes/classes added to them mark buckets dirty if needed.
            self._index.building = False
        if self._htmlAttrs:
            for src in self._htmlAttrs:
                src.transferAttributes(self._html, mergeClass=True)
        if self._headAttrs:
            for src in self._headAttrs:
                src.transferAttributes(self._head, mergeClass=True)
        if self._bodyAttrs:
            for src in self._bodyAttrs:
                src.transferAttributes(self._body, mergeClass=True)
        return self._html, self._head, self._body

    def startTag(self, el: Element) -> None:
        """Emit an opening element, handling root-element deferral, head-to-body transitions, and HTML auto-closing."""
        tagName = el._tag
        if tagName in _ROOT_TAGS:
            if tagName == "html":
                if el.hasAttrs():
                    self._htmlAttrs.append(el)
                return
            if tagName == "head":
                if el.hasAttrs():
                    self._headAttrs.append(el)
                return
            if self._inHead:
                self.startBody()
            if el.hasAttrs():
                self._bodyAttrs.append(el)
            return
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody()
        if self._tagStack and tagName in _AUTO_CLOSE_START_TRIGGERS:
            self.autoCloseStart(tagName)
        if tagName == "tr" and self._tagStack and self._tagStack[-1] == "table":
            self.startTag(Element.newEmpty("tbody"))
        parent = self._curEl
        parent.children.append(el)
        el.parent = parent
        parent._linkAppendEl(el)
        if self._index is not None:
            self._index.registerDuringBuild(el)
        self._elStack.append(el)
        self._tagStack.append(tagName)
        self._curEl = el

    def endTag(self, tagName: str) -> None:
        """Emit a closing tag, auto-closing intermediate open elements when needed."""
        tagStack = self._tagStack
        if tagStack and tagName == tagStack[-1]:
            # Simple case
            tagStack.pop()
            self._elStack.pop()
            self._curEl = self._elStack[-1] if self._elStack else self._rootContainer
            return
        if self._inHead and tagName in elements.HEAD_ELEMENTS:
            if tagName in tagStack:
                self.autoCloseEnd(tagName)
                tagStack.pop()
                self._elStack.pop()
                self._curEl = self._elStack[-1] if self._elStack else self._rootContainer
            return
        self.startBody()
        if tagName in ("html", "head", "body"):
            self.autoCloseAll()
            return
        if tagName in elements.HEADING_ELEMENTS and elements.HEADING_ELEMENTS.intersection(tagStack):
            # People regularly close headings with the wrong tag. They can't nest,
            # so when I see a heading end tag, just close whatever heading is open.
            self.virtualClose(elements.HEADING_ELEMENTS)
            return
        if tagName == "li":
            # Per HTML list-item scoping, </li> cannot cross an enclosing <ul>/<ol>.
            self.virtualClose(("li",), ("ol", "ul"))
            return
        if tagName in ("dt", "dd"):
            # Per HTML scoping, </dt>/</dd> cannot cross an enclosing <dl>.
            self.virtualClose((tagName,), ("dl",))
            return
        if tagName in tagStack:
            self.autoCloseEnd(tagName)
            tagStack.pop()
            self._elStack.pop()
            self._curEl = self._elStack[-1] if self._elStack else self._rootContainer

    def selfClosedTag(self, el: Element) -> None:
        """Emit a void/self-closed element without pushing onto the open-element stack."""
        tagName = el._tag
        if tagName in _ROOT_TAGS:
            if tagName == "html":
                if el.hasAttrs():
                    self._htmlAttrs.append(el)
                self.autoCloseAll()
                return
            if tagName == "head":
                if el.hasAttrs():
                    self._headAttrs.append(el)
                self.autoCloseAll()
                return
            if self._inHead:
                self.startBody()
            if el.hasAttrs():
                self._bodyAttrs.append(el)
            self.autoCloseAll()
            return
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody()
        if self._tagStack and tagName in _AUTO_CLOSE_START_TRIGGERS:
            self.autoCloseStart(tagName)
        if tagName == "tr" and self._tagStack and self._tagStack[-1] == "table":
            self.startTag(Element.newEmpty("tbody"))
        parent = self._curEl
        parent.children.append(el)
        el.parent = parent
        parent._linkAppendEl(el)
        if self._index is not None:
            self._index.registerDuringBuild(el)

    def characters(self, chars: str) -> None:
        """Append character data, transitioning from `<head>` to `<body>` on non-whitespace text."""
        if not chars:
            return
        if self._inHead and not self._tagStack and not chars.isspace():
            self.startBody()
        children = self._curEl.children
        if children and isinstance(children[-1], str):
            children[-1] += chars
        else:
            children.append(chars)

    def startBody(self) -> None:
        """Transition from `<head>` to `<body>`, closing any remaining head elements."""
        if self._inHead:
            self._inHead = False
            self.autoCloseAll()
            body = Element.newEmpty("body")
            self._html.children.append(body)
            body.parent = self._html
            self._html._linkAppendEl(body)
            if self._index is not None:
                self._index.registerDuringBuild(body)
            self._body = body
            self._rootContainer = body
            self._curEl = body

    def autoCloseAll(self) -> None:
        """Close all elements currently on `_tagStack`."""
        if self._tagStack:
            self._tagStack.clear()
            self._elStack.clear()
            self._curEl = self._rootContainer

    def autoCloseEnd(self, tagName: str) -> None:
        """Close all open elements above `tagName` on `_tagStack`."""
        tagStack = self._tagStack
        elStack = self._elStack
        while tagStack[-1] != tagName:
            tagStack.pop()
            elStack.pop()
        self._curEl = elStack[-1] if elStack else self._rootContainer

    def autoCloseStart(self, tagName: str) -> None:
        """Close any HTML elements implicitly terminated by opening `tagName`."""
        if not self._tagStack:
            return
        if tagName in elements.AUTO_CLOSE_P_START_ELEMENTS:
            self.virtualClose(("p",))
        if rules := elements.AUTO_CLOSE_START_RULES.get(tagName):
            for closeTags, scopes in rules:
                self.virtualClose(closeTags, scopes)

    def virtualClose(self, tags: t.Collection[str], scopes: t.Collection[str] | None = None) -> None:
        """If any tag in `tags` is open within `scopes`, close it and everything nested inside it."""
        tagStack = self._tagStack
        i = len(tagStack) - 1
        while i >= 0:
            tName = tagStack[i]
            if tName in tags:
                del tagStack[i:]
                del self._elStack[i:]
                self._curEl = self._elStack[-1] if self._elStack else self._rootContainer
                return
            if scopes and tName in scopes:
                return
            i -= 1
