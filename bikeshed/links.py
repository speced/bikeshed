from __future__ import annotations

import re
from collections import defaultdict
from urllib import parse

from . import algorithms, biblio, config, dfnpanels, h, t
from . import messages as m
from .translate import _t
from .unset import UNSET

if t.TYPE_CHECKING:
    from . import refs


class _PendingRefId(t.NamedTuple):
    el: t.ElementT
    baseId: str


def _assignPendingRefForIds(doc: t.SpecT, pendingRefForIds: list[_PendingRefId]) -> None:
    """
    Assign deduplicated `ref-for-*` IDs in a single pass after `processAutolinks`.

    Invariants (enforced by caller when opting into batching):
    - `doc.document.index` is live and `doc.md.translateIDs` has no `ref-for-*` overrides.
    - Elements with `bs-alternate-id` were excluded (set directly so `dedupIDs` handles them).
    - `pendingRefForIds` is in document order, so repeated `baseId`s get sequential circled
      digits `①, ②, ...` matching `h.dedupIDs()`, skipping any candidate colliding with an
      existing ID in `byId` or any other pending `baseId` in `allPendingBaseIds`.
    - If a `baseId` already exists in `byId` on its first pending occurrence, it is assigned
      the raw `baseId` so the trailing `h.dedupIDs(doc)` resolves the collision uniformly.
    """
    idx = doc.document.index
    assert idx is not None
    byId = idx.byId
    allPendingBaseIds = {item.baseId for item in pendingRefForIds}
    refForCounts: dict[str, int] = {}
    for el, baseId in pendingRefForIds:
        if baseId in refForCounts:
            n = refForCounts[baseId]
            cand = f"{baseId}{h.circledDigits(n)}"
            while cand in byId or cand in allPendingBaseIds:
                n += 1
                cand = f"{baseId}{h.circledDigits(n)}"
            refForCounts[baseId] = n + 1
            el.set("id", cand)
        elif baseId not in byId:
            refForCounts[baseId] = 1
            el.set("id", baseId)
        else:
            el.set("id", baseId)


_HTML_INT_RE = re.compile(r"^[ \t\n\f\r]*([+-]?[0-9]+)")


def _isTableFigure(el: t.ElementT) -> bool:
    return el.tag == "figure" and el.hasClass("table")


def _isIssuesIndexContainer(el: t.ElementT) -> bool:
    return el.get("bs-issues-index") is not None


class _DocCounters:
    """Lazily computed document counters matching `stylescript/counters.css` and `default/stylesheet.include`."""

    def __init__(self, doc: t.SpecT) -> None:
        self.doc = doc
        self.issueClass = doc.md.issueClass
        self._examples: dict[t.ElementT, int] | None = None
        self._issues: dict[t.ElementT, int] | None = None
        self._figures: dict[t.ElementT, int] | None = None
        self._tables: dict[t.ElementT, int] | None = None

    def exampleNumber(self, el: t.ElementT) -> int:
        if self._examples is None:
            # Include `.no-marker` and `bs-ignore` elements so numbering matches CSS `counter(example)`.
            self._examples = {ex: i for i, ex in enumerate(h.findByClass(self.doc, "example"), start=1)}
        return self._examples[el]

    def issueNumber(self, el: t.ElementT) -> int:
        if self._issues is None:
            # Skip cloned issues inside the Issues Index, which establishes its own `counter-reset: issue`.
            issues = (
                iss for iss in h.findByClass(self.doc, self.issueClass) if not iss.hasAncestor(_isIssuesIndexContainer)
            )
            self._issues = {iss: i for i, iss in enumerate(issues, start=1)}
        return self._issues[el]

    def captionNumber(self, cap: t.ElementT) -> tuple[bool, int]:
        """Return `(isTable, number)` for a `<figcaption>` element."""
        if self._figures is None or self._tables is None:
            figures: dict[t.ElementT, int] = {}
            tables: dict[t.ElementT, int] = {}
            figNum = 0
            tableNum = 0
            # Include legacy `.caption` because `default/stylesheet.include` increments `figure` on it too.
            for node in h.findUnion(self.doc, tags=("figcaption",), classes=("caption",)):
                if node.tag == "figcaption" and node.hasAncestor(_isTableFigure):
                    tableNum += 1
                    tables[node] = tableNum
                else:
                    figNum += 1
                    if node.tag == "figcaption":
                        figures[node] = figNum
            self._figures = figures
            self._tables = tables
        if cap in self._tables:
            return True, self._tables[cap]
        return False, self._figures[cap]


