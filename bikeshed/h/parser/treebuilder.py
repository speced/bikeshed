# pylint: disable=protected-access
from __future__ import annotations

from bisect import bisect_left

from ... import t
from .. import elements
from ..tree import DocumentIndex, Element
from .nodes import (
    Comment,
    Doctype,
    EmphDelim,
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
    buildElementFromRawAttrs,
    unescapeHtml,
)

# This module turns a stream of already-parsed ParserNodes directly into a bespoke
# Python Element tree (and optional live DocumentIndex), handling HTML auto-closing
# and head/body placement without going through SAX or LXML.

_ROOT_TAGS: frozenset[str] = frozenset(("html", "head", "body"))
_AUTO_CLOSE_START_TRIGGERS: frozenset[str] = (
    elements.AUTO_CLOSE_P_START_ELEMENTS | elements.AUTO_CLOSE_START_RULES.keys()
)
_SPECIAL_START_TAGS: frozenset[str] = (
    _ROOT_TAGS | elements.VOID_ELEMENTS | frozenset(("tr",)) | elements.AUTO_CLOSE_START_RULES.keys()
)
_EMPTY_INT_LIST: list[int] = []
_EMPTY_BY_TAG: dict[str, dict[Element, None]] = {}


class BuiltDocument(t.NamedTuple):
    document: Element
    head: Element
    body: Element


def buildDocument(nodes: t.Iterable[ParserNode]) -> BuiltDocument:
    """Build a full indexed Element document from `nodes` and return `BuiltDocument(html, head, body)`."""
    builder = TreeBuilder(indexed=True)
    consumeNodes(nodes, builder)
    return builder.finish()


def buildFragment(nodes: t.Iterable[ParserNode]) -> Element:
    """Build a detached container element (`<bs-fragment-container>`) holding parsed `nodes` in body context."""
    builder = TreeBuilder(indexed=False, fragment=True)
    consumeNodes(nodes, builder)
    return builder.finishFragment()


def _elementFromNode(node: StartTag | SelfClosedTag) -> Element:
    """
    Return the `Element` for a parsed tag node, adopting its pre-built `_el` when available
    (cloning only if already attached) or partitioning legacy `node.attrs`/`node.classes`.
    """
    el = node._el
    if el is not None:
        if el.parent is not None or el.index is not None or el.children:
            el = el.clone(deep=False)
    else:
        rawAttrs = node.attrs
        el = buildElementFromRawAttrs(node.tag, rawAttrs) if rawAttrs else Element.newEmpty(node.tag)
        if node.classes:
            el.classes = node.classes.copy()

    s = node.s
    if s is not None and not s.config.rawHtml:
        if el.lineNumber is None:
            loc = s.loc(node.start)
            if loc:
                el.lineNumber = loc
        if el.parseContext is None:
            el.parseContext = s.config.context

    return el


