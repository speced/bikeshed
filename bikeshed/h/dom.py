# pylint: disable=protected-access
from __future__ import annotations

import hashlib
import html
import re

from .. import t
from ..messages import die, warn
from . import elements, parser
from .index import INDEXED_ATTRS, INDEXED_BS_ATTRS, DocumentIndex, _orderKey
from .tree import Element


def unescape(string: str) -> str:
    return html.unescape(string)


# ---------------------------------------------------------------------------
# Fast indexed document queries (no CSS selector parsing)
# ---------------------------------------------------------------------------


def _getIndex(context: t.SpecT | Element) -> DocumentIndex | None:
    if isinstance(context, Element):
        idx = context.index
        return idx if idx is not None and context is idx.root else None
    return context.document.index


@t.overload
def sortInDocumentOrder(els: t.Iterable[Element]) -> list[Element]: ...


@t.overload
def sortInDocumentOrder[T](els: t.Iterable[T], *, key: t.Callable[[T], Element]) -> list[T]: ...


def sortInDocumentOrder(
    els: t.Iterable[t.Any],
    *,
    key: t.Callable[[t.Any], Element] | None = None,
) -> list[t.Any]:
    """Return `els` sorted in DOM document order using each element's `_sibOrder` path."""
    res = list(els)
    if len(res) <= 1:
        return res
    if key is None:
        res.sort(key=_orderKey)
    else:
        res.sort(key=lambda x: _orderKey(key(x)))
    return res