def _parseHtmlInt(raw: str | None) -> int | None:
    if raw is None:
        return None
    match = _HTML_INT_RE.match(raw)
    return int(match.group(1)) if match is not None else None


def _liOrdinal(li: t.ElementT, ol: t.ElementT) -> int:
    """Compute `li`'s ordinal value in `ol`, respecting `start`, `reversed`, and `li[value]`."""
    lis = [child for child in ol.elementChildren() if child.tag == "li"]
    isReversed = ol.hasAttr("reversed")
    step = -1 if isReversed else 1
    start = _parseHtmlInt(ol.get("start"))
    ordinal = start if start is not None else (len(lis) if isReversed else 1)
    for child in lis:
        val = _parseHtmlInt(child.get("value"))
        if val is not None:
            ordinal = val
        if child is li:
            return ordinal
        ordinal += step
    return ordinal


def _orderedListNumber(target: t.ElementT) -> str | None:
    """Return the dotted decimal ordinal (e.g. `'7'` or `'6.3'`) for an `<ol> > <li>`, or `None`."""
    if target.tag != "li" or target.parent is None or target.parent.tag != "ol":
        return None
    parts: list[str] = []
    cur: t.ElementT | None = target
    while cur is not None:
        if cur is not target and cur.attrs is not None and "data-algorithm" in cur.attrs:
            break
        if cur.tag == "li" and cur.parent is not None and cur.parent.tag == "ol":
            parts.append(str(_liOrdinal(cur, cur.parent)))
        cur = cur.parent
    parts.reverse()
    return ".".join(parts)


def _directFigcaption(fig: t.ElementT) -> t.ElementT | None:
    return next((child for child in fig.elementChildren() if child.tag == "figcaption"), None)


def _firstContentElement(el: t.ElementT) -> t.ElementT | None:
    """Return `el`'s first child element if no non-whitespace text precedes it, skipping injected anchors."""
    for child in el.children:
        if isinstance(child, str):
            if child.strip():
                return None
            continue
        if child.hasClass("self-link") or child.hasClass("bs-old-id"):
            continue
        return child
    return None


def _listItemTitle(li: t.ElementT) -> str | None:
    """Return the title text of an `<li>` whose content starts with `<b>` or `<strong>` (optionally in a `<p>`)."""
    first = _firstContentElement(li)
    if first is not None and first.tag == "p":
        first = _firstContentElement(first)
    if first is None or first.tag not in ("b", "strong"):
        return None
    title = h.foldWhitespace(first.textContent()).strip()
    if title.endswith(":") or (title.endswith(".") and not title.endswith("..")):
        title = title[:-1].rstrip()
    return title or None


def _enclosingTableFigure(el: t.ElementT) -> t.ElementT | None:
    cur = el.parent
    while cur is not None:
        if cur.tag == "figure":
            return cur if cur.hasClass("table") else None
        cur = cur.parent
    return None


def _isLocalSectionTarget(target: t.ElementT, issueClass: str) -> bool:
    """Return whether a non-heading element is a valid target for a local `[[#id]]` / `<a section>` link."""
    if h.isIgnored(target):
        return False
    tag = target.tag
    if tag in ("li", "figure", "figcaption"):
        return True
    if tag == "table" and _enclosingTableFigure(target) is not None:
        return True
    return target.hasClass("example") or target.hasClass(issueClass)


def _generateCaptionLinkText(
    el: t.ElementT,
    cap: t.ElementT,
    targetID: str,
    *,
    display: str | None,
    counters: _DocCounters,
) -> str | None:
    if display == "title":
        title = h.foldWhitespace(cap.textContent()).strip()
        if not title:
            m.die(f"Section link to #{targetID} used the 'title' modifier, but its <figcaption> is empty.", el=el)
            return None
        return title
    if cap.hasClass("no-marker"):
        m.die(
            f"Tried to generate text for a link to #{targetID}, but its <figcaption> has 'no-marker'"
            + " and doesn't display a number. Give the link explicit text instead.",
            el=el,
        )
        return None
    isTable, num = counters.captionNumber(cap)
    return _t("Table {num}").format(num=num) if isTable else _t("Figure {num}").format(num=num)


