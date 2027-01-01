"""Open-element `TagStack` tracking HTML opacity, auto-closing rules, scoping barriers, and nesting validation."""

# pylint: disable=protected-access
from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from typing import ClassVar

from ... import messages as m
from ... import t
from .. import elements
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
    Text,
)

if t.TYPE_CHECKING:
    from .stream import Stream  # pylint: disable=cyclic-import


class BlockParent(t.NamedTuple):
    """An active Markdown-synthesized block element recorded on `TagStack._blockParents`."""

    depth: int
    tag: str


class ParentContext(t.NamedTuple):
    """The `(parentTag, grandparentTag)` pair for direct-child container validation."""

    parent: str | None
    grandparent: str | None


type ShorthandSigils = tuple[str, str]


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
    # All counter updates flow through `pushEntry()` and `popEntry()`.
    _opaqueCount: int = 0
    _noTypoCount: int = 0
    _macroOverrideCount: int = 0
    _prodCount: int = 0
    _containerCount: int = 0
    _pCount: int = 0
    _lastMarkdownClosedParagraph: tuple[str, str] | None = None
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

    def inNoTypographyElement(self) -> bool:
        """Return True if any currently open element suppresses typography fixups."""
        return self._noTypoCount > 0

    def macroModeOverride(self) -> bool | None:
        """Return innermost `bs-macros` (True) or `bs-no-macros` (False) override on the stack, or None."""
        if not self._macroOverrideCount:
            return None
        for entry in reversed(self.tags):
            if entry.macroMode is not None:
                return entry.macroMode
        return None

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
        if entry.macroMode is not None:
            self._macroOverrideCount += 1
        tag = entry.startTag.tag
        if tag in elements.NO_TYPOGRAPHY_ELEMENTS:
            self._noTypoCount += 1
        if tag in _DIRECT_PARENT_CONTAINERS:
            self._containerCount += 1
        elif tag == "p":
            self._pCount += 1
            self._lastMarkdownClosedParagraph = None
        self._tagCounts[tag] = self._tagCounts.get(tag, 0) + 1

    def popEntry(self, index: int = -1) -> TagStackEntry:
        """Pop the entry at `index` (default top) from the stack and update opacity, prod, and per-tag counters."""
        entry = self.tags.pop(index)
        if entry.isOpaque:
            self._opaqueCount -= 1
        if entry.isProd:
            self._prodCount -= 1
        if entry.macroMode is not None:
            self._macroOverrideCount -= 1
        tag = entry.startTag.tag
        if tag in elements.NO_TYPOGRAPHY_ELEMENTS:
            self._noTypoCount -= 1
        if tag in _DIRECT_PARENT_CONTAINERS:
            self._containerCount -= 1
        elif tag == "p":
            self._pCount -= 1
        self._tagCounts[tag] -= 1
        return entry

    def closeParagraphForMarkdown(self, index: int, blockLoc: str) -> None:
        """Close the open HTML paragraph and remember where Markdown closed it."""
        entry = self.popEntry(index)
        self._lastMarkdownClosedParagraph = (entry.startTag.loc, blockLoc)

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

    def checkDirectParent(self, tag: str, node: ParserNode) -> None:
        """If the immediate open element is an HTML list/dl/div container (not shadowed by a Markdown block), verify `tag`."""
        if (
            self._containerCount
            and self.tags
            and self.tags[-1].startTag.tag in _DIRECT_PARENT_CONTAINERS
            and not (self._blockParents and self._blockParents[-1][0] >= len(self.tags))
        ):
            self.verifyDirectParent(tag, node)

    def updateStartTag(self, node: StartTag) -> bool:
        """Update the open-element stack for a `StartTag` and return True if opacity or prod state changed."""
        prevOpaque = self._opaqueCount
        prevProd = self._prodCount
        tag = node.tag
        if self.tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
            self.autoCloseStart(tag, node)
        if self._containerCount:
            self.checkDirectParent(tag, node)
        entry = object.__new__(TagStackEntry)
        entry.startTag = node
        el = node._el
        rareBs = el.rareBs
        entry.isOpaque = tag in self.opaqueTags or (rareBs is not None and "bs-opaque" in rareBs)
        entry.isProd = el.classes is not None and "prod" in el.classes
        if rareBs is not None and "bs-no-macros" in rareBs:
            entry.macroMode = False
        elif rareBs is not None and "bs-macros" in rareBs:
            entry.macroMode = True
        else:
            entry.macroMode = None
        self.pushEntry(entry)
        if tag in _TAG_CONTEXT_REQS:
            self.verifyTagContext(node)
        return self._opaqueCount != prevOpaque or self._prodCount != prevProd

    def updateEndTag(self, node: EndTag) -> bool:
        """Update the open-element stack for an `EndTag` and return True if opacity or prod state changed."""
        prevOpaque = self._opaqueCount
        prevProd = self._prodCount
        tag = node.tag
        if self.tags and tag in _AUTO_CLOSE_END_TAGS and (tag in elements.AUTO_CLOSE_END_RULES or self._pCount):
            self.autoCloseEnd(tag, node)
        if self.tags and self.tags[-1].matchesEndTag(node):
            self.popEntry()
            return self._opaqueCount != prevOpaque or self._prodCount != prevProd
        if tag in ("html", "head", "body", "main"):
            # If your boilerplate closes these for safety,
            # but they're not actually open,
            # that's fine
            return self._opaqueCount != prevOpaque or self._prodCount != prevProd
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
                return self._opaqueCount != prevOpaque or self._prodCount != prevProd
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
            paragraphHint = ""
            if tag == "p" and self._lastMarkdownClosedParagraph is not None:
                startLoc, blockLoc = self._lastMarkdownClosedParagraph
                self._lastMarkdownClosedParagraph = None
                paragraphHint = (
                    f"\nThe last <p>, opened at {startLoc}, was implicitly closed at {blockLoc} when a Markdown block started."
                    + " Use separate paragraphs or wrap them in a <div>."
                )
            m.die(
                f"Saw an end tag {node}, but there's no open element corresponding to it.{openTagsMsg}{paragraphHint}",
                lineNum=node.loc,
            )
        return self._opaqueCount != prevOpaque or self._prodCount != prevProd

    def update(self, node: ParserNode) -> bool:
        """Update the open-element stack for `node` and return True if opacity or prod state changed."""
        # pylint: disable=unidiomatic-typecheck  # Exact concrete-node checks avoid isinstance() overhead on the hot path.
        if type(node) is StartTag:
            return self.updateStartTag(node)
        if type(node) is EndTag:
            return self.updateEndTag(node)
        if (
            type(node) is RawText
            or type(node) is SafeText
            or type(node) is EmphDelim
            or type(node) is Comment
            or type(node) is Doctype
        ):
            return False
        if type(node) is SelfClosedTag:
            prevOpaque = self._opaqueCount
            prevProd = self._prodCount
            tag = node.tag
            if self.tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            if self._containerCount:
                self.checkDirectParent(tag, node)
            return self._opaqueCount != prevOpaque or self._prodCount != prevProd
        if type(node) is RawElement or type(node) is SafeElement:
            prevOpaque = self._opaqueCount
            prevProd = self._prodCount
            tag = node.tag
            if self.tags and tag in _AUTO_CLOSE_START_TAGS and (tag in elements.AUTO_CLOSE_START_RULES or self._pCount):
                self.autoCloseStart(tag, node)
            # `<pre class=include>` is replaced in-place with included `<li>`/`<dt>`/`<dd>` content later.
            if self._containerCount and node.startTag.getAttr("bs-datablock-type") != "include":
                self.checkDirectParent(tag, node)
            return self._opaqueCount != prevOpaque or self._prodCount != prevProd
        if isinstance(node, (Text, Comment, Doctype)):
            return False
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
            if checkContainer:
                self.checkDirectParent(tag, node)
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
    macroMode: bool | None = field(init=False)

    def __post_init__(self, opaqueTags: t.AbstractSet[str]) -> None:
        """Compute `isOpaque`, `isProd`, and `macroMode` from the element's tag name, classes, and attributes."""
        st = self.startTag
        tag = st.tag
        el = st._el
        rareBs = el.rareBs
        self.isOpaque = tag in opaqueTags or (rareBs is not None and "bs-opaque" in rareBs)
        self.isProd = el.classes is not None and "prod" in el.classes
        if rareBs is not None and "bs-no-macros" in rareBs:
            self.macroMode = False
        elif rareBs is not None and "bs-macros" in rareBs:
            self.macroMode = True
        else:
            self.macroMode = None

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
