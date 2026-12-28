from __future__ import annotations

from .. import config, h, t
from .. import messages as m
from . import ast
from .builtins import (
    canPreResolveLinks,
    findLocalManualDfn,
    mergeManualDfnLinkingTexts,
    parseForcedInterfaces,
    resolveWebIDLBuiltin,
    staticIdlDfnIds,
)
from .tokenizer import NO_TOK, TokenStream

if t.TYPE_CHECKING:
    from ..refs.ref import Ref
    from .queries import IDLParser
    from .validation import IDLUI


class NewIdlDfn(t.NamedTuple):
    """Metadata for a freshly emitted IDL `<dfn>` awaiting `ReferenceManager` registration."""

    el: t.ElementT
    linkType: str
    linkingTexts: list[str]
    forList: list[str]


_BUILTIN_TYPES: dict[str, str] = {
    "any": "interface",
    "sequence": "dfn",
    "record": "dfn",
    "Promise": "interface",
    "FrozenArray": "interface",
    "ObservableArray": "interface",
    "iterable": "dfn",
    "maplike": "dfn",
    "setlike": "dfn",
}

_DFN_TYPE_TO_PREFIX: dict[str, str] = {v: k for k, v in config.dfnClassToType.items()}
_IDL_FUNCTIONISH_TYPES: frozenset[str] = config.functionishTypes & config.idlTypes
_IDL_TYPES_USING_FOR: frozenset[str] = config.idlTypes & config.typesUsingFor

# HTML's primary reflection extended attributes that define both getting and setting
# (excludes [ReflectSetter], which only defines setting, and augmenting [ReflectDefault]/[ReflectRange]).
_SELF_DEFINING_ATTR_EXT_ATTRS: frozenset[str] = frozenset(
    (
        "Reflect",
        "ReflectURL",
        "ReflectNonNegative",
        "ReflectPositive",
        "ReflectPositiveWithFallback",
    ),
)


def _needsManualDfn(idlType: str, construct: ast.Construct) -> bool:
    """Return True if an IDL method or attribute expects a manual `<dfn>` when not self-defining."""
    if idlType not in ("method", "attribute"):
        return False
    # Callback interface members are implemented by author code, not the UA.
    if isinstance(construct.parent, ast.Callback):
        return False
    extAttrs = construct.extendedAttributes
    if extAttrs is None:
        return True
    if idlType == "method":
        return not any(ea.name == "Default" for ea in extAttrs.attributes)
    return not any(ea.name in _SELF_DEFINING_ATTR_EXT_ATTRS for ea in extAttrs.attributes)