def _generateLocalLinkText(
    el: t.ElementT,
    target: t.ElementT,
    targetID: str,
    *,
    isHeading: bool,
    counters: _DocCounters,
) -> str | None:
    """Generate link text for an empty local `<a href="#...">`, or emit a fatal error and return `None`."""
    display = el.get("bs-section-display")
    if isHeading:
        # TODO Allow this to respect "safe" markup (<sup>, etc) in the title
        content = h.findFirstByClass(target, "content")
        if content is None:
            m.die("Tried to generate text for a section link, but the target isn't a heading.", el=el)
            return None
        text = content.textContent().strip()
        if display != "title" and target.get("data-level") is not None:
            text = f"§\u202f{target.get('data-level')} {text}"
        return text

    tag = target.tag
    if tag == "li":
        if display == "title":
            title = _listItemTitle(target)
            if title is None:
                m.die(
                    f"Section link to #{targetID} used the 'title' modifier,"
                    + " but the <li> doesn't start with a non-empty <b> or <strong>.",
                    el=el,
                )
                return None
            return title
        num = _orderedListNumber(target)
        if num is None:
            m.die(
                f"Tried to generate text for a link to #{targetID}, but the <li> isn't in an <ol>"
                + " (so it isn't numbered). Give the link explicit text instead.",
                el=el,
            )
            return None
        if algorithms.nearestAlgo(target) is not None:
            return _t("step {num}").format(num=num)
        return _t("item {num}").format(num=num)

    if tag == "figcaption":
        return _generateCaptionLinkText(el, target, targetID, display=display, counters=counters)
    if tag == "figure":
        cap = _directFigcaption(target)
        if cap is not None:
            return _generateCaptionLinkText(el, cap, targetID, display=display, counters=counters)
        if not (target.hasClass("example") or target.hasClass(counters.issueClass)):
            m.die(
                f"Tried to generate text for a link to #{targetID}, but the <figure> has no <figcaption>"
                + " (so it isn't numbered). Give the link explicit text instead.",
                el=el,
            )
            return None
    elif tag == "table" and (tableFig := _enclosingTableFigure(target)) is not None:
        cap = _directFigcaption(tableFig)
        if cap is not None:
            return _generateCaptionLinkText(el, cap, targetID, display=display, counters=counters)
        m.die(
            f"Tried to generate text for a link to #{targetID}, but its enclosing <figure class=table>"
            + " has no <figcaption> (so it isn't numbered). Give the link explicit text instead.",
            el=el,
        )
        return None

    isExample = target.hasClass("example")
    if isExample or target.hasClass(counters.issueClass):
        if display == "title":
            kind = "examples" if isExample else "issues"
            m.die(f"Section link to #{targetID} used the 'title' modifier, but {kind} don't have a title.", el=el)
            return None
        if target.hasClass("no-marker"):
            m.die(
                f"Tried to generate text for a link to #{targetID}, but it has 'no-marker'"
                + " and doesn't display a number. Give the link explicit text instead.",
                el=el,
            )
            return None
        if isExample:
            return _t("Example {num}").format(num=counters.exampleNumber(target))
        return _t("Issue {num}").format(num=counters.issueNumber(target))

    m.die(
        "Tried to generate text for a section link, but the target isn't a heading,"
        + " ordered list item, example, issue, figure, or table.",
        el=el,
    )
    return None


def fixIntraDocumentReferences(doc: t.SpecT) -> None:
    ids = h.idMap(doc)
    headingIDs = {
        el.attrs["id"]
        for el in h.findByClass(doc, "heading", ordered=False)
        if el.attrs is not None and "id" in el.attrs and not h.isIgnoredHeading(el)
    }
    matches: list[t.ElementT] = []
    for el in h.findByTag(doc, "a", ordered=False):
        attrs = el.attrs
        if attrs is None:
            continue
        href = attrs.get("href")
        if (
            href is None
            or not href.startswith("#")
            or href == "#"
            or "data-link-type" in attrs
            or (el.classes is not None and "self-link" in el.classes)
        ):
            continue
        matches.append(el)
    counters = _DocCounters(doc)
    for el in h.sortInDocumentOrder(matches):
        assert el.attrs is not None
        href = el.attrs["href"]
        targetID = parse.unquote(href[1:])
        target = ids.get(targetID)
        isSectionLink = el.get("bs-section") is not None
        if target is None:
            if isSectionLink:
                m.die(f"Couldn't find target document section {targetID}.", el=el)
            else:
                m.die(f"Couldn't find target anchor {targetID}.", el=el)
            continue
        isHeading = targetID in headingIDs
        if isSectionLink and not isHeading and not _isLocalSectionTarget(target, doc.md.issueClass):
            m.die(f"Couldn't find target document section {targetID}.", el=el)
            continue
        if el.isEmpty():
            text = _generateLocalLinkText(el, target, targetID, isHeading=isHeading, counters=counters)
            if text is not None:
                el.appendChild(text)


