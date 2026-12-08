from __future__ import annotations

from .. import config, h, t
from .. import messages as m
from . import ast
from .builders import DebugIDLBuilder, IDLBuilder, IDLTreeBuilder, NewIdlDfn
from .builtins import (
    canPreResolveLinks,
    findLocalManualDfn,
    mergeManualDfnLinkingTexts,
    normalizeIdlWhitespace,
    parseForcedInterfaces,
)
from .queries import IDLParser
from .validation import IDLUI, IDLSilent, validateIDLConstructs

if t.TYPE_CHECKING:
    from ..refs.ref import Ref


class PendingIdlBlock(t.NamedTuple):
    """Merged IDL block whose `<idl>` placeholder elements still need `markupIDLBlock()`."""

    pre: t.ElementT
    idlEls: list[t.ElementT]


class PendingParsedIdlBlock(t.NamedTuple):
    """Plain-text IDL block parsed in `markupIDL()` and deferred to `processIDL()` direct emission."""

    pre: t.ElementT
    ui: IDLUI
    constructs: list[ast.Construct]


class _ParsedBlock(t.NamedTuple):
    el: t.ElementT
    ui: IDLUI
    extraneousXmp: t.ElementT | None
    constructs: list[ast.Construct]


def markupIDL(doc: t.SpecT) -> None:
    doc.pendingIdlBlocks.clear()
    doc.pendingParsedIdlBlocks.clear()
    doc.normativeIdlBlocks.clear()
    doc.preResolvedRefs.clear()
    idlEls: list[t.ElementT] = []
    for el in h.findByTag(doc, "pre", "xmp", "script"):
        if el.tag == "script":
            if el.get("type") == "idl":
                # To help with syntax-highlighting, <script type=idl> is also allowed here.
                idlEls.append(el)
                el.tag = "pre"
                el.removeAttr("type")
                el.addClass("idl")
        elif el.get("bs-no-idl") is None and el.hasClass("idl"):
            idlEls.append(el)
    if not idlEls:
        return

    assert isinstance(doc.widl, IDLParser)
    # Single parse pass into doc.widl; semantic validation runs after every block's symbols
    # are registered in doc.widl.symbolTable.
    parsedBlocks: list[_ParsedBlock] = []
    for el in idlEls:
        if h.isNormative(doc, el):
            doc.normativeIdlBlocks.append(el)
            extraneousXmp = checkForExtraneousXmp(el)
            text = el.textContent()
            ui = IDLUI.fromEl(el, buffered=True)
            blockConstructs = doc.widl.parse(text, ui=ui)
            parsedBlocks.append(_ParsedBlock(el, ui, extraneousXmp, blockConstructs))
        el.addClass("highlight")
    doc.extraJC.addIDLHighlighting()

    symbolTable = doc.widl.symbolTable
    for el, ui, extraneousXmp, blockConstructs in parsedBlocks:
        if extraneousXmp is not None:
            m.warn("Instead of nesting an <xmp> inside of <pre>, just use an <xmp> directly.", el=extraneousXmp)
        ui.flush()
        if doc.debug:
            builder: IDLTreeBuilder = DebugIDLBuilder()
            if not el.hasChildElements():
                builder.buildIntoConstructs(el, blockConstructs, symbolTable=symbolTable, ui=ui)
            elif blockConstructs:
                from .merge import mergeMarkup  # noqa: PLC0415

                parsed = builder.buildNodesFromConstructs(blockConstructs, symbolTable=symbolTable, ui=ui)
                merged = mergeMarkup(el, parsed)
                el.replaceContents(merged)
            continue

        if not el.hasChildElements():
            # Plain-text block (the 99% case): validate semantics now (in document order before
            # processDfns), and defer DOM emission to processIDL so final <dfn>/<a> nodes can be
            # emitted directly without <idl> placeholders or DocumentIndex tag/attr churn.
            validateIDLConstructs(blockConstructs, symbolTable=symbolTable, ui=ui)
            doc.pendingParsedIdlBlocks.append(PendingParsedIdlBlock(el, ui, blockConstructs))
        elif blockConstructs:
            # Block with manual author markup inside <pre class=idl>: merge eagerly before
            # processDfns so manual <dfn>s inherit bs-idl-type / bs-idl-for.
            from .merge import mergeMarkup  # noqa: PLC0415

            idlBuilder = IDLBuilder()
            parsed = idlBuilder.buildNodesFromConstructs(blockConstructs, symbolTable=symbolTable, ui=ui)
            if idlBuilder.errors:
                for err in idlBuilder.errors:
                    if err.lineNum is not None:
                        m.die(err.message, lineNum=err.lineNum)
                    else:
                        m.die(err.message, el=el)
            merged = mergeMarkup(el, parsed)
            el.replaceContents(merged)
            idlChildren = list(el.iterElements("idl"))
            if idlChildren:
                doc.pendingIdlBlocks.append(PendingIdlBlock(el, idlChildren))


def checkForExtraneousXmp(el: t.ElementT) -> t.ElementT | None:
    # Some specs do <pre class=idl><xmp>...</xmp></pre>,
    # which makes the markup-merger complain.
    # Strip the xmp out; it performed its duties of safely parsing.
    # Return the stripped element so the caller can warn in document order.
    onlyChild = el.hasOnlyChild()
    if onlyChild is None:
        return None
    if onlyChild.hasAttr("bs-was-xmp"):
        onlyChild.transferAttributes(el, mergeClass=True)
        onlyChild.replaceWithContents()
        return onlyChild
    return None