def findByTag(context: t.SpecT | Element, *tags: str, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None:
        if ordered:
            return idx.byTagsOrdered(*tags)
        if len(tags) == 1:
            b = idx.byTag.get(tags[0])
            return list(b) if b else []
        res: list[Element] = []
        for tag in tags:
            if b := idx.byTag.get(tag):
                res.extend(b)
        return res
    root = context if isinstance(context, Element) else context.document
    return list(root.iterElements(*tags))


def findFirstByTag(context: t.SpecT | Element, *tags: str) -> Element | None:
    idx = _getIndex(context)
    if idx is not None:
        els = idx.byTagsOrdered(*tags)
        return els[0] if els else None
    root = context if isinstance(context, Element) else context.document
    return next(root.iterElements(*tags), None)


def findByClass(context: t.SpecT | Element, *classes: str, ordered: bool = True) -> list[Element]:
    idx = _getIndex(context)
    if idx is not None:
        if ordered:
            return idx.byClassesOrdered(*classes)
        if len(classes) == 1:
            b = idx.byClass.get(classes[0])
            return list(b) if b else []
        seen: dict[Element, None] = {}
        for cls in classes:
            if b := idx.byClass.get(cls):
                seen.update(b)
        return list(seen)
    root = context if isinstance(context, Element) else context.document
    if len(classes) == 1:
        cls = classes[0]
        return [el for el in root.iterElements() if el.classes is not None and cls in el.classes]
    clsSet = frozenset(classes)
    return [el for el in root.iterElements() if el.classes is not None and not el.classes.isdisjoint(clsSet)]


def findFirstByClass(context: t.SpecT | Element, cls: str) -> Element | None:
    idx = _getIndex(context)
    if idx is not None:
        els = idx.byClassOrdered(cls)
        return els[0] if els else None
    root = context if isinstance(context, Element) else context.document
    for el in root.iterElements():
        if el.classes is not None and cls in el.classes:
            return el
    return None


def findByAttr(context: t.SpecT | Element, *attrs: str, ordered: bool = True) -> list[Element]:
    if not attrs:
        return []
    idx = _getIndex(context)
    if len(attrs) == 1:
        attr = attrs[0]
        if idx is not None and (attr == "id" or attr in INDEXED_ATTRS):
            if ordered:
                return idx.byAttrOrdered(attr)
            if attr == "id":
                return [el for b in idx.byId.values() for el in b]
            b = idx.byAttr.get(attr)
            return list(b) if b else []
        root = context if isinstance(context, Element) else context.document
        return [el for el in root.iterElements() if el.hasAttr(attr)]
    if idx is not None and all(a == "id" or a in INDEXED_ATTRS for a in attrs):
        if ordered:
            return idx.byAttrsOrdered(*attrs)
        seen: dict[Element, None] = {}
        for attr in attrs:
            if attr == "id":
                for b in idx.byId.values():
                    seen.update(b)
            elif b := idx.byAttr.get(attr):
                seen.update(b)
        return list(seen)
    root = context if isinstance(context, Element) else context.document
    return [el for el in root.iterElements() if el.hasAnyAttr(*attrs)]


def findByBs(context: t.SpecT | Element, *bsAttrs: str, ordered: bool = True) -> list[Element]:
    if not bsAttrs:
        return []
    idx = _getIndex(context)
    if len(bsAttrs) == 1:
        bsAttr = bsAttrs[0]
        if idx is not None and bsAttr in INDEXED_BS_ATTRS:
            if ordered:
                return idx.byBsOrdered(bsAttr)
            b = idx.byBs.get(bsAttr)
            return list(b) if b else []
        root = context if isinstance(context, Element) else context.document
        return [el for el in root.iterElements() if el.hasAttr(bsAttr)]
    if idx is not None and all(a in INDEXED_BS_ATTRS for a in bsAttrs):
        if ordered:
            return idx.byBsesOrdered(*bsAttrs)
        seen: dict[Element, None] = {}
        for bsAttr in bsAttrs:
            if b := idx.byBs.get(bsAttr):
                seen.update(b)
        return list(seen)
    root = context if isinstance(context, Element) else context.document
    return [el for el in root.iterElements() if el.hasAnyAttr(*bsAttrs)]


def findUnion(
    context: t.SpecT | Element,
    *,
    tags: t.Collection[str] = (),
    classes: t.Collection[str] = (),
    attrs: t.Collection[str] = (),
    bsAttrs: t.Collection[str] = (),
    ordered: bool = True,
) -> list[Element]:
    """Return deduplicated elements matching any of the given tags, classes, attrs, or bs-* attrs."""
    if not (tags or classes or attrs or bsAttrs):
        return []
    idx = _getIndex(context)
    if (
        idx is not None
        and (not attrs or all(a == "id" or a in INDEXED_ATTRS for a in attrs))
        and (not bsAttrs or all(a in INDEXED_BS_ATTRS for a in bsAttrs))
    ):
        seen: dict[Element, None] = {}
        if tags:
            byTag = idx.byTag
            for tag in tags:
                if b := byTag.get(tag):
                    seen.update(b)
        if classes:
            byClass = idx.byClass
            for cls in classes:
                if b := byClass.get(cls):
                    seen.update(b)
        if attrs:
            byAttr = idx.byAttr
            for attr in attrs:
                if attr == "id":
                    for b in idx.byId.values():
                        seen.update(b)
                elif b := byAttr.get(attr):
                    seen.update(b)
        if bsAttrs:
            byBs = idx.byBs
            for bsAttr in bsAttrs:
                if b := byBs.get(bsAttr):
                    seen.update(b)
        if ordered and len(seen) > 1:
            return sorted(seen, key=_orderKey)
        return list(seen)
    root = context if isinstance(context, Element) else context.document
    tagSet = frozenset(tags) if tags else None
    classSet = frozenset(classes) if classes else None
    allAttrs = (*attrs, *bsAttrs)
    res: list[Element] = []
    for el in root.iterElements():
        if (
            (tagSet is not None and el._tag in tagSet)
            or (classSet is not None and el.classes is not None and not el.classes.isdisjoint(classSet))
            or (allAttrs and el.hasAnyAttr(*allAttrs))
        ):
            res.append(el)
    return res


def findByLangClass(doc: t.SpecT) -> list[Element]:
    idx = doc.document.index
    if idx is not None:
        return idx.byLangClassOrdered()
    return [
        el
        for el in doc.document.iterElements()
        if el.classes is not None and any("lang-" in c or "language-" in c for c in el.classes)
    ]


_SECTION_HEADING_TAGS = ("h2", "h3", "h4", "h5", "h6")
_SECTION_HEADING_SET = frozenset(_SECTION_HEADING_TAGS)
_DFN_TAG_SET = frozenset(("dfn", *_SECTION_HEADING_TAGS))


def _inIgnoredSubtree(el: Element, ignored: dict[Element, None]) -> bool:
    cur: Element | None = el
    while cur is not None:
        if cur in ignored:
            return True
        cur = cur.parent
    return False


def isIgnored(el: Element) -> bool:
    """Return True if `el` or any of its ancestors has `bs-ignore` (`ignore`)."""
    idx = el.index
    if idx is not None:
        ignored = idx.byBs.get("bs-ignore")
        if not ignored:
            return False
        return _inIgnoredSubtree(el, ignored)
    cur: Element | None = el
    while cur is not None:
        if cur.rareBs is not None and "bs-ignore" in cur.rareBs:
            return True
        cur = cur.parent
    return False


def withoutIgnored(context: t.SpecT | Element, els: list[Element]) -> list[Element]:
    """Return `els` (from `context`'s document) excluding elements with `bs-ignore` on self or an ancestor."""
    if not els:
        return els
    idx = context.index if isinstance(context, Element) else context.document.index
    if idx is None:
        return [el for el in els if not isIgnored(el)]
    ignored = idx.byBs.get("bs-ignore")
    if not ignored:
        return els
    if not any(e._firstChildEl is not None for e in ignored):
        return [el for el in els if el not in ignored]
    return [el for el in els if not _inIgnoredSubtree(el, ignored)]


def isIgnoredHeading(el: Element) -> bool:
    """Return True if a heading is inside a `<blockquote>` or has `bs-ignore` on itself or an ancestor."""
    idx = el.index
    if idx is not None:
        ignored = idx.byBs.get("bs-ignore")
        hasBq = bool(idx.byTag.get("blockquote"))
        if not hasBq and not ignored:
            return False
        if ignored and el in ignored:
            return True
        cur = el.parent
        while cur is not None:
            if (hasBq and cur._tag == "blockquote") or (ignored is not None and cur in ignored):
                return True
            cur = cur.parent
        return False
    if el.rareBs is not None and "bs-ignore" in el.rareBs:
        return True
    cur = el.parent
    while cur is not None:
        if cur._tag == "blockquote" or (cur.rareBs is not None and "bs-ignore" in cur.rareBs):
            return True
        cur = cur.parent
    return False


def findHeadings(doc: t.SpecT) -> list[Element]:
    idx = doc.document.index
    if idx is not None:
        headings = idx.byTagsOrdered(*_SECTION_HEADING_TAGS)
        if not headings:
            return headings
        if not idx.byTag.get("blockquote"):
            return withoutIgnored(doc, headings)
        return [el for el in headings if not isIgnoredHeading(el)]
    return [el for el in doc.document.iterElements(*_SECTION_HEADING_TAGS) if not isIgnoredHeading(el)]


def findDfns(context: t.SpecT | Element) -> list[Element]:
    """
    Matches `config.dfnElementsSelector`, excluding elements inside an `[ignore]` subtree
    and heading-dfns inside `<blockquote>`:
    `dfn:not([bs-ignore]), h2[data-dfn-type], h3[data-dfn-type], h4[data-dfn-type], h5[data-dfn-type], h6[data-dfn-type]`.
    """
    idx = _getIndex(context)
    if idx is not None:
        dfnBucket = idx.byTag.get("dfn")
        dfnTypeBucket = idx.byAttr.get("data-dfn-type")
        headingDfns = (
            [el for el in dfnTypeBucket if el._tag in _SECTION_HEADING_SET and not isIgnoredHeading(el)]
            if dfnTypeBucket
            else []
        )
        if not headingDfns:
            if not dfnBucket:
                return []
            return withoutIgnored(context, idx.byTagOrdered("dfn"))
        res: list[Element] = []
        if dfnBucket:
            res.extend(withoutIgnored(context, list(dfnBucket)))
        res.extend(headingDfns)
        return idx.sortInDocumentOrder(res)
    root = context if isinstance(context, Element) else context.document
    res = []
    for el in root.iterElements():
        tag = el._tag
        if tag == "dfn":
            if not isIgnored(el):
                res.append(el)
        elif (
            tag in _SECTION_HEADING_SET
            and el.attrs is not None
            and "data-dfn-type" in el.attrs
            and not isIgnoredHeading(el)
        ):
            res.append(el)
    return res


def hasDfns(doc: t.SpecT) -> bool:
    idx = doc.document.index
    if idx is not None:
        dfnBucket = idx.byTag.get("dfn")
        if dfnBucket:
            if not idx.byBs.get("bs-ignore"):
                return True
            for el in dfnBucket:
                if not isIgnored(el):
                    return True
        dfnTypeBucket = idx.byAttr.get("data-dfn-type")
        if dfnTypeBucket:
            for el in dfnTypeBucket:
                if el._tag in _SECTION_HEADING_SET and not isIgnoredHeading(el):
                    return True
        return False
    return bool(findDfns(doc))


def hasByClass(doc: t.SpecT, cls: str) -> bool:
    idx = doc.document.index
    if idx is not None:
        return bool(idx.byClass.get(cls))
    return findFirstByClass(doc.document, cls) is not None


def hasByBsValue(doc: t.SpecT, bsAttr: str, value: str) -> bool:
    idx = doc.document.index
    if idx is not None and bsAttr in INDEXED_BS_ATTRS:
        bucket = idx.byBs.get(bsAttr)
        if not bucket:
            return False
        return any(el.rareBs is not None and el.rareBs.get(bsAttr) == value for el in bucket)
    return any(el.get(bsAttr) == value for el in doc.document.iterElements())


def allIds(doc: t.SpecT) -> set[str]:
    idx = doc.document.index
    if idx is not None:
        return set(idx.byId.keys())
    return {el.attrs["id"] for el in doc.document.iterElements() if el.attrs is not None and "id" in el.attrs}


def idMap(doc: t.SpecT) -> dict[str, Element]:
    idx = doc.document.index
    if idx is not None:
        return idx.idMap()
    return {el.attrs["id"]: el for el in doc.document.iterElements() if el.attrs is not None and "id" in el.attrs}


_SAFE_URL_FRAG_RE = re.compile(r"^[!$&'()*+,\-./0-9:;=?@A-Z_a-z~]*\Z")


def escapeUrlFrag(val: str) -> str:
    if _SAFE_URL_FRAG_RE.match(val) is not None:
        return val
    result = ""
    for char in val:
        if _validUrlUnit(char):
            result += char
        else:
            for b in char.encode("utf-8"):
                result += f"%{b:0>2x}"
    return result


def _validUrlUnit(char: str) -> bool:
    c = ord(char)
    if c < 0xA0:
        # ASCII range
        return (
            c in (0x21, 0x24)
            or 0x26 <= c <= 0x29
            or 0x2A <= c <= 0x3B
            or c == 0x3D
            or 0x3F <= c <= 0x5A
            or c == 0x5F
            or 0x61 <= c <= 0x7A
            or c == 0x7E
        )
    else:
        if 0xD800 <= c <= 0xDFFF or 0xFDD0 <= c <= 0xFDEF:
            return False
        if (c & 0xFFFF) in (0xFFFE, 0xFFFF):
            # Last two bytes are FFFE or FFFF
            return False
        return True


def _formatOuterAttr(k: str, v: str) -> str:
    if "&" in v:
        v = v.replace("&", "&amp;")
    # Prefer single quotes when `"` appears without `'` to match lxml's diagnostic output format.
    if '"' in v and "'" not in v:
        return f" {k}='{v}'"
    if '"' in v:
        v = v.replace('"', "&quot;")
    return f' {k}="{v}"'


def _escapeOuterText(text: str) -> str:
    if "&" in text:
        text = text.replace("&", "&amp;")
    if "<" in text:
        text = text.replace("<", "&lt;")
    if ">" in text:
        text = text.replace(">", "&gt;")
    return text


def _serializeOuterHTML(el: Element) -> str:
    out: list[str] = []
    voidEls = elements.VOID_ELEMENTS

    def _emit(node: Element) -> None:
        tag = node._tag
        out.append("<" + tag)
        if node.attrs or node.classes is not None:
            combined: list[tuple[str, str]] = []
            if node.attrs:
                combined.extend(node.attrs.items())
            if node.classes is not None:
                combined.append(("class", " ".join(sorted(node.classes))))
            combined.sort()
            for k, v in combined:
                out.append(_formatOuterAttr(k, v))
        out.append(">")
        if tag in voidEls:
            return
        for c in node.children:
            if isinstance(c, Element):
                _emit(c)
            else:
                out.append(_escapeOuterText(c))
        out.append(f"</{tag}>")

    _emit(el)
    return "".join(out)


def innerHTML(el: t.ElementT | None) -> str:
    if el is None:
        return ""
    parts: list[str] = []
    for c in el.children:
        if isinstance(c, Element):
            parts.append(_serializeOuterHTML(c))
        else:
            parts.append(_escapeOuterText(c))
    return "".join(parts)


def outerHTML(el: t.NodeT | None, literal: bool = False) -> str:
    if el is None:
        return ""
    if isinstance(el, str):
        return el
    if not literal and el.bsAutolinkSyntax is not None:
        return el.bsAutolinkSyntax
    return _serializeOuterHTML(el)


def _allAttrItems(node: Element, *, includeBs: bool = True) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if node.attrs:
        items.extend(node.attrs.items())
    if node.classes is not None:
        items.append(("class", " ".join(sorted(node.classes))))
    if includeBs:
        if node.lineNumber is not None:
            items.append(("bs-line-number", node.lineNumber))
        if node.parseContext is not None:
            items.append(("bs-parse-context", node.parseContext))
        if node.bsLt is not None:
            items.append(("bs-lt", node.bsLt))
        if node.bsAutolinkSyntax is not None:
            items.append(("bs-autolink-syntax", node.bsAutolinkSyntax))
        if node.bsLinkFor is not None:
            items.append(("bs-link-for", node.bsLinkFor))
        if node.bsSilentlyDedup:
            items.append(("bs-silently-dedup", ""))
        if node.bsNohighlight:
            items.append(("bs-nohighlight", ""))
        if node.bsDeco:
            items.append(("bs-deco", ""))
        if node.rareBs:
            items.extend(node.rareBs.items())
    items.sort()
    return items


def printNodeTree(node: t.NodeT, maxDepth: int | None = None, depth: int = 0) -> str:
    # Debugging tool
    if isinstance(node, str):
        content = repr(node)
        if len(content) > 60:
            content = content[:60] + " [...]"
        return "#text: " + content
    subLines: list[list[str]] = []
    s = f"{_serializeTag(node, includeBs=True, shortenAttrs=True)}"
    if len(s) > 60:
        s = f"<{node._tag} [...]>"
        subLines.append([])
        for k, v in _allAttrItems(node, includeBs=True):
            if len(v) < 80:
                subLines[0].append(f'# {k!s}="{escapeAttr(str(v))}"')
            else:
                subLines[0].append(f'# {k!s}="{escapeAttr(str(v[0:40]))}[...]"')
    if not maxDepth or depth < maxDepth:
        subLines.extend(printNodeTree(child, maxDepth, depth + 1).split("\n") for child in node.children)
    else:
        childCount = f"({len(node.children)} children)"
        if not subLines and len(s) < 40:
            s += " " + childCount
        else:
            subLines.append([childCount])
    if subLines:
        for childLines in subLines[:-1]:
            childLines[0] = " ├" + childLines[0]
            childLines[1:] = [" │" + line for line in childLines[1:]]
            s += "\n" + "\n".join(childLines)
        childLines = subLines[-1]
        childLines[0] = " ╰" + childLines[0]
        childLines[1:] = ["  " + line for line in childLines[1:]]
        s += "\n" + "\n".join(childLines)
    return s


def linkTextsFromElement(el: t.ElementT) -> list[str]:
    texts: list[str] = []
    dataLt = el.attrs.get("data-lt") if el.attrs is not None else None
    if dataLt == "":
        return []
    elif dataLt:
        if dataLt in ("|", "||", "|||"):
            texts = [dataLt]
        else:
            texts = [x.strip() for x in dataLt.split("|")]
    else:
        tag = el._tag
        if tag in ("dfn", "a"):
            texts = [el.textContent().strip()]
        elif tag in _SECTION_HEADING_SET:
            textEl = findFirstByClass(el, "content")
            if textEl is None:
                textEl = el
            texts = [textEl.textContent().strip()]
    localLt = el.attrs.get("data-local-lt") if el.attrs is not None else None
    if localLt:
        localTexts = [x.strip() for x in localLt.split("|")]
        for text in localTexts:
            if text in texts:
                # lt and local-lt both specify the same thing
                raise DuplicatedLinkText(text, texts + localTexts, el)
        texts += localTexts

    texts = [_WS_RE.sub(" ", x) for x in texts if x != ""]
    return texts


_WS_RE = re.compile(r"\s+")


class DuplicatedLinkText(Exception):
    def __init__(self, offendingText: str, allTexts: list[str], el: t.ElementT) -> None:
        super().__init__()
        self.offendingText = offendingText
        self.allTexts = allTexts
        self.el = el

    def __str__(self) -> str:
        return f"<Text '{self.offendingText}' shows up in both lt and local-lt>"


def firstLinkTextFromElement(el: t.ElementT) -> str | None:
    try:
        texts = linkTextsFromElement(el)
    except DuplicatedLinkText as e:
        texts = e.allTexts
    return texts[0] if len(texts) > 0 else None


def _serializeTag(el: t.ElementT, includeBs: bool = False, shortenAttrs: bool = False) -> str:
    # Serialize *just* the opening tag for the element.
    # Use when you want to output the HTML,
    # but it might be a container with a lot of content.
    tag = "<" + el._tag
    for n, v in _allAttrItems(el, includeBs=includeBs):
        if shortenAttrs and len(v) > 40:
            v = str(v[0:30]) + "[...]" + str(v[-5:])
        tag += f' {n!s}="{escapeAttr(str(v))}"'
    tag += ">"
    return tag


_FOLD_WS_RE = re.compile(r"[\s\xa0]+")


def foldWhitespace(text: str) -> str:
    # Fast-path: single-spaced printable ASCII (checked via `isascii()` to rule out NBSP \xa0 and
    # other Unicode whitespace, plus ASCII vertical/form-feed/CR/LF/tab) needs no regex pass.
    if (
        "\n" not in text
        and "\t" not in text
        and "  " not in text
        and text.isascii()
        and "\r" not in text
        and "\x0b" not in text
        and "\x0c" not in text
    ):
        return text
    return _FOLD_WS_RE.sub(" ", text)


def sortElements(el: t.Iterable[t.ElementT]) -> list[t.ElementT]:
    return sorted(el, key=lambda x: (x.lineNumber or "", x.textContent()))


def parseRawHTML(text: str, *, context: str, startLine: int = 1) -> list[t.NodeT]:
    config = parser.ParseConfig(rawHtml=True, context=context)
    container = parser.buildFragment(
        parser.nodesFromHtml(text, config, startLine=startLine, closeElements=True, context=context),
    )
    return container.clearChildren()


def parseBikeshedHTML(doc: t.SpecT, text: str, *, context: str, startLine: int = 1) -> list[t.NodeT]:
    config = parser.ParseConfig.fromSpec(doc, context=context)
    container = parser.buildFragment(
        parser.nodesFromHtml(text, config, startLine=startLine, closeElements=True, context=context),
    )
    return container.clearChildren()


def parseInto(
    container: t.ElementT,
    text: str,
    *,
    context: str,
    startLine: int = 1,
    allowEmpty: bool = False,
) -> t.ElementT:
    container.clearChildren()
    container.appendChild(*parseRawHTML(text, context=context, startLine=startLine), allowEmpty=allowEmpty)
    return container


def escapeHTML(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def escapeAttr(text: str) -> str:
    return text.replace("&", "&amp;").replace("'", "&apos;").replace('"', "&quot;")


def headingLevelOfElement(el: t.ElementT) -> str | None:
    for heading in relevantHeadings(el, levels=[2, 3, 4, 5, 6]):
        if heading.attrs is not None and "data-level" in heading.attrs:
            return heading.attrs["data-level"]
    return None


def relevantHeadings(startEl: t.ElementT, levels: list[int] | None = None) -> t.Generator[t.ElementT, None, None]:
    if levels is None:
        levels = [1, 2, 3, 4, 5, 6]
    tagNames = ["h" + str(level) for level in levels]
    currentHeadingLevel = float("inf")
    for el in _scopingElements(startEl, tagNames):
        if isIgnoredHeading(el):
            continue
        tagLevel = int(el._tag[1])
        if tagLevel < currentHeadingLevel:
            yield el
            currentHeadingLevel = tagLevel
        if tagLevel == 2:
            return


def collectLinksWithSectionNames(
    doc: t.SpecT,
    root: t.ElementT | None = None,
    links: dict[t.ElementT, str | None] | None = None,
    name: str | None = "Unnamed section",
    *,
    collapseWhitespace: bool = True,
    includeNestedLinks: bool = False,
) -> dict[t.ElementT, str | None]:
    # Iterative tree-walk to collect all links and compute their nearest section names along the way.
    if links is None:
        links = {}
    if root is None:
        root = doc.body
    headingEls = elements.HEADING_ELEMENTS
    wsSub = _WS_RE.sub
    stack: list[tuple[Element, str | None]] = []
    cur = root._firstChildEl
    curName = name
    while True:
        while cur is not None:
            ctag = cur._tag
            if ctag == "a":
                links[cur] = curName
                if not includeNestedLinks:
                    cur = cur._nextEl
                    continue
            elif ctag in headingEls and not isIgnoredHeading(cur):
                if cur.classes is not None and "no-ref" in cur.classes:
                    curName = None
                elif collapseWhitespace:
                    curName = wsSub(" ", cur.textContent().strip())
                else:
                    curName = cur.textContent()
            firstChild = cur._firstChildEl
            if firstChild is not None:
                nxt = cur._nextEl
                if nxt is not None:
                    # Save `(nxt, curName)` so headings nested inside `cur` don't leak past `cur`,
                    # matching `_scopingElements()` scoping rules.
                    stack.append((nxt, curName))
                cur = firstChild
                continue
            cur = cur._nextEl
        if not stack:
            break
        cur, curName = stack.pop()
    return links


def _scopingElements(startEl: t.ElementT, tags: list[str]) -> t.Generator[t.ElementT, None, None]:
    # Elements that could form a "scope" for the startEl
    # Ancestors, and preceding siblings of ancestors.
    # Maps to the things that can establish a counter scope.
    tagFilter = frozenset(tags)

    for sib in startEl.iterSiblings(preceding=True):
        if sib._tag in tagFilter:
            yield sib
    cur = startEl.parent
    while cur is not None:
        if cur._tag in tagFilter:
            yield cur
        for sib in cur.iterSiblings(preceding=True):
            if sib._tag in tagFilter:
                yield sib
        cur = cur.parent


def isElement(node: t.Any) -> t.TypeIs[t.ElementT]:
    return isinstance(node, Element)


def isNormative(doc: t.SpecT, el: t.ElementT) -> bool:
    # Returns whether the element is "informative" or "normative" with a crude algo.
    # Currently just tests whether the element is in a class=example or class=note block, or not.
    cached = el._normative
    if cached is not None:
        return cached
    if el.index is None:
        # Detached elements skip DocumentIndex attach/detach invalidation, so walk without caching.
        cur: t.ElementT | None = el
        while cur is not None:
            elClasses = cur.classes
            if elClasses:
                if not elClasses.isdisjoint(doc.informativeClassSet):
                    return False
                if "normative" in elClasses:
                    return True
            cur = cur.parent
        return True
    elClasses = el.classes
    if elClasses:
        if not elClasses.isdisjoint(doc.informativeClassSet):
            el._normative = False
            return False
        if "normative" in elClasses:
            el._normative = True
            return True
    parent = el.parent
    if parent is None:
        el._normative = True
        return True
    norm = isNormative(doc, parent)
    el._normative = norm
    return norm


def unfixTypography(text: str) -> str:
    if "’" in text:
        text = text.replace("’", "'")
    if "—<wbr>" in text:
        text = text.replace("—<wbr>", "--")
    return text


def hashContents(el: t.ElementT) -> str:
    # Hash the contents of an element into an 8-character lowercase hex MD5 digest.
    # Prefer the precomputed digest from the element's raw inner source slice (falling back to
    # textContent for synthetic or cross-stream elements), normalized for HTML ASCII whitespace
    # and encoded as UTF-8 so internal rendering tweaks do not churn generated IDs.
    if el.rareBs is not None and (precomputed := el.rareBs.get("bs-content-hash")) is not None:
        return precomputed
    return parser.hashSourceText(el.textContent())


def replaceMacrosTextly(text: str, macros: t.Mapping[str, str], context: str) -> str:
    def macroReplacer(match: t.Match) -> str:
        fullText = match.group(0)
        innerText = match.group(2)
        optional = match.group(3) == "?"
        if fullText.startswith("\\"):
            return fullText[1:]
        if fullText.startswith("[["):
            return fullText
        if innerText in macros:
            return macros[innerText]
        if optional:
            return ""
        pos = match.start()
        line = text.count("\n", 0, pos) + 1
        col = pos - text.rfind("\n", 0, pos)
        die(
            f"Found unmatched text macro {fullText}. Correct the macro, or escape it with a leading backslash.",
            lineNum=f"{line}:{col} of {context}",
        )
        return fullText

    return re.sub(r"(\\|\[)?\[([A-Z0-9-]*[A-Z][A-Z0-9-]*)(\??)\]", macroReplacer, text)


def fixupIDs(doc: t.SpecT, els: t.Iterable[t.ElementT]) -> None:
    if not isinstance(els, (list, tuple, set)):
        els = tuple(els)
    if not els:
        return
    addOldIDs(els)
    dedupIDs(doc)


def safeID(doc: t.SpecT, id: str) -> str:
    trans = doc.md.translateIDs
    if id in trans:
        return trans[id]
    return id


def uniqueID(*s: str) -> str:
    return hashlib.md5("".join(s).encode("utf-8")).hexdigest()[:8]


def addOldIDs(els: t.Iterable[t.ElementT]) -> None:
    for el in els:
        if el.rareBs is None or not (oldIdAttr := el.rareBs.get("bs-oldids")):
            continue
        oldIDs = [id.strip() for id in oldIdAttr.strip().split(",")]
        for oldID in oldIDs:
            el.prependChild(E.span({"id": oldID, "class": "bs-old-id"}))
        # Remove so repeated addOldIDs()/fixupIDs() passes don't duplicate spans.
        el.removeAttr("bs-oldids")


_ISSUE_ID_RE = re.compile(r"issue-[0-9a-fA-F]{8}$")


class _DupeGroup(t.NamedTuple):
    orderKey: tuple[float, ...]
    dupeId: str
    els: list[Element]


class _ElLocation(t.NamedTuple):
    sortKey: _SortableLineNumber
    el: Element
    approxLine: str | None


class _DupeComplaint(t.NamedTuple):
    sortKey: _SortableLineNumber
    message: str


def dedupIDs(doc: t.SpecT) -> None:
    idx = doc.document.index
    hasTranslateIds = bool(doc.md.translateIDs)
    dupesList: list[tuple[str, list[Element]]]
    seenIds: set[str] | None = None

    if idx is not None:
        if not idx.dupeIds:
            return
        dupesOrdered: list[_DupeGroup] = []
        for dupeId in list(idx.dupeIds):
            els = idx.byIdOrdered(dupeId)
            if len(els) > 1:
                dupesOrdered.append(_DupeGroup(_orderKey(els[0]), dupeId, els))
        if not dupesOrdered:
            return
        dupesOrdered.sort(key=lambda x: x.orderKey)
        dupesList = [(g.dupeId, g.els) for g in dupesOrdered]
        # When translateIDs is empty, idx.byId is kept live by el.set("id", ...) so no copy is needed.
        # With translateIDs, we need a separate set tracking both pre-translation `altId` and post-translation `newId`.
        if hasTranslateIds:
            seenIds = set(idx.byId.keys())
    else:
        firstSeen: dict[str, Element] = {}
        dupes: dict[str, list[Element]] = {}
        for el in doc.document.iterElements():
            elId = el.get("id")
            if elId is None:
                continue
            if elId in firstSeen:
                if elId in dupes:
                    dupes[elId].append(el)
                else:
                    dupes[elId] = [firstSeen[elId], el]
            else:
                firstSeen[elId] = el
        if not dupes:
            return
        dupesList = list(dupes.items())
        seenIds = set(firstSeen.keys())

    usedIds: t.Container[str]
    if idx is not None and seenIds is None:
        usedIds = idx.byId
    else:
        assert seenIds is not None
        usedIds = seenIds
    complaints: list[_DupeComplaint] = []
    renamedDfns: dict[Element, str] = {}
    for dupeId, els in dupesList:
        warnAboutDupes = not (dupeId.startswith("ref-for-") or _ISSUE_ID_RE.match(dupeId))
        complaintEls: list[Element] = []
        if warnAboutDupes:
            for el in els:
                if not el.bsSilentlyDedup:
                    complaintEls.append(el)
        # Prefer keeping `dupeId` on the first element that lacks a distinct unused `bs-alternate-id`
        # (e.g. a 0-arg `Foo()` colliding with an earlier `Foo(bar)` that has `dom-foo-foo-bar`).
        keeperIdx = 0
        for idxEl, el in enumerate(els):
            altId = el.rareBs.get("bs-alternate-id") if el.rareBs is not None else None
            if not altId or altId == dupeId or altId in usedIds:
                keeperIdx = idxEl
                break
        dedupIndex = 1
        for idxEl, el in enumerate(els):
            if idxEl == keeperIdx:
                continue
            altId = el.rareBs.get("bs-alternate-id") if el.rareBs is not None else None
            if altId and altId not in usedIds:
                newId = safeID(doc, altId) if hasTranslateIds else altId
                el.set("id", newId)
                if el._tag in _DFN_TAG_SET:
                    renamedDfns[el] = newId
                if seenIds is not None:
                    seenIds.add(altId)
                    seenIds.add(newId)
                if el in complaintEls:
                    complaintEls.remove(el)
                continue
            altId = f"{dupeId}{circledDigits(dedupIndex)}"
            while altId in usedIds:
                dedupIndex += 1
                altId = f"{dupeId}{circledDigits(dedupIndex)}"
            dedupIndex += 1
            newId = safeID(doc, altId) if hasTranslateIds else altId
            el.set("id", newId)
            if el._tag in _DFN_TAG_SET:
                renamedDfns[el] = newId
            if seenIds is not None:
                seenIds.add(altId)
                seenIds.add(newId)

        if len(complaintEls) > 1:
            elLocations = sorted(
                (
                    _ElLocation(_sortableLineNumber(approx := approximateLineNumber(el)), el, approx)
                    for el in complaintEls
                ),
                key=lambda x: x.sortKey,
            )
            details = ", ".join(f"<{loc.el._tag}> on line {loc.approxLine}" for loc in elLocations)
            complaints.append(_DupeComplaint(elLocations[0].sortKey, f"  '{dupeId}': {details}"))

    if renamedDfns and (refs := getattr(doc, "refs", None)) is not None:
        refs.updateLocalDfnUrls(renamedDfns)

    if complaints:
        complaints.sort(key=lambda x: x.sortKey)
        warn(
            "Multiple elements have the same id; deduping, but these IDs may not be stable across revisions:\n"
            + "\n".join(c.message for c in complaints),
        )


def approximateLineNumber(el: t.ElementT, setIntermediate: bool = True) -> str | None:
    if el.lineNumber:
        return el.lineNumber
    parent = el.parent
    if parent is None:
        return None
    approx = approximateLineNumber(parent, setIntermediate=setIntermediate)
    if approx is None:
        return None
    if approx[0].isdigit():
        approx = "~" + approx
    if setIntermediate:
        el.lineNumber = approx
    return approx


class _SortableLineNumber(t.NamedTuple):
    line: int = 0
    col: int = 0


_ZERO_LINE_NUMBER = _SortableLineNumber()


def _sortableLineNumber(approx: str | None) -> _SortableLineNumber:
    if not approx:
        return _ZERO_LINE_NUMBER
    lineStr, _, colStr = approx.lstrip("~").partition(":")
    try:
        line = int(lineStr)
    except ValueError:
        return _ZERO_LINE_NUMBER
    try:
        col = int(colStr)
    except ValueError:
        col = 0
    return _SortableLineNumber(line, col)


def parseLineNumber(el: t.ElementT) -> int | None:
    attr = el.lineNumber
    if not attr:
        return None
    try:
        return int(attr)
    except ValueError:
        try:
            return int(attr.partition(":")[0])
        except ValueError:
            return None


def contentLineOffset(el: t.ElementT) -> int | None:
    """
    Return the 0-based document line offset for 1-based line numbers inside `el`'s content,
    accounting for `bs-line-number-content-adjustment` (leading blank lines stripped by `dedentElement()`).
    Returns `None` if `el` has no parseable `bs-line-number`.
    """
    lineNum = parseLineNumber(el)
    if lineNum is None:
        return None
    adj = 0
    adjStr = el.get("bs-line-number-content-adjustment")
    if adjStr is not None:
        try:
            adj = int(adjStr)
        except ValueError:
            adj = 0
    return lineNum + adj - 1


_CIRCLED_DIGITS_TABLE = str.maketrans("0123456789", "⓪①②③④⑤⑥⑦⑧⑨")
_CIRCLED_DIGITS: tuple[str, ...] = tuple(str(i).translate(_CIRCLED_DIGITS_TABLE) for i in range(256))


def circledDigits(num: int) -> str:
    assert num >= 0
    if num < 256:
        return _CIRCLED_DIGITS[num]
    return str(num).translate(_CIRCLED_DIGITS_TABLE)


class _BodyFastPath(t.NamedTuple):
    docIndex: DocumentIndex
    excludedHead: Element | None


def _bodyFastPathExcluded(el: Element) -> _BodyFastPath | None:
    """
    Determine whether an indexed document-wide lookup can answer a query rooted at `el`.
    Returns `_BodyFastPath(idx, None)` when `el` is the document root, `_BodyFastPath(idx, head)`
    when `el` is the sole `<body>` sibling of `<head>` under `idx.root`, or `None` otherwise.
    """
    idx = el.index
    if idx is None or idx.root is None:
        return None
    root = idx.root
    if el is root:
        return _BodyFastPath(idx, None)
    if el.parent is root:
        head = root._firstChildEl
        if head is not None and head._nextEl is el and el._nextEl is None:
            return _BodyFastPath(idx, head)
    return None


def collectIds(el: t.ElementT, ids: dict[str, t.ElementT] | None = None) -> dict[str, t.ElementT]:
    if ids is None:
        ids = {}
    if (fast := _bodyFastPathExcluded(el)) is not None:
        idx, head = fast
        excluded: set[Element] | None = None
        if head is not None:
            ex: set[Element] = set()
            root = idx.root
            if root is not None and root.attrs is not None and "id" in root.attrs:
                ex.add(root)
            for hEl in head.iterElements():
                if hEl.attrs is not None and "id" in hEl.attrs:
                    ex.add(hEl)
            if ex:
                excluded = ex
        if excluded is None:
            for idVal, bucket in idx.byId.items():
                if idVal and idVal not in ids:
                    ids[idVal] = next(iter(bucket)) if len(bucket) == 1 else idx.byIdOrdered(idVal)[0]
        else:
            for idVal, bucket in idx.byId.items():
                if not idVal or idVal in ids:
                    continue
                if len(bucket) == 1:
                    cand = next(iter(bucket))
                    if cand not in excluded:
                        ids[idVal] = cand
                else:
                    for cand in idx.byIdOrdered(idVal):
                        if cand not in excluded:
                            ids[idVal] = cand
                            break
        return ids
    for child in el.iterElements():
        if child.attrs is not None:
            idVal = child.attrs.get("id")
            if idVal and idVal not in ids:
                ids[idVal] = child
    return ids


def collectAutolinks(el: t.ElementT, links: list[t.ElementT] | None = None) -> list[t.ElementT]:
    if links is None:
        links = []
    if (fast := _bodyFastPathExcluded(el)) is not None:
        idx, head = fast
        excluded = set(head.iterElements("a", "bs-link")) if head is not None else None
        if excluded is not None and not excluded:
            excluded = None
        found: list[Element] = []
        if bsLinks := idx.byTag.get("bs-link"):
            if excluded is None:
                found.extend(bsLinks)
            else:
                found.extend(child for child in bsLinks if child not in excluded)
        if aLinks := idx.byTag.get("a"):
            for child in aLinks:
                attrs = child.attrs
                if attrs is None or ("href" not in attrs and attrs.get("data-link-type") != "biblio"):
                    if excluded is not None and child in excluded:
                        continue
                    found.append(child)
        if len(found) > 1:
            if "a" in idx.dirtyTags or "bs-link" in idx.dirtyTags or (idx.byTag.get("bs-link") and idx.byTag.get("a")):
                found.sort(key=_orderKey)
        links.extend(found)
        return links
    for child in el.iterElements("a", "bs-link"):
        if child._tag == "bs-link" or (
            child.attrs is None or ("href" not in child.attrs and child.attrs.get("data-link-type") != "biblio")
        ):
            links.append(child)
    return links


def _hasUnmodifiedIdlPreAncestor(gp: Element, cache: dict[Element, bool]) -> bool:
    if (cached := cache.get(gp)) is not None:
        return cached
    cur: Element | None = gp
    while cur is not None:
        if cur.bsNohighlight or (cur.rareBs is not None and "bs-highlight" in cur.rareBs):
            cache[gp] = False
            return False
        cur = cur.parent
    cache[gp] = True
    return True


def collectSyntaxHighlightables(el: t.ElementT, els: list[t.ElementT] | None = None) -> list[t.ElementT]:
    if els is None:
        els = []
    if (fast := _bodyFastPathExcluded(el)) is not None:
        idx, head = fast
        excluded = set(head.iterElements("xmp", "pre", "code")) if head is not None else None
        candidates: list[Element] = []
        for tag in ("xmp", "pre"):
            if b := idx.byTag.get(tag):
                for child in b:
                    if excluded is None or child not in excluded:
                        candidates.append(child)
        if b := idx.byTag.get("code"):
            idlPreUnmodified: dict[Element, bool] = {}
            for child in b:
                if excluded is not None and child in excluded:
                    continue
                # Skip auto-generated <code bs-nohighlight> inside <dfn>/<a> in an unmodified <pre class="idl">:
                # determineHighlightLang always returns None and determineLineNumbers is a no-op.
                if (
                    child.bsNohighlight
                    and child.rareBs is None
                    and (p := child.parent) is not None
                    and (gp := p.parent) is not None
                    and gp._tag in ("pre", "xmp")
                    and gp.classes is not None
                    and "idl" in gp.classes
                    and _hasUnmodifiedIdlPreAncestor(gp, idlPreUnmodified)
                ):
                    continue
                candidates.append(child)
        els.extend(idx.sortInDocumentOrder(candidates))
        return els
    els.extend(el.iterElements("xmp", "pre", "code"))
    return els


def _attachFreshChildren(el: Element, children: tuple[t.NodeT | None, ...]) -> None:
    """Fast-path child attachment for a freshly created, empty, detached `Element`."""
    if len(children) == 1:
        c0 = children[0]
        if c0 is None:
            return
        if isinstance(c0, str):
            if c0:
                el.children.append(c0)
            return
        if c0.parent is not None:
            c0.remove()
        el.children.append(c0)
        c0.parent = el
        c0._prevEl = None
        c0._nextEl = None
        c0._sibOrder = 1.0
        el._firstChildEl = c0
        el._lastChildEl = c0
        return
    el.appendChild(*children, allowEmpty=True)


def createElement(
    tag: str,
    attrs: t.Mapping[str, str | None] | None = None,
    *children: t.NodeT | None,
) -> t.ElementT:
    el = Element(tag, attrs) if attrs else Element.newEmpty(tag)
    if children:
        _attachFreshChildren(el, children)
    return el


if t.TYPE_CHECKING:

    class _ElementCreatorFnT(t.Protocol):
        def __call__(
            self,
            attrsOrChild: t.Mapping[str, str | None] | t.NodeT | None = None,
            *children: t.NodeT | None,
        ) -> t.ElementT: ...


class _ElementCreationHelper:
    def __getattr__(self, name: str) -> _ElementCreatorFnT:
        attrName = name
        if name in ("inline", "block"):
            name = "bs-" + name

        def _creater(
            attrsOrChild: t.Mapping[str, str | None] | t.NodeT | None = None,
            *children: t.NodeT | None,
        ) -> t.ElementT:
            if attrsOrChild is None:
                el = Element.newEmpty(name)
                if children:
                    _attachFreshChildren(el, children)
                return el
            if isinstance(attrsOrChild, dict):
                el = Element(name, attrsOrChild) if attrsOrChild else Element.newEmpty(name)
                if children:
                    if len(children) == 1 and isinstance(children[0], str):
                        if children[0]:
                            el.children.append(children[0])
                    else:
                        _attachFreshChildren(el, children)
                return el
            if isinstance(attrsOrChild, str):
                el = Element.newEmpty(name)
                if not children:
                    if attrsOrChild:
                        el.children.append(attrsOrChild)
                else:
                    el.appendChild(attrsOrChild, *children, allowEmpty=True)
                return el
            if isinstance(attrsOrChild, Element):
                el = Element.newEmpty(name)
                if not children:
                    if attrsOrChild.parent is not None:
                        attrsOrChild.remove()
                    el.children.append(attrsOrChild)
                    attrsOrChild.parent = el
                    attrsOrChild._prevEl = None
                    attrsOrChild._nextEl = None
                    attrsOrChild._sibOrder = 1.0
                    el._firstChildEl = attrsOrChild
                    el._lastChildEl = attrsOrChild
                else:
                    el.appendChild(attrsOrChild, *children, allowEmpty=True)
                return el
            assert isinstance(attrsOrChild, t.Mapping)
            el = Element(name, attrsOrChild)
            if children:
                _attachFreshChildren(el, children)
            return el

        setattr(self, attrName, _creater)
        return _creater


E = _ElementCreationHelper()