def fixInterDocumentReferences(doc: t.SpecT) -> None:
    for el in h.findByBs(doc, "bs-spec-section"):
        section = el.get("bs-spec-section")
        # Remove up front so the second fixInterDocumentReferences() pass doesn't reprocess this link, even on error.
        el.removeAttr("bs-spec-section")
        if el.get("bs-link-spec") is None:
            m.die(
                "Spec-section autolink doesn't have a 'spec' attribute.",
                el=el,
            )
            continue
        spec = el.get("bs-link-spec", "").lower()
        if section is None:
            m.die(
                "Spec-section autolink doesn't have a 'spec-section' attribute.",
                el=el,
            )
            continue
        if spec in doc.refs.specs:
            # Bikeshed recognizes the spec
            fillInterDocumentReferenceFromWebRef(doc, el, spec, section)
            continue
        if not re.search(r"\d$", spec):
            # Unnumbered, check if there's a numbered variant in WebRef
            vNames = doc.refs.vNamesFromSpecNames(spec)
            if len(vNames) > 0:
                fillInterDocumentReferenceFromWebRef(doc, el, vNames[0], section)
                if len(vNames) > 1:
                    m.die(
                        f"Section autolink attempts to link to unversioned spec name '{spec}', "
                        + "but that spec is versioned as {}. ".format(config.englishFromList(f"'{x}'" for x in vNames))
                        + "Please choose a versioned spec name.",
                        el=el,
                    )
                continue
        if (bib := doc.refs.getBiblioRef(spec, status=doc.md.defaultRefStatus, el=el)) is not None:
            # If this biblio key is an alias/obsoletion for a spec Bikeshed knows about
            # (e.g. SELECTORS4 -> selectors-4, WEBXR-1 -> webxr), use WebRef headings so we
            # validate the anchor, fill in the section title/number, and fall back to ED when
            # the anchor is missing from TR.
            canonicalSpec = (bib.originalLinkText or bib.linkText).lower()
            if canonicalSpec in doc.refs.specs:
                fillInterDocumentReferenceFromWebRef(doc, el, canonicalSpec, section, biblioRef=bib)
                continue
            if not re.search(r"\d$", canonicalSpec):
                vNames = doc.refs.vNamesFromSpecNames(canonicalSpec)
                if len(vNames) > 0:
                    fillInterDocumentReferenceFromWebRef(doc, el, vNames[0], section, biblioRef=bib)
                    if len(vNames) > 1:
                        m.die(
                            f"Section autolink attempts to link to unversioned spec name '{spec}', "
                            + "but that spec is versioned as {}. ".format(
                                config.englishFromList(f"'{x}'" for x in vNames),
                            )
                            + "Please choose a versioned spec name.",
                            el=el,
                        )
                    continue
            # Bikeshed doesn't know the spec, but it's in biblio
            fillInterDocumentReferenceFromSpecref(doc, el, spec, section, biblioRef=bib)
            continue
        # Unknown spec
        m.die(
            f"Spec-section autolink tried to link to non-existent '{spec}' spec.",
            el=el,
        )


def fillInterDocumentReferenceFromWebRef(
    doc: t.SpecT,
    el: t.ElementT,
    specName: str,
    section: str,
    *,
    biblioRef: biblio.BiblioEntry | None = None,
) -> None:
    heading = doc.refs.fetchHeading(specName, section, el=el)
    if heading is None:
        # Error message already handled in fetchHeading
        return
    el.tag = "a"
    el.set("href", heading["url"])
    if el.isEmpty():
        sectionDisplay = el.get("bs-section-display")
        if sectionDisplay == "title":
            el.appendChild(heading["text"])
        elif sectionDisplay == "section":
            if heading["number"]:
                el.appendChild("§\u202f{number} {text}".format(**heading))
            else:
                el.appendChild("§\u202f{text}".format(**heading))
        else:
            el.appendChild(h.E.cite("{spec}".format(**heading)))
            el.appendChild(" §\u202f{number} {text}".format(**heading))
    # Mark this as a used biblio ref
    if biblioRef is None:
        biblioRef = doc.refs.getBiblioRef(
            specName,
            status=doc.md.defaultRefStatus,
            generateFakeRef=True,
            quiet=False,
        )
    if biblioRef:
        biblio.registerBiblioUsage(doc, biblioRef, el=el)


