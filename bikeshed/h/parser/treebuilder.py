# pylint: disable=protected-access
from __future__ import annotations

import re

from ... import messages as m
from ... import t
from .. import elements
from ..tree import DocumentIndex, Element
from .nodes import (
    Comment,
    Doctype,
    EndTag,
    ParserNode,
    ParserNodeT,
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
    builder = TreeBuilder(indexed=False)
    # Wrapping in a non-head tag immediately transitions into <body> so fragment nodes stay together.
    builder.startTag("bs-fragment-container")
    consumeNodes(nodes, builder)
    builder.endTag("bs-fragment-container")
    _, _, body = builder.finish()
    container = body.firstChildElement()
    assert container is not None
    container.detach()
    return container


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


type _DeferredAttrsT = tuple[
    dict[str, str] | None,
    dict[str, str] | None,
    set[str] | None,
    str | None,
    str | None,
]


def _extractNodeAttrs(node: StartTag | SelfClosedTag) -> _DeferredAttrsT:
    """
    Partition a tag node's attributes directly into `(attrs, bs, classes, lineNumber, parseContext)`,
    unescaping HTML character references and stripping XML namespace prefixes without sorting or
    re-stringifying classes.
    """
    addLineInfo = node.s is None or not node.s.config.rawHtml
    rawAttrs = node.attrs
    nodeClasses = node.classes

    attrs: dict[str, str] | None = None
    bs: dict[str, str] | None = None
    classes: set[str] | None = nodeClasses.copy() if nodeClasses else None
    lineNumber: str | None = None
    parseContext: str | None = None

    if rawAttrs:
        for k, v in rawAttrs.items():
            if ":" in k:
                _, _, k = k.partition(":")
            if "&" in v:
                val = unescapeHtml(v)
            else:
                val = v
            if k == "class":
                if classes is None:
                    classes = set(val.split()) if val else set()
            elif k == "bs-line-number":
                lineNumber = val
            elif k == "bs-parse-context":
                parseContext = val
            elif k.startswith("bs-"):
                if bs is None:
                    bs = {k: val}
                else:
                    bs[k] = val
            else:
                if attrs is None:
                    attrs = {k: val}
                else:
                    attrs[k] = val

    if addLineInfo:
        if lineNumber is None:
            loc = node.loc
            if loc:
                lineNumber = loc
        if parseContext is None:
            parseContext = node.context

    return attrs, bs, classes, lineNumber, parseContext


def consumeNodes(nodes: t.Iterable[ParserNode], builder: TreeBuilder) -> None:
    """Feed each `ParserNode` directly into `builder`."""
    voidEls = elements.VOID_ELEMENTS
    for node in nodes:
        node = t.cast(ParserNodeT, node)
        if isinstance(node, RawText):
            text = node.text
            if text:
                builder.characters(unescapeHtml(text) if "&" in text else text)
        elif isinstance(node, SafeText):
            text = node.text
            if text:
                builder.characters(text)
        elif isinstance(node, StartTag):
            parsed = _extractNodeAttrs(node)
            tag = node.tag
            if tag in voidEls:
                builder.selfClosedTag(tag, parsed)
            else:
                builder.startTag(tag, parsed)
        elif isinstance(node, EndTag):
            builder.endTag(node.tag)
        elif isinstance(node, SelfClosedTag):
            builder.selfClosedTag(node.tag, _extractNodeAttrs(node))
        elif isinstance(node, (RawElement, SafeElement)):
            tag = node.tag
            builder.startTag(tag, _extractNodeAttrs(node.startTag))
            if node.data:
                builder.characters(node.data)
            builder.endTag(tag)
        elif isinstance(node, (Comment, Doctype)):
            pass
        else:
            t.assert_never(node)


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
    _htmlAttrs: list[_DeferredAttrsT]
    _headAttrs: list[_DeferredAttrsT]
    _bodyAttrs: list[_DeferredAttrsT]

    def __init__(self, *, indexed: bool = True) -> None:
        """Initialize the builder with an open `<html><head>` skeleton."""
        self._html = Element.fromParsed("html")
        self._index = DocumentIndex(self._html, building=True) if indexed else None
        self._head = Element.fromParsed("head")
        self._html.children.append(self._head)
        self._head.parent = self._html
        self._html._linkAppendEl(self._head)
        if self._index is not None:
            self._index.registerDuringBuild(self._head)
        self._body = None
        self._rootContainer = self._head
        self._curEl = self._head
        self._htmlAttrs = []
        self._headAttrs = []
        self._bodyAttrs = []
        self._inHead = True
        self._elStack = []
        self._tagStack = []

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
            _applyDeferredAttrs(self._html, self._htmlAttrs)
        if self._headAttrs:
            _applyDeferredAttrs(self._head, self._headAttrs)
        if self._bodyAttrs:
            _applyDeferredAttrs(self._body, self._bodyAttrs)
        return self._html, self._head, self._body

    def startTag(
        self,
        tagName: str,
        parsed: _DeferredAttrsT | None = None,
    ) -> None:
        """Emit an opening tag, handling root-element deferral, head-to-body transitions, and HTML auto-closing."""
        if tagName == "html":
            if parsed is not None and any(x is not None for x in parsed):
                self._htmlAttrs.append(parsed)
            return
        if tagName == "head":
            if parsed is not None and any(x is not None for x in parsed):
                self._headAttrs.append(parsed)
            return
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody()
        if tagName == "body":
            if parsed is not None and any(x is not None for x in parsed):
                self._bodyAttrs.append(parsed)
            return
        self.autoCloseStart(tagName)
        if tagName == "tr" and self._tagStack and self._tagStack[-1] == "table":
            self.startTag("tbody")
        el = Element.fromParsed(tagName, parsed)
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

    def selfClosedTag(
        self,
        tagName: str,
        parsed: _DeferredAttrsT | None = None,
    ) -> None:
        """Emit a void/self-closed element without pushing onto the open-element stack."""
        if tagName == "html":
            if parsed is not None and any(x is not None for x in parsed):
                self._htmlAttrs.append(parsed)
            self.autoCloseAll()
            return
        if tagName == "head":
            if parsed is not None and any(x is not None for x in parsed):
                self._headAttrs.append(parsed)
            self.autoCloseAll()
            return
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody()
        if tagName == "body":
            if parsed is not None and any(x is not None for x in parsed):
                self._bodyAttrs.append(parsed)
            self.autoCloseAll()
            return
        self.autoCloseStart(tagName)
        if tagName == "tr" and self._tagStack and self._tagStack[-1] == "table":
            self.startTag("tbody")
        el = Element.fromParsed(tagName, parsed)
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
            body = Element.fromParsed("body")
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


def _applyDeferredAttrs(el: Element, attrList: list[_DeferredAttrsT]) -> Element:
    """Merge deferred root attributes onto `el`, concatenating `class` values."""
    for attrs, bs, classes, lineNumber, parseContext in attrList:
        if attrs:
            for k, v in attrs.items():
                el.set(k, v)
        if bs:
            for k, v in bs.items():
                el.set(k, v)
        if classes is not None:
            if classes:
                for c in classes:
                    el.addClass(c)
            elif el.classes is None:
                el.set("class", "")
        if lineNumber is not None:
            el.lineNumber = lineNumber
        if parseContext is not None:
            el.parseContext = parseContext
    return el
