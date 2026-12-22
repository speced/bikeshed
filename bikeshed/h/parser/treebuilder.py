# pylint: disable=protected-access
from __future__ import annotations

import hashlib
import re

from ... import t
from .. import elements
from ..index import DocumentIndex
from ..tree import Element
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
    unescapeHtml,
)

if t.TYPE_CHECKING:
    from .stream import Stream

_ASCII_WS_RE = re.compile(r"[ \t\n\r\f]+")


def hashSourceText(text: str) -> str:
    """Hash `text` into 8 lowercase MD5 hex chars after collapsing and trimming HTML ASCII whitespace."""
    return hashlib.md5(_ASCII_WS_RE.sub(" ", text).strip().encode("utf-8")).hexdigest()[:8]


def _needsContentHash(el: Element, issueClass: str) -> bool:
    tag = el._tag
    if tag == "assert":
        return True
    if tag == "div" and el.rareBs is not None and "bs-assert" in el.rareBs:
        return True
    classes = el.classes
    if classes is not None and ("example" in classes or issueClass in classes):
        return el.attrs is None or "id" not in el.attrs
    return False


def _stampContentHash(el: Element, rawInner: str) -> None:
    digest = hashSourceText(rawInner)
    if el.rareBs is None:
        el.rareBs = {"bs-content-hash": digest}
    else:
        el.rareBs["bs-content-hash"] = digest


# This module turns a stream of already-parsed ParserNodes directly into a bespoke
# Python Element tree (and optional live DocumentIndex), handling HTML auto-closing
# and head/body placement without going through SAX or LXML.