def fillInterDocumentReferenceFromSpecref(
    doc: t.SpecT,
    el: t.ElementT,
    spec: str,
    section: str,
    *,
    biblioRef: biblio.BiblioEntry | None = None,
) -> None:
    if biblioRef is None:
        biblioRef = doc.refs.getBiblioRef(spec, status=doc.md.defaultRefStatus, el=el)
    if biblioRef is None:
        m.die(f"Can't find spec '{spec}' when filling in cross-spec section refs.", el=el)
        return
    if not biblioRef.url:
        m.die(f"Can't generate a cross-spec section ref for '{spec}', because the biblio entry has no url.", el=el)
        return
    if biblioRef.title is None:
        m.die(
            f"Can't generate a cross-spec section ref for '{spec}', because the biblio entry has no spec title.",
            el=el,
        )
        return
    el.tag = "a"
    el.set("href", biblioRef.url + section)
    if el.isEmpty():
        el.clearContents()
        if el.get("bs-section-display") in ("section", "title"):
            el.appendText("§\u202f" + section[1:])
        else:
            el.appendText(biblioRef.title + " §\u202f" + section[1:])
    # Mark this as a used biblio ref
    biblio.registerBiblioUsage(doc, biblioRef, el=el)


class _LinkAttrTupleT(t.NamedTuple):
    type: str | None = None
    status: str | None = None
    for_: str | None = None
    spec: str | None = None
    forHint: str | None = None


_EMPTY_LINK_ATTRS = _LinkAttrTupleT()


def _getInheritedLinkAttrs(
    el: t.ElementT | None,
    cache: dict[t.ElementT, _LinkAttrTupleT],
) -> _LinkAttrTupleT:
    if el is None:
        return _EMPTY_LINK_ATTRS
    if (res := cache.get(el)) is not None:
        return res
    parentRes = _getInheritedLinkAttrs(el.parent, cache)
    rareBs = el.rareBs
    attrs = el.attrs
    bsLinkFor = el.bsLinkFor
    if rareBs is None and attrs is None and bsLinkFor is None:
        cache[el] = parentRes
        return parentRes
    pType, pStatus, pFor, pSpec, pForHint = parentRes
    lType = (
        rareBs["bs-link-type"]
        if rareBs is not None and "bs-link-type" in rareBs
        else (attrs["data-link-type"] if attrs is not None and "data-link-type" in attrs else pType)
    )
    lFor = bsLinkFor if bsLinkFor is not None else pFor
    if rareBs is None:
        res = parentRes if lType == pType and lFor == pFor else _LinkAttrTupleT(lType, pStatus, lFor, pSpec, pForHint)
    else:
        res = _LinkAttrTupleT(
            lType,
            rareBs.get("bs-link-status", pStatus),
            lFor,
            rareBs.get("bs-link-spec", pSpec),
            rareBs.get("bs-link-for-hint", pForHint),
        )
    cache[el] = res
    return res


def determineLinkType(
    el: t.ElementT,
    *,
    typeFromParent: str | t.UnsetT | None = UNSET,
    contents: str | None = None,
) -> str:
    """
    Determines the linkType for the element and returns it.
    The inherited type and text content can be passed if you already have them, otherwise it'll compute them fresh.
    """
    # 1. Look at data-link-type (on <a>) or bs-link-type (inherited from ancestors)
    linkType = el.get("data-link-type", typeFromParent)
    if linkType is UNSET:
        _, linkType = el.closestAttr("bs-link-type", "data-link-type")
    if linkType:
        if linkType in config.linkTypes:
            return linkType
        m.die(f"Unknown link type '{linkType}'.", el=el)
        return "unknown-type"
    # 2. Introspect on the text
    if contents is None:
        contents = el.textContent()
    if config.typeRe["at-rule"].match(contents):
        return "at-rule"
    if config.typeRe["type"].match(contents):
        return "type"
    if config.typeRe["selector"].match(contents):
        return "selector"
    if config.typeRe["function"].match(contents):
        return "functionish"
    return "dfn"


_FUNC_AUTOLINK_RE = re.compile(r"^([\w-]+)\(.*\)$")


def determineLinkText(el: t.ElementT, *, linkType: str | None = None, contents: str | None = None) -> str:
    """
    Determines the linking text for the element and returns it.
    linkType and text content can be passed if you already have them, otherwise it'll compute them fresh.
    """
    rawLt = el.bsLt
    if rawLt:
        linkText = rawLt
    else:
        if contents is None:
            contents = el.textContent()
        if linkType is None:
            linkType = determineLinkType(el, contents=contents)
        if config.linkTypeIn(linkType, "function") and (match := _FUNC_AUTOLINK_RE.match(contents)):
            # Remove arguments from CSS function autolinks,
            # as they should always be defined argument-less
            # (and this allows filled-in examples to still autolink).
            linkText = match.group(1) + "()"
        else:
            linkText = contents
    linkText = h.foldWhitespace(linkText)
    if not linkText:
        m.die("Autolink has no linktext.", el=el)
    return linkText