def consumeNodes(nodes: t.Iterable[ParserNode], builder: TreeBuilder) -> None:
    """Feed each `ParserNode` directly into `builder`."""
    # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
    voidEls = elements.VOID_ELEMENTS
    specialStartTags = _SPECIAL_START_TAGS
    autoClosePStart = elements.AUTO_CLOSE_P_START_ELEMENTS
    characters = builder.characters
    startTag = builder.startTag
    endTag = builder.endTag
    selfClosedTag = builder.selfClosedTag
    # Hoisted-local sync discipline: `elStack` is mutated in-place, `inHead` is read-only here,
    # and `curEl` / `pIdx` must be flushed back to `builder` before calling any `builder.*()` method
    # (and reloaded along with `inHead` afterward).
    elStack = builder._elStack
    curEl = builder._curEl
    inHead = builder._inHead
    pIdx = builder._pIdx
    index = builder._index
    byTag: dict[str, dict[Element, None]] = index.byTag if index is not None else _EMPTY_BY_TAG

    # Per-Stream sequential line:col cache for pre-built StartTags (inlined from `Stream.lineIndex()`/
    # `Stream.loc()` with +1/+2 line steps to avoid per-tag method overhead; keep in sync with `stream.py`).
    lastS = None
    lastRawHtml = False
    lastCtx: str | None = None
    lastColOffsets: list[int] | None = None
    lastLineBreaks = _EMPTY_INT_LIST
    lastNumBreaks = 0
    lastStartLine = 0
    lastLen = 0
    lastCtxSuffix = ""
    lastLineIdx = -1
    lastLineStart = 0
    lastLineEnd = -1
    lastLinePrefix = ""

    for node in nodes:
        nodeType = type(node)
        if nodeType is RawText:
            text: str = node.text  # type: ignore[attr-defined]
            if text:
                if "&" in text:
                    text = unescapeHtml(text)
                if not inHead:
                    children = curEl.children
                    if children and type(children[-1]) is str:
                        children[-1] += text
                    else:
                        children.append(text)
                else:
                    builder._curEl = curEl
                    builder._pIdx = pIdx
                    characters(text)
                    curEl = builder._curEl
                    inHead = builder._inHead
                    pIdx = builder._pIdx
        elif nodeType is StartTag:
            el = node._el  # type: ignore[attr-defined]
            if el is not None and el.parent is None and el.index is None and not el.children:
                s = node.s
                if s is not None:
                    if s is not lastS:
                        lastS = s
                        cfg = s.config
                        lastRawHtml = cfg.rawHtml
                        lastCtx = cfg.context
                        lastColOffsets = s._colOffsets
                        lastLineBreaks = s._lineBreaks
                        lastNumBreaks = len(lastLineBreaks)
                        lastStartLine = s.startLine
                        lastLen = s.length
                        lastCtxSuffix = s._locCtxSuffix
                        lastLineIdx = -1
                        lastLineStart = 0
                        lastLineEnd = -1
                        lastLinePrefix = ""
                    if not lastRawHtml:
                        if el.lineNumber is None:
                            idx = node.start
                            if lastLineStart <= idx <= lastLineEnd:
                                pass
                            elif 0 <= lastLineEnd < idx:
                                nxt = lastLineIdx + 1
                                if nxt < lastNumBreaks and idx <= lastLineBreaks[nxt]:
                                    lastLineIdx = nxt
                                    lastLineStart = lastLineEnd + 1
                                    lastLineEnd = lastLineBreaks[nxt]
                                    lastLinePrefix = f"{nxt + lastStartLine}:"
                                elif nxt + 1 < lastNumBreaks and idx <= lastLineBreaks[nxt + 1]:
                                    nxt += 1
                                    lastLineIdx = nxt
                                    lastLineStart = lastLineBreaks[nxt - 1] + 1
                                    lastLineEnd = lastLineBreaks[nxt]
                                    lastLinePrefix = f"{nxt + lastStartLine}:"
                                else:
                                    lo = nxt + 2 if nxt + 1 < lastNumBreaks else lastNumBreaks
                                    li = bisect_left(lastLineBreaks, idx, lo)
                                    lastLineIdx = li
                                    lastLineStart = 0 if li == 0 else lastLineBreaks[li - 1] + 1
                                    lastLineEnd = lastLineBreaks[li] if li < lastNumBreaks else lastLen
                                    lastLinePrefix = f"{li + lastStartLine}:"
                            else:
                                li = bisect_left(lastLineBreaks, idx)
                                lastLineIdx = li
                                lastLineStart = 0 if li == 0 else lastLineBreaks[li - 1] + 1
                                lastLineEnd = lastLineBreaks[li] if li < lastNumBreaks else lastLen
                                lastLinePrefix = f"{li + lastStartLine}:"
                            col = idx - lastLineStart + 1
                            if lastColOffsets is not None:
                                col += lastColOffsets[lastLineIdx]
                            el.lineNumber = (
                                f"{lastLinePrefix}{col}{lastCtxSuffix}" if lastCtxSuffix else f"{lastLinePrefix}{col}"
                            )
                        if el.parseContext is None:
                            el.parseContext = lastCtx
            else:
                el = _elementFromNode(node)  # type: ignore[arg-type]
            tagName: str = el._tag
            if not inHead and tagName not in specialStartTags:
                if pIdx >= 0 and tagName in autoClosePStart:
                    del elStack[pIdx:]
                    pIdx = -1
                    curEl = elStack[-1]
                curEl.children.append(el)
                el.parent = curEl
                last = curEl._lastChildEl
                if last is None:
                    curEl._firstChildEl = el
                    curEl._lastChildEl = el
                    el._sibOrder = 1.0
                else:
                    last._nextEl = el
                    el._prevEl = last
                    curEl._lastChildEl = el
                    el._sibOrder = last._sibOrder + 1.0
                if index is not None:
                    el.index = index
                    byTag[tagName][el] = None
                    if el.classes or el.attrs or el.rareBs:
                        index.registerAttrsDuringBuild(el)
                if tagName == "p":
                    pIdx = len(elStack)
                elStack.append(el)
                curEl = el
            else:
                builder._curEl = curEl
                builder._pIdx = pIdx
                if tagName in voidEls:
                    selfClosedTag(el)
                else:
                    startTag(el)
                curEl = builder._curEl
                inHead = builder._inHead
                pIdx = builder._pIdx
        elif nodeType is EndTag:
            tagName = node.tag  # type: ignore[attr-defined]
            if len(elStack) > 1 and tagName == curEl._tag:
                elStack.pop()
                if tagName == "p":
                    pIdx = -1
                curEl = elStack[-1]
            else:
                builder._curEl = curEl
                builder._pIdx = pIdx
                endTag(tagName)
                curEl = builder._curEl
                inHead = builder._inHead
                pIdx = builder._pIdx
        elif nodeType is SafeText:
            text = node.text  # type: ignore[attr-defined]
            if text:
                if not inHead:
                    children = curEl.children
                    if children and type(children[-1]) is str:
                        children[-1] += text
                    else:
                        children.append(text)
                else:
                    builder._curEl = curEl
                    builder._pIdx = pIdx
                    characters(text)
                    curEl = builder._curEl
                    inHead = builder._inHead
                    pIdx = builder._pIdx
        elif nodeType is SelfClosedTag:
            builder._curEl = curEl
            builder._pIdx = pIdx
            selfClosedTag(_elementFromNode(node))  # type: ignore[arg-type]
            curEl = builder._curEl
            inHead = builder._inHead
            pIdx = builder._pIdx
        elif nodeType is RawElement or nodeType is SafeElement:
            builder._curEl = curEl
            builder._pIdx = pIdx
            el = _elementFromNode(node.startTag)  # type: ignore[attr-defined]
            startTag(el)
            data = node.data  # type: ignore[attr-defined]
            if data:
                characters(data)
            endTag(node.tag)  # type: ignore[attr-defined]
            curEl = builder._curEl
            inHead = builder._inHead
            pIdx = builder._pIdx
        elif nodeType is Comment or nodeType is Doctype:
            pass
        elif nodeType is EmphDelim:
            # Only reachable if `consumeNodes()` is called before `markdown.resolveEmphasis()`.
            text = node.text  # type: ignore[attr-defined]
            if text:
                builder._curEl = curEl
                builder._pIdx = pIdx
                characters(unescapeHtml(text) if "&" in text else text)
                curEl = builder._curEl
                inHead = builder._inHead
                pIdx = builder._pIdx
        else:
            msg = f"Unexpected parser node type: {node!r}"
            raise TypeError(msg)

    builder._curEl = curEl
    builder._pIdx = pIdx