_ROOT_TAGS: frozenset[str] = frozenset(("html", "head", "body"))
_AUTO_CLOSE_START_TRIGGERS: frozenset[str] = (
    elements.AUTO_CLOSE_P_START_ELEMENTS
    | elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS.keys()
    | elements.AUTO_CLOSE_START_RULES.keys()
)
_SPECIAL_START_TAGS: frozenset[str] = (
    _ROOT_TAGS
    | elements.VOID_ELEMENTS
    | frozenset(("tr",))
    | elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS.keys()
    | elements.AUTO_CLOSE_START_RULES.keys()
)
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
    Return the `Element` for a parsed tag node, adopting its pre-built `_el`
    (cloning only if already attached) and stamping source line/context info.
    """
    el = node._el
    if el.parent is not None or el.index is not None or el.children:
        el = el.clone(deep=False)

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
    openHashes = builder._openHashes
    curEl = builder._curEl
    inHead = builder._inHead
    pIdx = builder._pIdx
    index = builder._index
    byTag: dict[str, dict[Element, None]] = index.byTag if index is not None else _EMPTY_BY_TAG

    # Cache per-Stream config and bound `s.loc` across consecutive StartTags from the same Stream.
    lastS = None
    lastRawHtml = False
    lastCtx: str | None = None
    lastIssueClass = "issue"
    lastLoc: t.Callable[[int], str] | None = None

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
            s = node.s
            if s is not None and s is not lastS:
                lastS = s
                cfg = s.config
                lastRawHtml = cfg.rawHtml
                lastCtx = cfg.context
                lastIssueClass = cfg.issueClass
                lastLoc = s.loc
            if el.parent is None and el.index is None and not el.children:
                if s is not None and not lastRawHtml:
                    if el.lineNumber is None:
                        assert lastLoc is not None
                        el.lineNumber = lastLoc(node.start)
                    if el.parseContext is None:
                        el.parseContext = lastCtx
            else:
                el = _elementFromNode(node)  # type: ignore[arg-type]
            tagName: str = el._tag
            if not inHead and tagName not in specialStartTags:
                if pIdx >= 0 and tagName in autoClosePStart:
                    if openHashes:
                        builder._closeFrom(pIdx, s, node.start)
                    else:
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
                if (
                    s is not None
                    and not lastRawHtml
                    and (tagName == "assert" or el.classes is not None or el.rareBs is not None)
                    and _needsContentHash(el, lastIssueClass)
                ):
                    openHashes[len(elStack)] = (el, s, node.end)
                elStack.append(el)
                curEl = el
            else:
                builder._curEl = curEl
                builder._pIdx = pIdx
                if tagName in voidEls:
                    selfClosedTag(el, closeStream=s, closePos=node.start)
                else:
                    startTag(el, closeStream=s, closePos=node.start)
                    if (
                        s is not None
                        and not lastRawHtml
                        and builder._curEl is el
                        and _needsContentHash(el, lastIssueClass)
                    ):
                        openHashes[len(elStack) - 1] = (el, s, node.end)
                curEl = builder._curEl
                inHead = builder._inHead
                pIdx = builder._pIdx
        elif nodeType is EndTag:
            tagName = node.tag  # type: ignore[attr-defined]
            if len(elStack) > 1 and tagName == curEl._tag:
                if openHashes:
                    builder._closeFrom(len(elStack) - 1, node.s, node.start)
                else:
                    elStack.pop()
                if tagName == "p":
                    pIdx = -1
                curEl = elStack[-1]
            else:
                builder._curEl = curEl
                builder._pIdx = pIdx
                endTag(tagName, closeStream=node.s, closePos=node.start)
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
            selfClosedTag(_elementFromNode(node), closeStream=node.s, closePos=node.start)  # type: ignore[arg-type]
            curEl = builder._curEl
            inHead = builder._inHead
            pIdx = builder._pIdx
        elif nodeType is RawElement or nodeType is SafeElement:
            builder._curEl = curEl
            builder._pIdx = pIdx
            st = node.startTag  # type: ignore[attr-defined]
            el = _elementFromNode(st)
            rawStream = st.s
            if (
                rawStream is not None
                and not rawStream.config.rawHtml
                and _needsContentHash(el, rawStream.config.issueClass)
            ):
                if el.rareBs is not None and "bs-was-xmp" in el.rareBs:
                    closingTag = "</xmp>"
                elif node.tag == "pre" and rawStream.chars.endswith("</script>", st.end, node.end):  # type: ignore[attr-defined]
                    closingTag = "</script>"
                else:
                    closingTag = f"</{node.tag}>"  # type: ignore[attr-defined]
                innerEnd = (
                    node.end - len(closingTag) if rawStream.chars.endswith(closingTag, st.end, node.end) else node.end
                )
                _stampContentHash(el, rawStream.chars[st.end : innerEnd])
            startTag(el, closeStream=node.s, closePos=node.start)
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
        "_openHashes",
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
    _openHashes: dict[int, tuple[Element, Stream, int]]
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
        self._openHashes = {}
        self._pIdx = -1

    def _closeFrom(
        self,
        newLen: int,
        closeStream: Stream | None = None,
        closePos: int = 0,
        *,
        eof: bool = False,
    ) -> None:
        openHashes = self._openHashes
        if openHashes:
            for idx in [k for k in openHashes if k >= newLen]:
                el, openStream, innerStart = openHashes.pop(idx)
                if closeStream is openStream and closePos >= innerStart:
                    _stampContentHash(el, openStream.chars[innerStart:closePos])
                elif eof:
                    _stampContentHash(el, openStream.chars[innerStart:])
        del self._elStack[newLen:]
        if self._pIdx >= newLen:
            self._pIdx = -1
        self._curEl = self._elStack[-1]

    def finishFragment(self) -> Element:
        """Close all open tags and return the detached `<bs-fragment-container>` element."""
        self.autoCloseAll(eof=True)
        return self._rootContainer

    def finish(self) -> BuiltDocument:
        """Close all open tags, apply deferred root attributes, and return `BuiltDocument(html, head, body)`."""
        if self._inHead:
            self.startBody(eof=True)
        self.autoCloseAll(eof=True)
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

    def _handleRootTag(
        self,
        el: Element,
        *,
        closeAll: bool,
        closeStream: Stream | None = None,
        closePos: int = 0,
    ) -> None:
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
                self.startBody(closeStream=closeStream, closePos=closePos)
            if el.hasAttrs():
                self._deferredBodyEls.append(el)
        if closeAll:
            self.autoCloseAll(closeStream=closeStream, closePos=closePos)

    def _appendElement(
        self,
        el: Element,
        *,
        closeStream: Stream | None = None,
        closePos: int = 0,
    ) -> None:
        """Transition to `<body>`, run auto-closing/implicit `<tbody>`, and attach `el` to `_curEl`."""
        tagName = el._tag
        if self._inHead and tagName not in elements.HEAD_ELEMENTS:
            self.startBody(closeStream=closeStream, closePos=closePos)
        if len(self._elStack) > 1 and tagName in _AUTO_CLOSE_START_TRIGGERS:
            self.autoCloseStart(tagName, closeStream=closeStream, closePos=closePos)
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

    def startTag(self, el: Element, *, closeStream: Stream | None = None, closePos: int = 0) -> None:
        """Emit an opening element, handling root-element deferral, head-to-body transitions, and HTML auto-closing."""
        tagName = el._tag
        if tagName in _ROOT_TAGS:
            self._handleRootTag(el, closeAll=False, closeStream=closeStream, closePos=closePos)
            return
        self._appendElement(el, closeStream=closeStream, closePos=closePos)
        if tagName == "p":
            self._pIdx = len(self._elStack)
        self._elStack.append(el)
        self._curEl = el

    def endTag(self, tagName: str, *, closeStream: Stream | None = None, closePos: int = 0) -> None:
        """Emit a closing tag, auto-closing intermediate open elements when needed."""
        elStack = self._elStack
        if len(elStack) > 1 and tagName == elStack[-1]._tag:
            # Simple case
            self._closeFrom(len(elStack) - 1, closeStream, closePos)
            return
        if self._inHead and tagName in elements.HEAD_ELEMENTS:
            for i in range(len(elStack) - 1, 0, -1):
                if elStack[i]._tag == tagName:
                    self._closeFrom(i, closeStream, closePos)
                    break
            return
        # Any non-head end tag (including `</head>` or `</html>`) terminates `<head>` and enters `<body>`.
        self.startBody(closeStream=closeStream, closePos=closePos)
        if tagName in _ROOT_TAGS:
            self.autoCloseAll(closeStream=closeStream, closePos=closePos)
            return
        if tagName in elements.HEADING_ELEMENTS:
            # People regularly close headings with the wrong tag. They can't nest,
            # so when I see a heading end tag, just close whatever heading is open.
            for i in range(len(elStack) - 1, 0, -1):
                if elStack[i]._tag in elements.HEADING_ELEMENTS:
                    self._closeFrom(i, closeStream, closePos)
                    return
            return
        if tagName == "li":
            # Per HTML list-item scoping, </li> cannot cross an enclosing <ul>/<ol>.
            self.virtualClose(("li",), ("ol", "ul"), closeStream=closeStream, closePos=closePos)
            return
        if tagName in ("dt", "dd"):
            # Per HTML scoping, </dt>/</dd> cannot cross an enclosing <dl>.
            self.virtualClose((tagName,), ("dl",), closeStream=closeStream, closePos=closePos)
            return
        for i in range(len(elStack) - 1, 0, -1):
            if elStack[i]._tag == tagName:
                self._closeFrom(i, closeStream, closePos)
                return

    def selfClosedTag(self, el: Element, *, closeStream: Stream | None = None, closePos: int = 0) -> None:
        """Emit a void/self-closed element without pushing onto the open-element stack."""
        if el._tag in _ROOT_TAGS:
            self._handleRootTag(el, closeAll=True, closeStream=closeStream, closePos=closePos)
            return
        self._appendElement(el, closeStream=closeStream, closePos=closePos)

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

    def startBody(self, *, closeStream: Stream | None = None, closePos: int = 0, eof: bool = False) -> None:
        """Transition from `<head>` to `<body>`, closing any remaining head elements."""
        if self._inHead:
            self._closeFrom(1, closeStream, closePos, eof=eof)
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

    def autoCloseAll(self, *, closeStream: Stream | None = None, closePos: int = 0, eof: bool = False) -> None:
        """Close all open user elements on `_elStack`."""
        if len(self._elStack) > 1:
            self._closeFrom(1, closeStream, closePos, eof=eof)

    def autoCloseStart(self, tagName: str, *, closeStream: Stream | None = None, closePos: int = 0) -> None:
        """Close any HTML elements implicitly terminated by opening `tagName`."""
        if len(self._elStack) <= 1:
            return
        if self._pIdx >= 0:
            if tagName in elements.AUTO_CLOSE_P_START_ELEMENTS:
                self._closeFrom(self._pIdx, closeStream, closePos)
            elif pScopes := elements.AUTO_CLOSE_P_SCOPED_START_ELEMENTS.get(tagName):
                self.virtualClose(("p",), pScopes, closeStream=closeStream, closePos=closePos)
        if rules := elements.AUTO_CLOSE_START_RULES.get(tagName):
            for closeTags, scopes in rules:
                self.virtualClose(closeTags, scopes, closeStream=closeStream, closePos=closePos)

    def virtualClose(
        self,
        tags: t.Collection[str],
        scopes: t.Collection[str] | None = None,
        *,
        closeStream: Stream | None = None,
        closePos: int = 0,
    ) -> None:
        """If any tag in `tags` is open within `scopes`, close it and everything nested inside it."""
        elStack = self._elStack
        i = len(elStack) - 1
        while i > 0:
            tName = elStack[i]._tag
            if tName in tags:
                self._closeFrom(i, closeStream, closePos)
                return
            if scopes and tName in scopes:
                return
            i -= 1