def classifyLink(
    el: t.ElementT,
    attrCache: dict[t.ElementT, _LinkAttrTupleT] | None = None,
) -> tuple[str, str]:
    """
    Determine and return a link's type and linking text.
    Additionally, find its status, for, spec, and for-hint, which might be on an ancestor,
    and save them directly on the element.
    (type might also be on an ancestor)
    If this is being called more than once, you should pass and reuse an attrCache empty dict
    so it can skip a lot of tree-crawling on subsequent calls.
    """
    if attrCache is None:
        attrCache = {}
    parent = el.parent
    parentAttrs = _EMPTY_LINK_ATTRS if parent is None else attrCache.get(parent)
    if parentAttrs is None:
        parentAttrs = _getInheritedLinkAttrs(parent, attrCache)
    pType, pStatus, pFor, pSpec, pForHint = parentAttrs
    rareBs = el.rareBs
    if pStatus is not None and (rareBs is None or "bs-link-status" not in rareBs):
        el.set("bs-link-status", pStatus)
        rareBs = el.rareBs
    if pFor is not None and el.bsLinkFor is None:
        el.bsLinkFor = pFor
    if pSpec is not None and (rareBs is None or "bs-link-spec" not in rareBs):
        el.set("bs-link-spec", pSpec)
        rareBs = el.rareBs
    if pForHint is not None and (rareBs is None or "bs-link-for-hint" not in rareBs):
        el.set("bs-link-for-hint", pForHint)

    existingType = el.attrs.get("data-link-type") if el.attrs is not None else None
    if existingType and existingType in config.linkTypes:
        linkType = existingType
        contents = None
    else:
        hasType = bool(existingType or pType)
        hasLt = bool(el.bsLt)
        contents = el.textContent() if (not hasType and not hasLt) else None
        linkType = determineLinkType(el, typeFromParent=pType, contents=contents)
        if existingType != linkType:
            el.set("data-link-type", linkType)

    linkText = determineLinkText(el, linkType=linkType, contents=contents)
    el.bsLt = linkText

    return linkType, linkText


_INVALID_LINK_STATUS = object()


def _normalizeLinkStatus(status: str, el: t.ElementT) -> str | object:
    if status == "ED":
        return "current"
    if status == "TR":
        return "snapshot"
    if status in config.linkStatuses:
        return status
    m.die(f"Unknown link status '{status}'.", el=el)
    return _INVALID_LINK_STATUS


def _markLinkError(el: t.ElementT, errorMsg: str) -> None:
    el.tag = "u"
    el.removeAttr("data-link-type")
    el.addClass("link-error")
    el.set("title", f"LINK ERROR: {errorMsg}")


def _handleFailedAutolink(el: t.ElementT, linkType: str, rareBs: dict[str, str] | None) -> None:
    if linkType == "maybe":
        el.tag = "css"
        if el.attrs is not None and el.attrs.get("data-link-type"):
            el.removeAttr("data-link-type")
    elif rareBs is not None and "bs-unwrap-on-link-fail" in rareBs:
        # Optional link that found nothing: leave the text as if it had never been a link.
        el.replaceWithContents()


def _registerCollidingRefHint(refsJSON: dict[str, refs.Ref], ref: refs.Ref, el: t.ElementT) -> None:
    subKey = ref.refKey() + "_" + ref.url
    if subKey not in refsJSON:
        refsJSON[subKey] = ref
    el.set("data-refhint-key", ref.refKey())