def markupIDLBlock(
    pre: t.ElementT,
    doc: t.SpecT,
    idlEls: t.Iterable[t.ElementT] | None = None,
    updatedLocalDfns: dict[t.ElementT, list[str]] | None = None,
) -> tuple[list[t.ElementT], set[t.ElementT]]:
    newDfns: list[t.ElementT] = []
    localDfns: set[t.ElementT] = set()
    forcedInterfaces = parseForcedInterfaces(pre)
    canPreResolve = canPreResolveLinks(pre)
    elements = idlEls if idlEls is not None else pre.iterElements("idl")
    for el in elements:
        idlType = el.get("bs-idl-type")
        if idlType is None:
            m.die(
                "PROGRAMMING ERROR: An <idl> element (auto-generated by Bikeshed) ended up without a bs-idl-type attribute. Please report this!",
                el=el,
            )
            continue
        rawLt = el.get("bs-lt") or ""
        linkingTexts = rawLt.split("|")
        forceDfn = bool(
            forcedInterfaces and idlType == "interface" and any(lt in forcedInterfaces for lt in linkingTexts),
        )
        rawFor = el.get("bs-idl-for")
        linkFors: list[str] = config.splitForValues(rawFor) if rawFor else []
        ref: Ref | str | None = None
        idlText = ""
        if not forceDfn:
            ref, idlText = findLocalManualDfn(doc, idlType, linkingTexts, linkFors, el=el)
        if ref is None or isinstance(ref, str) or forceDfn:
            el.tag = "dfn"
            el.set("data-dfn-type", idlType)
            if (idlLt := el.get("bs-lt")) is not None:
                el.set("data-lt", idlLt)
                el.removeAttr("bs-lt")
            if idlFor := el.get("bs-idl-for"):
                el.set("data-dfn-for", idlFor)
            newDfns.append(el)
        else:
            # Copy over the auto-generated linking text to the manual dfn.
            dfn = ref.el
            assert dfn is not None
            if updatedLocalDfns is not None:
                mergeManualDfnLinkingTexts(dfn, linkingTexts, updatedLocalDfns)
            else:
                lts = _combineIdlLinkingTexts(el.get("bs-lt"), dfn.get("data-lt"))
                dfn.set("data-lt", lts)
            localDfns.add(dfn)

            # Reset the <idl> element to be a link to the manual dfn.
            el.tag = "a"
            el.set("data-link-type", idlType)
            el.set("bs-lt", idlText)
            if idlFor := el.get("bs-idl-for"):
                el.set("bs-link-for", idlFor)
            if el.get("id"):
                # ID was preset on the <idl> placeholder (e.g., stringification behavior).
                el.removeAttr("id")
            if canPreResolve and ref.text == idlText:
                doc.preResolvedRefs[el] = ref
    return newDfns, localDfns


def _combineIdlLinkingTexts(t1: str | None, t2: str | None) -> str:
    t1s = [normalizeIdlWhitespace(x) for x in (t1 or "").split("|")]
    t2s = [normalizeIdlWhitespace(x) for x in (t2 or "").split("|")]
    for lt in t2s:
        if lt not in t1s:
            t1s.append(lt)
    return "|".join(t1s)


def getParser() -> IDLParser:
    return IDLParser(ui=IDLSilent())


def processIDL(doc: t.SpecT) -> None:
    if not doc.pendingIdlBlocks and not doc.pendingParsedIdlBlocks:
        return

    newIdlDfns: list[NewIdlDfn] = []
    updatedLocalDfns: dict[t.ElementT, list[str]] = {}
    builtinCache: dict[tuple[str, str], Ref | None] = {}

    if doc.pendingParsedIdlBlocks:
        builder = IDLBuilder()
        for pre, ui, blockConstructs in doc.pendingParsedIdlBlocks:
            builder.buildDirectInto(
                pre,
                blockConstructs,
                doc=doc,
                ui=ui,
                newIdlDfns=newIdlDfns,
                updatedLocalDfns=updatedLocalDfns,
                builtinCache=builtinCache,
            )
        doc.pendingParsedIdlBlocks.clear()

    mergedNewDfns: list[t.ElementT] = []
    if doc.pendingIdlBlocks:
        for pre, idlEls in doc.pendingIdlBlocks:
            blockNewDfns, _ = markupIDLBlock(pre, doc, idlEls, updatedLocalDfns=updatedLocalDfns)
            mergedNewDfns.extend(blockNewDfns)
        doc.pendingIdlBlocks.clear()

    if mergedNewDfns:
        from .. import dfns  # noqa: PLC0415  # pylint: disable=cyclic-import

        mergedNewDfns = sorted(mergedNewDfns, key=lambda x: (x.get("bs-line-number") or "", x.textContent()))
        dfns.classifyDfns(doc, mergedNewDfns)
        h.addOldIDs(mergedNewDfns)

    if newIdlDfns or mergedNewDfns:
        h.dedupIDs(doc)

    if newIdlDfns:
        doc.refs.addIdlLocalDfns(newIdlDfns)
    if mergedNewDfns:
        doc.refs.addLocalDfns(dfn for dfn in mergedNewDfns if dfn.get("id") is not None)
    if updatedLocalDfns:
        for dfn, extraLts in updatedLocalDfns.items():
            doc.refs.addLocalDfnTexts(dfn, extraLts)