class IDLBuilder:
    """
    Walks parsed WebIDL AST constructs and populates a DOM container directly using
    char-offset slices from each construct's `TokenStream.raw` (zero intermediate
    markup tree allocations, guaranteed lossless text preservation).

    Supports two emission modes sharing a single set of WebIDL semantic rules:
    - Direct (`buildDirectInto`): emits final `<dfn>`/`<a>` nodes in one detached pass
      (plain-text `<pre class=idl>` blocks, resolving manual dfns and WebIDL built-ins).
    - Indirect (`buildInto` / `buildNodesFromConstructs`): emits `<idl>` placeholders and
      `<a>` links for `<pre class=idl>` blocks that contain author HTML to merge before `processDfns()`.
    """

    def __init__(self) -> None:
        self._fastChildren: list[t.NodeT] = []
        self._raw: str = ""
        self._starts: list[int] = []
        self._ends: list[int] = []
        self._texts: list[str] = []
        self._cursor: int = 0
        self._strippingLeading: bool = True
        self._lineBase: int | None = None
        self._parseContext: str | None = None
        self._curLine: int = 1
        self._curLineStr: str | None = None
        self._cachedMethod: ast.Operation | None = None
        self._cachedMethodTexts: list[str] = []
        self._cachedMethodFor: str | None = None
        self._cachedMethodForList: list[str] = []
        # Direct AST-driven emission state (active only during `buildDirectInto`).
        self._directDoc: t.SpecT | None = None
        self._forcedInterfaces: set[str] | None = None
        self._inheritedExportAttr: str | None = None
        self._inheritedDfnFor: str | None = None
        self._canPreResolve: bool = False
        self._preResolvedRefs: dict[t.ElementT, Ref] | None = None
        self._newIdlDfns: list[NewIdlDfn] | None = None
        self._updatedLocalDfns: dict[t.ElementT, list[str]] | None = None
        self._builtinCache: dict[tuple[str, str], Ref | None] | None = None

    def buildInto(self, container: t.ElementT, widl: IDLParser) -> None:
        self.buildIntoConstructs(container, widl.constructs)

    def buildIntoConstructs(
        self,
        container: t.ElementT,
        constructs: t.Sequence[ast.Construct],
        *,
        ui: IDLUI | None = None,
    ) -> None:
        self._runConstructs(container, constructs, ui=ui)

    def buildNodes(self, widl: IDLParser) -> list[t.NodeT]:
        return self.buildNodesFromConstructs(widl.constructs)

    def buildNodesFromConstructs(
        self,
        constructs: t.Sequence[ast.Construct],
        *,
        ui: IDLUI | None = None,
    ) -> list[t.NodeT]:
        container = h.Element.newEmpty("div")
        self._runConstructs(container, constructs, ui=ui)
        return container.clearChildren()

    def buildDirectInto(
        self,
        container: t.ElementT,
        constructs: t.Sequence[ast.Construct],
        *,
        doc: t.SpecT,
        ui: IDLUI | None,
        newIdlDfns: list[NewIdlDfn],
        updatedLocalDfns: dict[t.ElementT, list[str]],
        builtinCache: dict[tuple[str, str], Ref | None],
    ) -> None:
        """
        Walk parsed WebIDL AST constructs and emit final `<dfn>` and `<a>` elements directly
        into `container` (detached via `Element.newEmpty`, single bulk attach), resolving local
        manual `<dfn>`s and WebIDL built-ins on the fly without intermediate `<idl>` placeholders.
        """
        self._forcedInterfaces = parseForcedInterfaces(container)
        exportAttr, _ = container.closestAttr("data-export", "data-noexport")
        self._inheritedExportAttr = exportAttr
        self._inheritedDfnFor = container.treeAttr("data-dfn-for")
        self._canPreResolve = canPreResolveLinks(container)
        self._directDoc = doc
        self._preResolvedRefs = doc.idlCddl.preResolvedRefs
        self._newIdlDfns = newIdlDfns
        self._updatedLocalDfns = updatedLocalDfns
        self._builtinCache = builtinCache
        try:
            self._runConstructs(container, constructs, ui=ui)
        finally:
            self._directDoc = None
            self._forcedInterfaces = None
            self._inheritedExportAttr = None
            self._inheritedDfnFor = None
            self._canPreResolve = False
            self._preResolvedRefs = None
            self._newIdlDfns = None
            self._updatedLocalDfns = None
            self._builtinCache = None

    def _initStream(self, stream: TokenStream) -> None:
        self._raw = stream.raw
        self._starts = stream.starts
        self._ends = stream.ends
        self._texts = stream.texts
        self._cursor = 0
        self._curLine = 1
        # Stored as bare digits because `Element.parseContext` is set on its own promoted slot.
        self._curLineStr = str(self._lineBase + 1) if self._lineBase is not None else None

    def _runConstructs(
        self,
        container: t.ElementT,
        constructs: t.Sequence[ast.Construct],
        *,
        ui: IDLUI | None,
    ) -> None:
        self._strippingLeading = True
        self._lineBase = ui.lineStart if ui is not None else None
        self._parseContext = ui.parseContext if ui is not None else None
        self._fastChildren = []

        if constructs:
            curStream: TokenStream | None = None
            for construct in constructs:
                stream = construct.stream
                if stream is not curStream:
                    if curStream is not None:
                        self._emitRawSlice(len(curStream.raw))
                    curStream = stream
                    self._initStream(stream)
                self._visitConstruct(construct)
            if curStream is not None:
                self._emitRawSlice(len(curStream.raw))
        else:
            # Comment-only or whitespace-only IDL block: preserve non-whitespace text
            # (stripping leading whitespace to match construct-bearing blocks).
            remainingText = container.textContent().lstrip()
            if remainingText:
                self._fastChildren.append(remainingText)

        container.setFreshChildren(self._fastChildren)
        self._fastChildren = []
        self._lineBase = None
        self._parseContext = None
        self._curLineStr = None
        self._raw = ""
        self._starts = []
        self._ends = []
        self._texts = []

    def _advanceLines(self, text: str) -> None:
        if "\n" in text:
            self._curLine += text.count("\n")
            if self._lineBase is not None:
                self._curLineStr = str(self._lineBase + self._curLine)

    def _emitRawSlice(self, endChar: int) -> None:
        cursor = self._cursor
        if endChar <= cursor:
            return
        text = self._raw[cursor:endChar]
        self._cursor = endChar
        self._advanceLines(text)
        if self._strippingLeading:
            text = text.lstrip()
            if not text:
                return
            self._strippingLeading = False
        fastChildren = self._fastChildren
        if fastChildren and isinstance(fastChildren[-1], str):
            fastChildren[-1] += text
        else:
            fastChildren.append(text)

    def _appendLeafElement(self, child: t.ElementT, text: str, endChar: int) -> None:
        self._fastChildren.append(child)
        self._cursor = endChar
        self._advanceLines(text)

    def _emitBuiltinLink(
        self,
        linkType: str,
        startChar: int,
        endChar: int,
        *,
        explicitWebidlSpec: bool = False,
    ) -> None:
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        child = h.Element.newEmpty("a")
        child.attrs = {"data-link-type": linkType}
        if explicitWebidlSpec:
            child.rareBs = {"bs-link-spec": "webidl"}
        child.lineNumber = self._curLineStr
        child.parseContext = self._parseContext
        text = self._raw[startChar:endChar]
        if text:
            child.children.append(text)
        if self._directDoc is not None and self._canPreResolve and self._builtinCache is not None:
            ref = resolveWebIDLBuiltin(self._directDoc, text, linkType, self._builtinCache)
            if ref is not None and self._preResolvedRefs is not None:
                self._preResolvedRefs[child] = ref
        self._appendLeafElement(child, text, endChar)

    def _emitLink(
        self,
        linkType: str,
        startChar: int,
        endChar: int,
        *,
        bsLt: str | None = None,
        bsLinkFor: str | None = None,
        rareBs: dict[str, str] | None = None,
        preRef: Ref | None = None,
    ) -> None:
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        child = h.Element.newEmpty("a")
        child.attrs = {"data-link-type": linkType}
        child.bsLt = bsLt
        child.bsLinkFor = bsLinkFor
        child.rareBs = rareBs
        child.lineNumber = self._curLineStr
        child.parseContext = self._parseContext
        text = self._raw[startChar:endChar]
        if text:
            child.children.append(text)
        if preRef is not None and self._canPreResolve and self._preResolvedRefs is not None:
            self._preResolvedRefs[child] = preRef
        self._appendLeafElement(child, text, endChar)

    def _emitIdl(
        self,
        idlType: str,
        linkingTexts: list[str],
        *,
        forList: list[str],
        forStr: str | None,
        startChar: int,
        endChar: int,
        presetId: str | None = None,
        presetExport: bool = False,
        needsManualDfn: bool = False,
    ) -> None:
        if self._directDoc is None:
            # Indirect mode: emit an `<idl>` placeholder for `mergeMarkup()` + `markupIDLBlock()`.
            self._emitRawSlice(startChar)
            self._strippingLeading = False
            child = h.Element.newEmpty("idl")
            child.bsLt = "|".join(linkingTexts)
            rareBs: dict[str, str] = {"bs-idl-type": idlType}
            if forStr is not None:
                rareBs["bs-idl-for"] = forStr
            if needsManualDfn:
                rareBs["bs-idl-needs-manual-dfn"] = ""
            child.rareBs = rareBs
            if presetId is not None or presetExport:
                htmlAttrs: dict[str, str] = {}
                if presetId is not None:
                    htmlAttrs["id"] = presetId
                if presetExport:
                    htmlAttrs["data-export"] = ""
                child.attrs = htmlAttrs
            child.lineNumber = self._curLineStr
            child.parseContext = self._parseContext
            text = self._raw[startChar:endChar]
            if text:
                child.children.append(text)
            self._appendLeafElement(child, text, endChar)
            return

        # Direct emission replicates `dfns.classifyDfns()` (`bikeshed/dfns/main.py`) for IDL
        # definitions (ID generation, `<code>` wrapping, `data-export`/`data-noexport`, and
        # validation); keep changes to IDL dfn classification in sync between both places.
        doc = self._directDoc
        forceDfn = bool(
            self._forcedInterfaces
            and idlType == "interface"
            and any(lt in self._forcedInterfaces for lt in linkingTexts),
        )
        ref: Ref | str | None = None
        matchedText = ""
        caseWarned = False
        if not forceDfn:
            ref, matchedText, caseWarned = findLocalManualDfn(doc, idlType, linkingTexts, forList)

        if ref is not None and not isinstance(ref, str):
            dfn = ref.el
            assert dfn is not None
            assert self._updatedLocalDfns is not None
            doc.idlCddl.matchedIdlDfns.add(dfn)
            mergeManualDfnLinkingTexts(dfn, linkingTexts, self._updatedLocalDfns)
            self._emitLink(
                idlType,
                startChar,
                endChar,
                bsLt=matchedText,
                bsLinkFor=forStr,
                preRef=ref if ref.text == matchedText else None,
            )
            return

        self._emitRawSlice(startChar)
        self._strippingLeading = False
        el = h.Element.newEmpty("dfn")
        el.lineNumber = self._curLineStr
        el.parseContext = self._parseContext
        text = self._raw[startChar:endChar]

        primaryDfnText = linkingTexts[0]

        effectiveForStr = forStr
        effectiveForList = forList
        if effectiveForStr is None and self._inheritedDfnFor:
            effectiveForStr = self._inheritedDfnFor
            effectiveForList = config.splitForValues(effectiveForStr) or []

        attrs: dict[str, str] = {
            "data-dfn-type": idlType,
            "data-lt": "|".join(linkingTexts),
        }
        el.attrs = attrs
        if text:
            el.children.append(text)

        if len(primaryDfnText) > 300:
            m.warn(
                "Dfn has extremely long text - did you forget the </dfn> tag?",
                el=el,
            )

        if effectiveForStr and idlType in config.typesNotUsingFor:
            m.die(
                f"'{idlType}' definitions don't use a 'for' attribute, but this one claims it's for '{effectiveForStr}' (perhaps inherited from an ancestor). This is probably a markup error.",
                el=el,
            )

        if effectiveForStr:
            attrs["data-dfn-for"] = effectiveForStr

        if idlType != "dfn":
            codeEl = h.Element.newEmpty("code")
            codeEl.bsNohighlight = True
            if text:
                codeEl.children.append(text)
            el.setFreshChildren([codeEl])

        if presetId is not None:
            attrs["id"] = presetId
        else:
            singleFor = effectiveForList[0] if effectiveForList else None
            staticIds = staticIdlDfnIds(idlType, primaryDfnText, singleFor)
            if staticIds is not None:
                rawId, altId = staticIds
                if altId is not None:
                    el.rareBs = {"bs-alternate-id": altId}
            elif idlType in _IDL_FUNCTIONISH_TYPES:
                parenIdx = primaryDfnText.find("(")
                parenlessID = primaryDfnText[:parenIdx] if parenIdx >= 0 else primaryDfnText
                rawId = config.simplifyText(f"{singleFor}-{parenlessID}()")
                altId = config.simplifyText(f"dom-{singleFor}-{primaryDfnText}")
                if primaryDfnText.startswith("[["):
                    rawId += "-slot"
                    altId += "-slot"
                el.rareBs = {"bs-alternate-id": altId}
                rawId = f"dom-{rawId}" if rawId else "dom"
            else:
                rawId = (
                    config.simplifyText(f"{singleFor}-{primaryDfnText}")
                    if singleFor
                    else config.simplifyText(primaryDfnText)
                )
                if idlType in ("dfn", "interface"):
                    pass
                elif idlType == "attribute" and primaryDfnText.startswith("[["):
                    rawId = f"dom-{rawId}-slot" if rawId else "dom--slot"
                elif idlType in _IDL_TYPES_USING_FOR:
                    rawId = f"dom-{rawId}" if rawId else "dom"
                else:
                    rawId = f"{_DFN_TYPE_TO_PREFIX[idlType]}-{rawId}"
            attrs["id"] = h.safeID(doc, rawId)

        if presetExport:
            attrs["data-export"] = ""
        elif self._inheritedExportAttr is not None:
            attrs[self._inheritedExportAttr] = ""
        elif idlType == "dfn":
            attrs["data-noexport"] = "by-default"
        else:
            attrs["data-export"] = "by-default"

        assert self._newIdlDfns is not None
        self._newIdlDfns.append(NewIdlDfn(el, idlType, linkingTexts, effectiveForList))
        if needsManualDfn and not caseWarned:
            doc.idlCddl.missingManualIdlDfns.add(el)
        self._appendLeafElement(el, text, endChar)

    def _visitExtAttrs(self, extAttrs: ast.ExtendedAttributeList | None) -> None:
        if extAttrs is None:
            return
        for ea in extAttrs.attributes:
            self._visitConstruct(ea)

    def _visitArgumentList(self, argList: ast.ArgumentList | None) -> None:
        if argList is None:
            return
        for arg in argList.arguments:
            self._visitConstruct(arg)

    def _visitType(self, idlType: ast.IdlType, construct: ast.Construct) -> None:
        if idlType.extAttrs is not None:
            self._visitExtAttrs(idlType.extAttrs)

        kind = idlType.kind
        if kind == ast.TYPE_NAMED:
            self._emitTypeName(idlType.innerStartTok, construct)
        elif kind in (ast.TYPE_PRIMITIVE, ast.TYPE_STRING, ast.TYPE_BUFFER, ast.TYPE_OBJECT):
            self._emitBuiltinLink("interface", self._starts[idlType.innerStartTok], self._ends[idlType.baseEndTok - 1])
        elif kind == ast.TYPE_ANY:
            self._emitKeyword(idlType.innerStartTok, construct)
        elif kind in (ast.TYPE_SEQUENCE, ast.TYPE_PROMISE):
            self._emitKeyword(idlType.innerStartTok, construct)
            assert idlType.innerType is not None
            self._visitType(idlType.innerType, construct)
        elif kind == ast.TYPE_RECORD:
            self._emitKeyword(idlType.innerStartTok, construct)
            self._emitBuiltinLink("interface", self._starts[idlType.keyTok], self._ends[idlType.keyTok])
            assert idlType.innerType is not None
            self._visitType(idlType.innerType, construct)
        elif kind == ast.TYPE_UNION:
            assert idlType.unionMembers is not None
            for member in idlType.unionMembers:
                self._visitType(member, construct)

    def _visitInheritance(self, inh: ast.Inheritance | None, construct: ast.Construct) -> None:
        if inh is None:
            return
        self._emitTypeName(inh.baseTok, construct)
        if inh.extraBaseToks is not None:
            for tokIdx in inh.extraBaseToks:
                self._emitTypeName(tokIdx, construct)

    def _visitInterfaceContent(self, iface: ast.Interface, owner: ast.Construct) -> None:
        self._emitName(iface.nameTok, owner)
        self._visitInheritance(iface.inheritance, owner)
        # Interface.members prepends constructor extended attributes (already visited via extendedAttributes).
        for member in iface.members:
            if not isinstance(member, ast.ExtendedAttribute):
                self._visitConstruct(member)

    def _visitConstruct(self, construct: ast.Construct) -> None:
        if construct.extendedAttributes is not None:
            self._visitExtAttrs(construct.extendedAttributes)

        if isinstance(construct, ast.Attribute):
            if construct.stringifierTok != NO_TOK:
                self._emitKeyword(construct.stringifierTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)

        elif isinstance(construct, ast.Operation):
            if construct.stringifierTok != NO_TOK:
                self._emitKeyword(construct.stringifierTok, construct)
            if construct.specialToks is not None:
                for tokIdx in construct.specialToks:
                    self._emitKeyword(tokIdx, construct)
            if construct.returnType is not None:
                self._visitType(construct.returnType, construct)
            if construct.nameTok != NO_TOK:
                self._emitName(construct.nameTok, construct)
            if construct.arguments is not None:
                self._visitArgumentList(construct.arguments)

        elif isinstance(construct, (ast.Argument, ast.DictionaryMember, ast.Const, ast.Typedef)):
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)

        elif isinstance(construct, ast.ExtendedAttribute):
            kind = construct.kind
            if kind != ast.EXT_UNKNOWN:
                self._emitName(construct.attrTok, construct)
                if kind in (ast.EXT_IDENT, ast.EXT_IDENT_LIST) and construct.valueToks is not None:
                    for vt in construct.valueToks:
                        self._emitTypeName(vt, construct)
                elif kind == ast.EXT_NAMED_ARG_LIST:
                    assert construct.valueToks is not None
                    self._emitTypeName(construct.valueToks[0], construct)
                    self._visitArgumentList(construct.arguments)
                elif kind == ast.EXT_ARG_LIST:
                    self._visitArgumentList(construct.arguments)
                elif kind == ast.EXT_TYPE_PAIR:
                    assert construct.keyType is not None and construct.valueType is not None
                    self._visitType(construct.keyType, construct)
                    self._visitType(construct.valueType, construct)

        elif isinstance(construct, ast.Interface):
            self._visitInterfaceContent(construct, construct)

        elif isinstance(construct, ast.Dictionary):
            self._emitName(construct.nameTok, construct)
            self._visitInheritance(construct.inheritance, construct)
            for member in construct.members:
                self._visitConstruct(member)

        elif isinstance(construct, ast.Namespace):
            self._emitName(construct.nameTok, construct)
            for member in construct.members:
                self._visitConstruct(member)

        elif isinstance(construct, ast.Enum):
            self._emitName(construct.nameTok, construct)
            for valTok in construct.valueToks:
                self._emitEnumValue(valTok, construct)

        elif isinstance(construct, ast.Callback):
            if construct.interface is not None:
                self._visitInterfaceContent(construct.interface, construct)
            else:
                self._emitName(construct.nameTok, construct)
                assert construct.returnType is not None
                self._visitType(construct.returnType, construct)
                self._visitArgumentList(construct.arguments)

        elif isinstance(construct, ast.IterableMember):
            self._emitKeyword(construct.keywordTok, construct)
            if construct.type is not None:
                self._visitType(construct.type, construct)
            else:
                assert construct.keyType is not None and construct.valueType is not None
                self._visitType(construct.keyType, construct)
                self._visitType(construct.valueType, construct)
            if construct.arguments is not None:
                self._visitArgumentList(construct.arguments)

        elif isinstance(construct, ast.MaplikeMember):
            self._emitKeyword(construct.keywordTok, construct)
            self._visitType(construct.keyType, construct)
            self._visitType(construct.valueType, construct)

        elif isinstance(construct, ast.SetlikeMember):
            self._emitKeyword(construct.keywordTok, construct)
            self._visitType(construct.type, construct)

        elif isinstance(construct, ast.ImplementsStatement):
            self._emitTypeName(construct.nameTok, construct)
            self._emitTypeName(construct.implementsTok, construct)

        elif isinstance(construct, ast.IncludesStatement):
            self._emitTypeName(construct.nameTok, construct)
            self._emitTypeName(construct.includesTok, construct)

    def _emitKeyword(self, tokIdx: int, construct: ast.Construct) -> None:
        """Emit markup for WebIDL syntax keywords (`stringifier`, special ops, built-in types)."""
        if tokIdx == NO_TOK:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if text == "stringifier":
            assert construct.parent is not None and construct.parent.fullName is not None
            parentName = construct.parent.fullName
            if construct.name == "__stringifier__":
                # If no name was defined, you're required to define stringification behavior.
                self._emitLink(
                    "dfn",
                    startChar,
                    endChar,
                    bsLt="stringification behavior",
                    bsLinkFor=parentName,
                )
            else:
                # Otherwise, you *can* point to/dfn stringification behavior if you want.
                self._emitIdl(
                    "dfn",
                    ["stringification behavior"],
                    forList=[parentName],
                    forStr=parentName,
                    startChar=startChar,
                    endChar=endChar,
                    presetId=f"{parentName}-stringification-behavior",
                    presetExport=True,
                )
            return
        if text in ("getter", "setter", "deleter") and construct.idlType == "method":
            # An unnamed special operation gets the pretend name __getter__ etc, so the
            # keyword stands in for the name (failing silently if the spec doesn't define it).
            if construct.name == f"__{text}__":
                assert construct.parent is not None and construct.parent.fullName is not None
                self._emitLink(
                    "method",
                    startChar,
                    endChar,
                    bsLt=t.cast(str, construct.normalName),
                    bsLinkFor=construct.parent.fullName,
                    rareBs={"bs-okay-to-fail": "", "bs-unwrap-on-link-fail": "", "bs-idl-def-link": ""},
                )
            return
        builtinType = _BUILTIN_TYPES.get(text)
        if builtinType is not None:
            self._emitBuiltinLink(builtinType, startChar, endChar, explicitWebidlSpec=True)

    def _emitTypeName(self, tokIdx: int, construct: ast.Construct) -> None:
        """Emit markup for non-defining type names, extended-attribute targets, and constructor aliases."""
        if tokIdx == NO_TOK:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if construct.idlType == "extended-attribute":
            # Names in [Exposed=Foo] are [Global] tokens, not interface names; don't link them.
            if construct.name == "Exposed":
                return
            # In [PutForwards=value] attribute Target prop, `value` is an attribute on `Target`.
            if construct.name == "PutForwards" and isinstance(construct.parent, ast.Attribute):
                typeName = construct.parent.type.unattributedNonNullText.strip()
                self._emitLink("attribute", startChar, endChar, bsLinkFor=typeName)
                return
            # [LegacyWindowAlias] defines additional interface names, just like the interface itself.
            if construct.name == "LegacyWindowAlias":
                self._emitIdl("interface", [text], forList=[], forStr=None, startChar=startChar, endChar=endChar)
                return
        elif construct.idlType == "constructor":
            # The constructor name in [LegacyFactoryFunction] defines that constructor.
            assert construct.parent is not None and construct.parent.name is not None
            linkingTexts = construct.methodNames
            if not linkingTexts:
                methodName = construct.normalName
                assert methodName is not None
                linkingTexts = [methodName]
            parentName = construct.parent.name
            self._emitIdl(
                "constructor",
                linkingTexts,
                forList=[parentName],
                forStr=parentName,
                startChar=startChar,
                endChar=endChar,
            )
            return
        self._emitLink("idl-name", startChar, endChar)

    def _emitName(self, tokIdx: int, construct: ast.Construct) -> None:
        """Emit markup for defining names (interfaces, methods, attributes, arguments, etc.)."""
        if tokIdx == NO_TOK:
            return
        idlType = construct.idlType
        if idlType not in config.idlTypes:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if idlType == "constructor":
            # Deprecated [Constructor] is diagnosed by `validateIDLConstructs()`.
            if text == "Constructor":
                return
            # [LegacyNamedConstructor] / [LegacyFactoryFunction] link as extended attributes.
            self._emitLink("extended-attribute", startChar, endChar, bsLinkFor="")
            return
        if idlType == "argument" and construct.parent is not None and construct.parent.idlType == "constructor":
            # Don't mark up arguments to constructor extended attributes.
            return

        refType = "idl"
        if idlType == "method":
            assert isinstance(construct, ast.Operation)
            if construct.isConstructor:
                idlType = "constructor"
            linkingTexts = self._getMethodLinkingTexts(construct)
        elif idlType in config.functionishTypes:
            assert isinstance(construct, ast.Operation)
            linkingTexts = self._getMethodLinkingTexts(construct)
        elif idlType == "attribute":
            assert isinstance(construct, ast.Attribute)
            linkingTexts = construct.linkingTexts
        else:
            normalName = construct.normalName
            assert normalName is not None
            linkingTexts = [normalName]

        if idlType in config.functionishTypes:
            pass
        elif idlType == "extended-attribute":
            refType = "link"
        elif idlType in ("interface", "namespace", "dictionary"):
            if isinstance(construct, (ast.Interface, ast.Namespace, ast.Dictionary)) and construct.partial:
                refType = "link"

        if refType == "link":
            self._emitLink(idlType, startChar, endChar, bsLt=linkingTexts[0])
            return

        forStr: str | None = None
        forList: list[str] = []
        if idlType in config.typesUsingFor and construct.parent is not None:
            if idlType == "argument" and construct.parent.idlType == "method":
                assert isinstance(construct.parent, ast.Operation)
                forStr, forList = self._getMethodArgForAndList(construct.parent)
            else:
                parentName = construct.parent.fullName
                if parentName is not None:
                    forStr = parentName
                    forList = [parentName]

        self._emitIdl(
            idlType,
            linkingTexts,
            forList=forList,
            forStr=forStr,
            startChar=startChar,
            endChar=endChar,
            needsManualDfn=_needsManualDfn(idlType, construct),
        )

    def _emitEnumValue(self, tokIdx: int, construct: ast.Construct) -> None:
        text = self._texts[tokIdx]
        parentName = t.cast(str, construct.name)
        # Split on "|" to match the indirect `<idl bs-lt="...">` -> `data-lt` splitting in `classifyDfns`.
        linkingTexts = text.split("|") if "|" in text else [text]
        self._emitIdl(
            "enum-value",
            linkingTexts,
            forList=[parentName],
            forStr=parentName,
            startChar=self._starts[tokIdx],
            endChar=self._ends[tokIdx],
        )

    def _getMethodLinkingTexts(self, method: ast.Operation) -> list[str]:
        if self._cachedMethod is not method:
            self._cachedMethod = method
            self._cachedMethodTexts = method.linkingTexts
            self._cachedMethodFor = None
            self._cachedMethodForList = []
        return self._cachedMethodTexts

    def _getMethodArgForAndList(self, method: ast.Operation) -> tuple[str, list[str]]:
        if self._cachedMethod is method and self._cachedMethodFor is not None:
            return self._cachedMethodFor, self._cachedMethodForList
        linkingTexts = self._getMethodLinkingTexts(method)
        assert method.parent is not None
        interfaceName = method.parent.name
        forList = [f"{interfaceName}/{meth}" for meth in linkingTexts]
        result = ", ".join(forList)
        self._cachedMethodFor = result
        self._cachedMethodForList = forList
        return result, forList