def processAutolinks(doc: t.SpecT) -> None:
    refsJSON = doc.extraJC.addRefHints()

    # An <a> without an href is an autolink.
    # <i> is a legacy syntax for term autolinks. If it links up, we change it into an <a>.
    # We exclude bibliographical links, as those are processed in `processBiblioLinks`.
    autolinks = h.collectAutolinks(doc.body)
    linkAttrCache: dict[t.ElementT, _LinkAttrTupleT] = {}
    biblioCache: dict[tuple[str, bool], biblio.BiblioEntry | None] = {}
    pendingRefForIds: list[_PendingRefId] | None = (
        []
        if (doc.document.index is not None and not any(k.startswith("ref-for-") for k in doc.md.translateIDs))
        else None
    )
    ignoredTerms = doc.md.ignoredTerms
    assumeExplicitFor = doc.md.assumeExplicitFor
    defaultRefStatus = doc.md.defaultRefStatus
    # Populated by `idl.processIDL()` for WebIDL built-in types and matched local manual `<dfn>`s
    # when no ancestor link-override attrs apply; bypasses `classifyLink()` and `doc.refs.getRef()`.
    preResolvedRefs = doc.idlCddl.preResolvedRefs
    for el in autolinks:
        if preResolvedRefs and (preRef := preResolvedRefs.pop(el, None)) is not None:
            linkType = el.attrs.get("data-link-type", "idl") if el.attrs is not None else "idl"
            linkText = el.bsLt if el.bsLt is not None else preRef.text
            rareBs = el.rareBs
            ref: refs.Ref | None = preRef
        else:
            if el.tag == "bs-link":
                el.tag = "a"
            # Explicitly empty linking text indicates this shouldn't be an autolink.
            if el.bsLt == "":
                continue

            linkType, linkText = classifyLink(el, linkAttrCache)

            # Properties and descriptors are often written like 'foo-*'. Just ignore these.
            if linkType in ("property", "descriptor", "propdesc") and "*" in linkText:
                continue

            # Links can have multiple for values in cases like IDL constructors,
            # where there are several valid ways to set up the dfn
            # and my autogenerated links want to make sure that they'll link successfully
            # to any variant that the spec author uses.
            linkFors = config.splitForValues(el.bsLinkFor)

            rareBs = el.rareBs
            rawStatus = rareBs.get("bs-link-status") if rareBs is not None else None
            if rawStatus is None:
                status: str | None = None
            else:
                normStatus = _normalizeLinkStatus(rawStatus, el)
                if normStatus is _INVALID_LINK_STATUS:
                    _markLinkError(el, f"Unknown link status '{rawStatus}'.")
                    continue
                status = t.cast(str, normStatus)

            # Some links are okay to fail, and so should do so silently.
            okayToFail = rareBs is not None and "bs-okay-to-fail" in rareBs
            ignorable = bool(ignoredTerms) and linkText.lower() in ignoredTerms

            rawRef = doc.refs.getRef(
                text=linkText,
                linkType=linkType,
                spec=rareBs.get("bs-link-spec") if rareBs is not None else None,
                status=status,
                linkFor=linkFors,
                linkForHint=rareBs.get("bs-link-for-hint") if rareBs is not None else None,
                explicitFor=assumeExplicitFor,
                el=el,
                error=not okayToFail and not ignorable,
            )

            if isinstance(rawRef, str):
                _markLinkError(el, rawRef)
                continue
            ref = rawRef

        # Capture the reference (and ensure we add a biblio entry) if it
        # points to an external specification.
        if ref and ref.status != "local":
            spec = ref.spec.upper()
            forVal = ref.for_[0] if ref.for_ else None

            # If the ref is from an anchor block, it knows what it's doing.
            # Don't follow obsoletion chains.
            allowObsolete = ref.status == "anchor-block"
            bibKey = (ref.spec, allowObsolete)
            if bibKey in biblioCache:
                biblioRef = biblioCache[bibKey]
            else:
                biblioRef = doc.refs.getBiblioRef(
                    ref.spec,
                    status=defaultRefStatus,
                    generateFakeRef=True,
                    quiet=False,
                    allowObsolete=allowObsolete,
                )
                biblioCache[bibKey] = biblioRef
            if biblioRef:
                spec = biblioRef.linkText.upper()
                biblio.registerBiblioUsage(doc, biblioRef, el=el)
            doc.externalRefsUsed.addRef(spec, ref, forVal)

        if ref:
            el.set("href", ref.url)
            el.tag = "a"
            replacementText = rareBs.get("bs-replace-text-on-link-success") if rareBs is not None else None
            if replacementText is not None:
                el.clearContents()
                el.appendText(replacementText)
            decorateAutolink(
                doc,
                el,
                linkType=linkType,
                linkText=linkText,
                ref=ref,
                pendingRefForIds=pendingRefForIds,
            )

            # Store the ref so ref-hint panels can get generated for it
            cachedRef = refsJSON.get(ref.url)
            if cachedRef is None:
                refsJSON[ref.url] = ref
            elif cachedRef is not ref and cachedRef != ref:
                _registerCollidingRefHint(refsJSON, ref, el)
        else:
            _handleFailedAutolink(el, linkType, rareBs)

    if pendingRefForIds:
        _assignPendingRefForIds(doc, pendingRefForIds)

    if preResolvedRefs:
        preResolvedRefs.clear()
    h.dedupIDs(doc)