class TreeBuilder:
    """Constructs a Python Element tree directly from parser events, handling HTML head/body placement and auto-closing."""

    # `_elStack[0]` is always `_rootContainer` (head, body, or fragment container); open user elements
    # occupy `_elStack[1:]` and `_curEl` is always `_elStack[-1]`. html/head/body start tags are never
    # pushed — their attributes are deferred and merged in `finish()`.
    __slots__ = (
        "_body",
        "_curEl",
        "_deferredBodyEls",
        "_deferredHeadEls",
        "_deferredHtmlEls",
        "_elStack",
        "_head",
        "_html",
        "_inHead",
        "_index",
        "_pIdx",
        "_rootContainer",
    )

    _html: Element
    _head: Element
    _body: Element | None
    _rootContainer: Element
    _curEl: Element
    _index: DocumentIndex | None
    _elStack: list[Element]
    # Stack index of the sole open `<p>` (or -1): at most one `<p>` can exist on `_elStack`
    # because opening `<p>` always auto-closes any earlier `<p>` via `AUTO_CLOSE_P_START_ELEMENTS`.
    _pIdx: int
    _inHead: bool
    _deferredHtmlEls: list[Element]
    _deferredHeadEls: list[Element]
    _deferredBodyEls: list[Element]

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
        self._deferredHtmlEls = []
        self._deferredHeadEls = []
        self._deferredBodyEls = []
        self._elStack = [self._rootContainer]
        self._pIdx = -1

    def finishFragment(self) -> Element:
        """Close all open tags and return the detached `<bs-fragment-container>` element."""
        self.autoCloseAll()
        return self._rootContainer

    def finish(self) -> BuiltDocument:
        """Close all open tags, apply deferred root attributes, and return `BuiltDocument(html, head, body)`."""
        if self._inHead:
            self.startBody()
        self.autoCloseAll()
        assert self._body is not None
        if self._index is not None:
            # Flip building=False before applying deferred attributes to root/head/body
            # so any attributes/classes added to them mark buckets dirty if needed.
            self._index.building = False
        if self._deferredHtmlEls:
            for src in self._deferredHtmlEls:
                src.transferAttributes(self._html, mergeClass=True)
        if self._deferredHeadEls:
            for src in self._deferredHeadEls:
                src.transferAttributes(self._head, mergeClass=True)
        if self._deferredBodyEls:
            for src in self._deferredBodyEls:
                src.transferAttributes(self._body, mergeClass=True)
        return BuiltDocument(self._html, self._head, self._body)

    def _handleRootTag(self, el: Element, *, closeAll: bool) -> None:
        """Defer attributes from `<html>`/`<head>`/`<body>` tags for merging in `finish()`."""
        tagName = el._tag
        if tagName == "html":
            if el.hasAttrs():
                self._deferredHtmlEls.append(el)
        elif tagName == "head":
            if el.hasAttrs():
                self._deferredHeadEls.append(el)
        else:
            if self._inHead:
                self.startBody()
            if el.hasAttrs():
                self._deferredBodyEls.append(el)
        if closeAll:
            self.autoCloseAll()

    def _appendElement(self, el: Element) -> None:
        """Transition to `<body>`, run auto-closing/implicit `<tbody>`, and attach `el` to `_curEl`."""
        tagName = el._tag
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody()
        if len(self._elStack) > 1 and tagName in _AUTO_CLOSE_START_TRIGGERS:
            self.autoCloseStart(tagName)
        if tagName == "tr" and len(self._elStack) > 1 and self._curEl._tag == "table":
            self.startTag(Element.newEmpty("tbody"))
        parent = self._curEl
        parent.children.append(el)
        el.parent = parent
        last = parent._lastChildEl
        if last is None:
            parent._firstChildEl = el
            parent._lastChildEl = el
            el._sibOrder = 1.0
        else:
            last._nextEl = el
            el._prevEl = last
            parent._lastChildEl = el
            el._sibOrder = last._sibOrder + 1.0
        if self._index is not None:
            self._index.registerDuringBuild(el)

    def startTag(self, el: Element) -> None:
        """Emit an opening element, handling root-element deferral, head-to-body transitions, and HTML auto-closing."""
        tagName = el._tag
        if tagName in _ROOT_TAGS:
            self._handleRootTag(el, closeAll=False)
            return
        self._appendElement(el)
        if tagName == "p":
            self._pIdx = len(self._elStack)
        self._elStack.append(el)
        self._curEl = el

    def endTag(self, tagName: str) -> None:
        """Emit a closing tag, auto-closing intermediate open elements when needed."""
        elStack = self._elStack
        if len(elStack) > 1 and tagName == elStack[-1]._tag:
            # Simple case
            elStack.pop()
            if self._pIdx >= len(elStack):
                self._pIdx = -1
            self._curEl = elStack[-1]
            return
        if self._inHead and tagName in elements.HEAD_ELEMENTS:
            for i in range(len(elStack) - 1, 0, -1):
                if elStack[i]._tag == tagName:
                    del elStack[i:]
                    if self._pIdx >= i:
                        self._pIdx = -1
                    self._curEl = elStack[-1]
                    break
            return
        # Any non-head end tag (including `</head>` or `</html>`) terminates `<head>` and enters `<body>`.
        self.startBody()
        if tagName in _ROOT_TAGS:
            self.autoCloseAll()
            return
        if tagName in elements.HEADING_ELEMENTS:
            # People regularly close headings with the wrong tag. They can't nest,
            # so when I see a heading end tag, just close whatever heading is open.
            for i in range(len(elStack) - 1, 0, -1):
                if elStack[i]._tag in elements.HEADING_ELEMENTS:
                    del elStack[i:]
                    if self._pIdx >= i:
                        self._pIdx = -1
                    self._curEl = elStack[-1]
                    return
            return
        if tagName == "li":
            # Per HTML list-item scoping, </li> cannot cross an enclosing <ul>/<ol>.
            self.virtualClose(("li",), ("ol", "ul"))
            return
        if tagName in ("dt", "dd"):
            # Per HTML scoping, </dt>/</dd> cannot cross an enclosing <dl>.
            self.virtualClose((tagName,), ("dl",))
            return
        for i in range(len(elStack) - 1, 0, -1):
            if elStack[i]._tag == tagName:
                del elStack[i:]
                if self._pIdx >= i:
                    self._pIdx = -1
                self._curEl = elStack[-1]
                return

    def selfClosedTag(self, el: Element) -> None:
        """Emit a void/self-closed element without pushing onto the open-element stack."""
        if el._tag in _ROOT_TAGS:
            self._handleRootTag(el, closeAll=True)
            return
        self._appendElement(el)

    def characters(self, chars: str) -> None:
        """Append character data, transitioning from `<head>` to `<body>` on non-whitespace text."""
        if not chars:
            return
        if self._inHead and len(self._elStack) == 1 and not chars.isspace():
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
            self._pIdx = -1
            body = Element.newEmpty("body")
            self._html.children.append(body)
            body.parent = self._html
            self._html._linkAppendEl(body)
            if self._index is not None:
                self._index.registerDuringBuild(body)
            self._body = body
            self._rootContainer = body
            self._elStack[:] = (body,)
            self._curEl = body

    def autoCloseAll(self) -> None:
        """Close all open user elements on `_elStack`."""
        if len(self._elStack) > 1:
            del self._elStack[1:]
            self._pIdx = -1
            self._curEl = self._rootContainer

    def autoCloseStart(self, tagName: str) -> None:
        """Close any HTML elements implicitly terminated by opening `tagName`."""
        if len(self._elStack) <= 1:
            return
        if self._pIdx >= 0 and tagName in elements.AUTO_CLOSE_P_START_ELEMENTS:
            del self._elStack[self._pIdx :]
            self._pIdx = -1
            self._curEl = self._elStack[-1]
        if rules := elements.AUTO_CLOSE_START_RULES.get(tagName):
            for closeTags, scopes in rules:
                self.virtualClose(closeTags, scopes)

    def virtualClose(self, tags: t.Collection[str], scopes: t.Collection[str] | None = None) -> None:
        """If any tag in `tags` is open within `scopes`, close it and everything nested inside it."""
        elStack = self._elStack
        i = len(elStack) - 1
        while i > 0:
            tName = elStack[i]._tag
            if tName in tags:
                del elStack[i:]
                if self._pIdx >= i:
                    self._pIdx = -1
                self._curEl = elStack[-1]
                return
            if scopes and tName in scopes:
                return
            i -= 1