def decorateAutolink(
    doc: t.SpecT,
    el: t.ElementT,
    linkType: str,
    linkText: str,
    ref: refs.Ref,
    *,
    pendingRefForIds: list[_PendingRefId] | None = None,
) -> None:
    # Add additional effects to autolinks.
    if doc.md.slimBuildArtifact:
        return

    # Put an ID on every reference, so I can link to references to a term.
    if el.attrs is None or "id" not in el.attrs:
        _, _, id = ref.url.partition("#")
        baseId = f"ref-for-{id}" if id else "ref-for-something"
        if pendingRefForIds is not None and (el.rareBs is None or "bs-alternate-id" not in el.rareBs):
            pendingRefForIds.append(_PendingRefId(el, baseId))
        else:
            el.set("id", baseId)
        el.bsSilentlyDedup = True

    # Get all the values that the type expands to, add it as a title.
    if linkType == "type":
        titleText = None
        if linkText in doc.typeExpansions:
            titleText = doc.typeExpansions[linkText]
        else:
            typeRefs = doc.refs.queryAllRefs(linkFor=linkText, ignoreObsoletes=True)
            if typeRefs:
                texts = sorted({ref.text for ref in typeRefs})
                titleText = _t("Expands to: ") + " | ".join(texts)
            doc.typeExpansions[linkText] = titleText
        if titleText:
            titleData = doc.extraJC.addLinkTitles()
            titleData[ref.url] = titleText


def _hasOpaqueAncestor(doc: t.SpecT, el: t.ElementT) -> bool:
    cur = el.parent
    while cur is not None:
        if doc.isOpaqueElement(cur):
            return True
        cur = cur.parent
    return False


def removeMultipleLinks(doc: t.SpecT) -> None:
    # If there are multiple autolinks to the same thing in a paragraph,
    # only keep the first.
    if not doc.md.removeMultipleLinks:
        return
    paras: defaultdict[tuple[t.ElementT, str], list[t.ElementT]]
    paras = defaultdict(list)
    for el in h.findByAttr(doc, "data-link-type", ordered=False):
        if el.tag != "a":
            continue
        if _hasOpaqueAncestor(doc, el):
            # Don't strip out repeated links from opaque elements
            continue
        attrs = el.attrs
        assert attrs is not None
        linkType = attrs.get("data-link-type")
        if linkType in ("biblio", "section"):
            # Leave biblio links alone.
            continue
        if (parent := el.parent) is not None:
            paras[parent, attrs.get("href", "")].append(el)
    for links in paras.values():
        if len(links) > 1:
            for el in h.sortInDocumentOrder(links)[1:]:
                el.tag = "span"
                el.removeAttr("href", "data-link-type")


def addSelfLinks(doc: t.SpecT) -> None:
    if doc.md.slimBuildArtifact:
        return

    def makeSelfLink(el: t.ElementT) -> t.ElementT:
        return h.E.a({"href": "#" + h.escapeUrlFrag(el.get("id", "")), "class": "self-link"})

    dfnElements = h.findDfns(doc)

    foundFirstNumberedSection = False
    for el in h.findHeadings(doc):
        foundFirstNumberedSection = foundFirstNumberedSection or (el.get("data-level") is not None)
        if foundFirstNumberedSection:
            el.appendChild(makeSelfLink(el))

    selfLinkCandidates = [
        el
        for el in h.findUnion(
            doc,
            classes=(doc.md.issueClass, "example", doc.md.noteClass),
            tags=("li", "dt"),
            ordered=False,
        )
        if el.attrs is not None and "id" in el.attrs
    ]
    for el in h.sortInDocumentOrder(selfLinkCandidates):
        if el.hasAncestorTag("figure"):
            # Skipping - element is inside a figure and is part of an example.
            continue
        if el.get("bs-no-self-link") is not None:
            continue
        if el.tag == "details":
            summary = h.findFirstByTag(el, "summary")
            if summary is not None:
                summary.insertAfter(makeSelfLink(el))
                continue
        el.prependChild(makeSelfLink(el))
    if doc.md.useDfnPanels:
        dfnpanels.addDfnPanels(doc, dfnElements)
    else:
        for el in dfnElements:
            if el.hasAncestorTag("a"):
                m.warn(
                    "Found <a> ancestor, skipping self-link. Swap <dfn>/<a> order?",
                    el=el,
                )
                continue
            el.appendChild(makeSelfLink(el))
