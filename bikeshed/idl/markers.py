from __future__ import annotations

import contextlib
import dataclasses
import re

from .. import config, h, t
from .. import messages as m
from ..refs.ref import Ref
from . import ast
from .tokenizer import TokenStream

if t.TYPE_CHECKING:
    from .parser import IDLParser

    ElementSpecT = tuple[str, dict[str, str]] | None


class NewIdlDfn(t.NamedTuple):
    """Metadata for a freshly emitted IDL `<dfn>` awaiting `ReferenceManager` registration."""

    el: t.ElementT
    linkType: str
    linkingTexts: list[str]
    forList: list[str]


class _BuiltinSpec(t.NamedTuple):
    name: str
    linkType: str
    frag: str


class _BufferedMessage(t.NamedTuple):
    isError: bool
    opts: m.MessageOptions


class _BuilderError(t.NamedTuple):
    message: str
    lineNum: str | None


def parseForcedInterfaces(el: t.ElementT) -> set[str] | None:
    """Parse `bs-dfn-force` attribute tokens into forced interface names (or None if unset)."""
    rawForce = el.treeAttr("bs-dfn-force")
    if not rawForce:
        return None
    return {x.removesuffix("<interface>") for x in rawForce.split()}


def canPreResolveLinks(el: t.ElementT) -> bool:
    """Return True if no ancestor link-override attrs prevent pre-resolving IDL links inside `el`."""
    return not (
        el.treeAttr("bs-link-spec")
        or el.treeAttr("bs-link-status")
        or el.treeAttr("bs-link-for")
        or el.treeAttr("bs-link-for-hint")
    )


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

_SPEC_LINK_INTERFACE: tuple[str, dict[str, str]] = ("a", {"data-link-type": "interface"})
_SPEC_LINK_IDL_NAME: tuple[str, dict[str, str]] = ("a", {"data-link-type": "idl-name"})
_SPEC_LINK_EXT_ATTR: tuple[str, dict[str, str]] = ("a", {"data-link-type": "extended-attribute", "bs-link-for": ""})
_SPEC_BUILTIN_TYPES: dict[str, tuple[str, dict[str, str]]] = {
    name: ("a", {"bs-link-spec": "webidl", "data-link-type": linkType}) for name, linkType in _BUILTIN_TYPES.items()
}

_DFN_TYPE_TO_PREFIX: dict[str, str] = {v: k for k, v in config.dfnClassToType.items()}
_IDL_FUNCTIONISH_TYPES: frozenset[str] = config.functionishTypes & config.idlTypes
_IDL_TYPES_USING_FOR: frozenset[str] = config.idlTypes & config.typesUsingFor

# Pre-populated WebIDL built-in Ref objects matching Shepherd's webidl anchor records.
# Used as a fast path for IDL-block links when not building WebIDL itself and not overridden
# locally, via <pre class=anchors>, or via link-defaults.
_WEBIDL_BUILTIN_SPECS: tuple[_BuiltinSpec, ...] = (
    _BuiltinSpec("DOMString", "interface", "idl-DOMString"),
    _BuiltinSpec("USVString", "interface", "idl-USVString"),
    _BuiltinSpec("ByteString", "interface", "idl-ByteString"),
    _BuiltinSpec("boolean", "interface", "idl-boolean"),
    _BuiltinSpec("byte", "interface", "idl-byte"),
    _BuiltinSpec("octet", "interface", "idl-octet"),
    _BuiltinSpec("short", "interface", "idl-short"),
    _BuiltinSpec("unsigned short", "interface", "idl-unsigned-short"),
    _BuiltinSpec("long", "interface", "idl-long"),
    _BuiltinSpec("unsigned long", "interface", "idl-unsigned-long"),
    _BuiltinSpec("long long", "interface", "idl-long-long"),
    _BuiltinSpec("unsigned long long", "interface", "idl-unsigned-long-long"),
    _BuiltinSpec("float", "interface", "idl-float"),
    _BuiltinSpec("unrestricted float", "interface", "idl-unrestricted-float"),
    _BuiltinSpec("double", "interface", "idl-double"),
    _BuiltinSpec("unrestricted double", "interface", "idl-unrestricted-double"),
    _BuiltinSpec("undefined", "interface", "idl-undefined"),
    _BuiltinSpec("bigint", "interface", "idl-bigint"),
    _BuiltinSpec("object", "interface", "idl-object"),
    _BuiltinSpec("ArrayBuffer", "interface", "idl-ArrayBuffer"),
    _BuiltinSpec("DataView", "interface", "idl-DataView"),
    _BuiltinSpec("Int8Array", "interface", "idl-Int8Array"),
    _BuiltinSpec("Int16Array", "interface", "idl-Int16Array"),
    _BuiltinSpec("Int32Array", "interface", "idl-Int32Array"),
    _BuiltinSpec("Uint8Array", "interface", "idl-Uint8Array"),
    _BuiltinSpec("Uint16Array", "interface", "idl-Uint16Array"),
    _BuiltinSpec("Uint32Array", "interface", "idl-Uint32Array"),
    _BuiltinSpec("Uint8ClampedArray", "interface", "idl-Uint8ClampedArray"),
    _BuiltinSpec("Float16Array", "interface", "idl-Float16Array"),
    _BuiltinSpec("Float32Array", "interface", "idl-Float32Array"),
    _BuiltinSpec("Float64Array", "interface", "idl-Float64Array"),
    _BuiltinSpec("any", "interface", "idl-any"),
    _BuiltinSpec("Promise", "interface", "idl-promise"),
    _BuiltinSpec("FrozenArray", "interface", "idl-frozen-array"),
    _BuiltinSpec("ObservableArray", "interface", "idl-observable-array"),
    _BuiltinSpec("sequence", "dfn", "idl-sequence"),
    _BuiltinSpec("record", "dfn", "idl-record"),
    _BuiltinSpec("iterable", "dfn", "dfn-iterable"),
    _BuiltinSpec("maplike", "dfn", "dfn-maplike"),
    _BuiltinSpec("setlike", "dfn", "dfn-setlike"),
)

_WEBIDL_BUILTIN_REFS: dict[tuple[str, str], Ref] = {
    (spec.name, spec.linkType): Ref(
        text=spec.name,
        displayText=spec.name,
        type=spec.linkType,
        status="current",
        spec="webidl",
        shortname="webidl",
        level="1",
        url=f"https://webidl.spec.whatwg.org/#{spec.frag}",
        export=True,
        normative=True,
        for_=[],
    )
    for spec in _WEBIDL_BUILTIN_SPECS
}


def normalizeIdlWhitespace(text: str) -> str:
    # Remove all whitespace, then add a single space after commas.
    return "".join(text.split()).replace(",", ", ")


def resolveWebIDLBuiltin(
    doc: t.SpecT,
    text: str,
    linkType: str,
    cache: dict[tuple[str, str], Ref | None],
) -> Ref | None:
    """Return the pre-populated WebIDL built-in `Ref` if safe to bypass `getRef`, else `None`."""
    key = (text, linkType)
    if key in cache:
        return cache[key]
    ref = _WEBIDL_BUILTIN_REFS.get(key)
    if ref is None:
        cache[key] = None
        return None
    refsMgr = doc.refs
    if (
        refsMgr.shortname == "webidl"
        or "webidl" in refsMgr.ignoredSpecs
        or any(old == "webidl" for old, _ in refsMgr.replacedSpecs)
    ):
        cache[key] = None
        return None
    if text in refsMgr.localRefs.refs or text in refsMgr.anchorBlockRefs.refs:
        cache[key] = None
        return None
    for candText in (text, text.lower()):
        defaults = refsMgr.defaultSpecs.get(candText)
        if defaults:
            for dfnSpec, dfnType, dfnStatus, _ in defaults:
                if (dfnSpec != "webidl" or dfnStatus not in (None, "current")) and config.linkTypeIn(dfnType, linkType):
                    cache[key] = None
                    return None
    cache[key] = ref
    return ref


def findLocalManualDfn(
    doc: t.SpecT,
    idlType: str,
    linkingTexts: t.Sequence[str],
    linkFors: t.Sequence[str],
    el: t.ElementT | None = None,
) -> tuple[Ref | str | None, str]:
    """
    Fast local-only lookup matching `doc.refs.getRef(..., status='local', error=False)`.
    Checks `localRefs.refs` directly in O(1) and only falls back to full `getRef` on
    ambiguous matches, `dfn` conjugations, or IDL text variations (`_foo`, `foo()`, enum quotes).

    Returns `(refOrSentinel, matchedText)`, where a `str` sentinel (e.g. `"ambiguous"` from
    `ReferenceManager.getRef(..., error=False)`) indicates a non-unique/failed lookup and is
    treated identically to `None` by callers. Keep variation checks in sync with
    `ReferenceManager.queryRefs()` (`bikeshed/refs/manager.py`).
    """
    localRefs = doc.refs.localRefs
    refsDict = localRefs.refs
    localMethods = localRefs.methods
    linkTypes = config.linkTypeToDfnType.get(idlType) or frozenset((idlType,))
    forsToCheck: t.Sequence[str | None] = linkFors if linkFors else (None,)

    def fallbackGetRef(text: str, linkFor: str | None) -> Ref | str | None:
        return doc.refs.getRef(
            text=text,
            linkType=idlType,
            linkFor=linkFor,
            status="local",
            el=el,
            error=False,
        )

    lastText = ""
    for idlText in linkingTexts:
        lastText = idlText
        if idlType == "dfn":
            for linkFor in forsToCheck:
                ref = fallbackGetRef(idlText, linkFor)
                if ref:
                    return ref, idlText
            continue

        directCandidates = refsDict.get(idlText)
        hasVariation = False
        if not directCandidates:
            alt1 = idlText[1:] if idlText.startswith("_") else ("_" + idlText)
            if alt1 in refsDict:
                hasVariation = True
            elif "(" not in idlText and (
                (idlText + "()") in refsDict or (localMethods and (idlText + "()") in localMethods)
            ):
                hasVariation = True
            elif idlText.endswith("()") and localMethods and idlText in localMethods:
                hasVariation = True
            elif idlType == "enum-value":
                altQuote = (
                    idlText[1:-1] if len(idlText) >= 2 and idlText[0] == '"' and idlText[-1] == '"' else f'"{idlText}"'
                )
                if altQuote in refsDict:
                    hasVariation = True

        for linkFor in forsToCheck:
            if directCandidates:
                if linkFor is None:
                    matched = [r for r in directCandidates if r.type in linkTypes]
                else:
                    matched = [r for r in directCandidates if r.type in linkTypes and linkFor in r.for_]
                if len(matched) == 1:
                    if linkFor is not None or not matched[0].for_:
                        return matched[0], idlText
                    # For-less match on a for-full local ref requires getRef's ambiguity check.
                    ref = fallbackGetRef(idlText, linkFor)
                    if ref:
                        return ref, idlText
                    continue
                if len(matched) > 1:
                    ref = fallbackGetRef(idlText, linkFor)
                    if ref:
                        return ref, idlText
                    continue
            if hasVariation or (
                directCandidates and idlText.endswith("()") and localMethods and idlText in localMethods
            ):
                ref = fallbackGetRef(idlText, linkFor)
                if ref:
                    return ref, idlText
    return None, lastText


def mergeManualDfnLinkingTexts(
    dfn: t.ElementT,
    idlLinkingTexts: t.Sequence[str],
    updatedLocalDfns: dict[t.ElementT, list[str]],
) -> None:
    """
    Merge auto-generated IDL linking texts onto a matched manual `<dfn>`, updating `data-lt`
    only when changed and recording only genuinely new linking texts for `localRefs` registration.
    """
    oldLt = dfn.get("data-lt")
    if (
        len(idlLinkingTexts) == 1
        and oldLt == idlLinkingTexts[0]
        and " " not in oldLt
        and "\t" not in oldLt
        and "\n" not in oldLt
        and "," not in oldLt
    ):
        return
    oldParts = oldLt.split("|") if oldLt is not None else []
    oldRawSet = set(oldParts)
    newParts = [normalizeIdlWhitespace(x) for x in idlLinkingTexts]
    for lt in (normalizeIdlWhitespace(x) for x in oldParts):
        if lt not in newParts:
            newParts.append(lt)
    newLt = "|".join(newParts)
    if newLt != oldLt:
        dfn.set("data-lt", newLt)
    added = [lt for lt in newParts if lt not in oldRawSet]
    if added:
        existingAdded = updatedLocalDfns.get(dfn)
        if existingAdded is None:
            updatedLocalDfns[dfn] = added
        else:
            for lt in added:
                if lt not in existingAdded:
                    existingAdded.append(lt)


def _resolveDictionaryTypes(
    idlType: ast.IdlType,
    symbolTable: dict[str, ast.Construct],
    _seenTypedefs: set[str] | None = None,
) -> list[ast.Dictionary]:
    """Return any top-level or flattened-union `Dictionary` symbols referenced by `idlType` (unwrapping `typedef`s)."""
    dicts: list[ast.Dictionary] = []
    for typeName in idlType.typeNames:
        sym = symbolTable.get(typeName)
        if isinstance(sym, ast.Dictionary):
            dicts.append(sym)
        elif isinstance(sym, ast.Typedef):
            seen = _seenTypedefs if _seenTypedefs is not None else set()
            if typeName not in seen:
                seen.add(typeName)
                dicts.extend(_resolveDictionaryTypes(sym.type, symbolTable, seen))
    return dicts


def checkDictionaryArguments(
    argList: ast.ArgumentList,
    symbolTable: dict[str, ast.Construct],
    ui: IDLUI | None,
) -> None:
    """Validate that required dictionary arguments without required members are flagged."""
    args = argList.arguments
    if not args:
        return
    for index, argument in enumerate(args):
        if argument.required and not any(arg2.required for arg2 in args[index + 1 :]):
            for sym in _resolveDictionaryTypes(argument.type, symbolTable):
                if not sym.hasRequiredMembers(symbolTable, unknownIsRequired=True):
                    lineOffset = (
                        argList.stream.lineAt(argList.closeParenTok)
                        if argList.closeParenTok >= 0
                        else argList.stream.lineAfter(argList.endTok - 1)
                    )
                    lineNum = ui.formatLineNum(lineOffset) if ui is not None else None
                    m.die(
                        f'Dictionary argument "{argument.name}" without required members must be marked optional',
                        lineNum=lineNum,
                    )
                    break


def validateIDLConstructs(
    constructs: t.Sequence[ast.Construct],
    *,
    symbolTable: dict[str, ast.Construct],
    ui: IDLUI | None,
) -> None:
    """
    Run semantic WebIDL validations (`[Constructor]` deprecation and required-dictionary-argument checks)
    directly on parsed constructs with exact line numbers, without building DOM.
    """

    def checkExtAttrs(extAttrs: ast.ExtendedAttributeList | None) -> None:
        if extAttrs is None:
            return
        for ea in extAttrs.attributes:
            if ea.idlType == "constructor" and ea.attribute == "Constructor":
                parentName = ea.parent.name if ea.parent is not None else None
                tok = ea.attrTok if ea.attrTok >= 0 else ea.startTok
                lineNum = ea.stream.formatLineAt(tok)
                m.die(
                    f"The [Constructor] extended attribute (on {parentName}) is deprecated, please switch to a constructor() method.",
                    lineNum=lineNum,
                )
            elif ea.arguments is not None and ea.arguments.arguments:
                checkDictionaryArguments(ea.arguments, symbolTable, ui)

    def walkConstruct(construct: ast.Construct) -> None:
        checkExtAttrs(construct.extendedAttributes)
        if isinstance(construct, ast.Interface):
            # Interface.members prepends constructor extended attributes (already checked above).
            for member in construct.members:
                if not isinstance(member, ast.ExtendedAttribute):
                    walkConstruct(member)
        elif isinstance(construct, ast.Callback):
            if construct.interface is not None:
                for member in construct.interface.members:
                    if not isinstance(member, ast.ExtendedAttribute):
                        walkConstruct(member)
            elif construct.arguments is not None and construct.arguments.arguments:
                checkDictionaryArguments(construct.arguments, symbolTable, ui)
        elif isinstance(construct, (ast.Dictionary, ast.Namespace)):
            for member in construct.members:
                walkConstruct(member)
        elif isinstance(construct, (ast.Operation, ast.IterableMember)):
            if construct.arguments is not None and construct.arguments.arguments:
                checkDictionaryArguments(construct.arguments, symbolTable, ui)

    for construct in constructs:
        walkConstruct(construct)


@dataclasses.dataclass
class IDLUI:
    lineStart: int | None
    parseContext: str | None = None
    buffered: bool = False
    messages: list[_BufferedMessage] = dataclasses.field(default_factory=list)

    @staticmethod
    def fromEl(el: t.ElementT, *, buffered: bool = False) -> IDLUI:
        lineNum = h.parseLineNumber(el)
        if lineNum is not None:
            # TokenStream line numbers are 1-based, so subtract 1 to convert to an additive base;
            # `bs-line-number-content-adjustment` records how many leading blank lines were stripped
            # by `dedentElement()` before IDL parsing.
            adjStr = el.get("bs-line-number-content-adjustment")
            if adjStr is not None:
                with contextlib.suppress(ValueError):
                    lineNum += int(adjStr) - 1
            else:
                lineNum -= 1
        context = el.get("bs-parse-context", None)
        return IDLUI(lineStart=lineNum, parseContext=context, buffered=buffered)

    def formatLineNum(self, localNum: int) -> str:
        ret = str((self.lineStart or 0) + localNum)
        if self.parseContext:
            ret += f" of {self.parseContext}"
        return ret

    def formatMessage(self, msg: str) -> m.MessageOptions:
        match = re.match(r".*?LINE: (\d+) - (.*)", msg.strip())
        if not match:
            return m.MessageOptions(msg.rstrip())
        localLineNum = int(match[1])
        detail = match[2]
        return m.MessageOptions(detail, lineNum=self.formatLineNum(localLineNum))

    def error(self, detail: str, lineNum: int | None = None) -> None:
        opts = m.MessageOptions(detail, lineNum=self.formatLineNum(lineNum) if lineNum is not None else None)
        if self.buffered:
            self.messages.append(_BufferedMessage(True, opts))
        else:
            opts.die()

    def warn(self, msg: str) -> None:
        opts = self.formatMessage(msg)
        if self.buffered:
            self.messages.append(_BufferedMessage(True, opts))
        else:
            opts.die()

    def note(self, detail: str, lineNum: int | None = None) -> None:
        if lineNum is not None:
            opts = m.MessageOptions(detail, lineNum=self.formatLineNum(lineNum))
        else:
            opts = self.formatMessage(detail)
        if self.buffered:
            self.messages.append(_BufferedMessage(False, opts))
        else:
            opts.warn()

    def flush(self) -> None:
        for msg in self.messages:
            if msg.isError:
                msg.opts.die()
            else:
                msg.opts.warn()
        self.messages.clear()


class IDLSilent:
    def error(self, detail: str, lineNum: int | None = None) -> None:
        pass

    def warn(self, msg: str) -> None:
        pass

    def note(self, detail: str, lineNum: int | None = None) -> None:
        pass

    def formatLineNum(self, localNum: int) -> str | None:
        del localNum
        return None


class IDLTreeBuilder:
    """
    Walks parsed WebIDL AST constructs and populates a DOM container directly using
    char-offset slices from each construct's `TokenStream.raw` (zero intermediate
    markup tree allocations, guaranteed lossless text preservation).
    """

    _isDebug: bool = False

    def __init__(self) -> None:
        self._parentEl: t.ElementT | None = None
        self._fastChildren: list[t.NodeT] | None = None
        self._raw: str = ""
        self._starts: list[int] = []
        self._ends: list[int] = []
        self._texts: list[str] = []
        self._cursor: int = 0
        self._strippingLeading: bool = True
        self._symbolTable: dict[str, ast.Construct] | None = None
        self._ui: IDLUI | None = None
        self._lineBase: int | None = None
        self._parseContext: str | None = None
        self._curLine: int = 1
        self._curLineStr: str | None = None
        self.idlElements: list[t.ElementT] = []

    def buildInto(self, container: t.ElementT, widl: IDLParser) -> None:
        self.buildIntoConstructs(container, widl.constructs, symbolTable=widl.symbolTable)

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
        symbolTable: dict[str, ast.Construct] | None,
        ui: IDLUI | None,
    ) -> None:
        self._strippingLeading = True
        self._symbolTable = symbolTable
        self._ui = ui
        self._lineBase = ui.lineStart if ui is not None else None
        self._parseContext = ui.parseContext if ui is not None else None
        self.idlElements = []

        useFast = not self._isDebug
        if useFast:
            self._fastChildren = []
            self._parentEl = None
        else:
            container.clearContents()
            self._fastChildren = None
            self._parentEl = container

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
                if self._fastChildren is not None:
                    self._fastChildren.append(remainingText)
                else:
                    assert self._parentEl is not None
                    self._parentEl.appendText(remainingText)

        if useFast:
            assert self._fastChildren is not None
            container.setFreshChildren(self._fastChildren)
            self._fastChildren = None

        self._parentEl = None
        self._symbolTable = None
        self._ui = None
        self._lineBase = None
        self._parseContext = None
        self._curLineStr = None
        self._raw = ""
        self._starts = []
        self._ends = []
        self._texts = []

    def buildIntoConstructs(
        self,
        container: t.ElementT,
        constructs: t.Sequence[ast.Construct],
        *,
        symbolTable: dict[str, ast.Construct] | None = None,
        ui: IDLUI | None = None,
    ) -> None:
        self._runConstructs(container, constructs, symbolTable=symbolTable, ui=ui)

    def buildNodes(self, widl: IDLParser) -> list[t.NodeT]:
        return self.buildNodesFromConstructs(widl.constructs, symbolTable=widl.symbolTable)

    def buildNodesFromConstructs(
        self,
        constructs: t.Sequence[ast.Construct],
        *,
        symbolTable: dict[str, ast.Construct] | None = None,
        ui: IDLUI | None = None,
    ) -> list[t.NodeT]:
        container = h.Element.newEmpty("div")
        self.buildIntoConstructs(container, constructs, symbolTable=symbolTable, ui=ui)
        return container.clearChildren()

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
        if fastChildren is not None:
            if fastChildren and isinstance(fastChildren[-1], str):
                fastChildren[-1] += text
            else:
                fastChildren.append(text)
        else:
            assert self._parentEl is not None
            self._parentEl.appendText(text)

    def _appendLeafElement(self, child: t.ElementT, text: str, endChar: int) -> None:
        fastChildren = self._fastChildren
        if fastChildren is not None:
            fastChildren.append(child)
        else:
            assert self._parentEl is not None
            self._parentEl.appendElement(child)
        self._cursor = endChar
        self._advanceLines(text)

    def _emitLeafSpan(self, spec: ElementSpecT, startChar: int, endChar: int) -> None:
        if spec is None:
            return
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        tag, attrs = spec
        child = h.Element(tag, attrs)
        child.lineNumber = self._curLineStr
        child.parseContext = self._parseContext
        text = self._raw[startChar:endChar]
        if text:
            child.children.append(text)
        if tag == "idl":
            self.idlElements.append(child)
        self._appendLeafElement(child, text, endChar)

    def _pushWrapper(self, spec: ElementSpecT, startChar: int) -> t.ElementT | None:
        if spec is None:
            return None
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        assert self._parentEl is not None
        tag, attrs = spec
        child = h.Element(tag, attrs)
        self._parentEl.appendElement(child)
        prevParent = self._parentEl
        self._parentEl = child
        return prevParent

    def _popWrapper(self, prevParent: t.ElementT | None, endChar: int) -> None:
        if prevParent is None:
            return
        self._emitRawSlice(endChar)
        self._parentEl = prevParent

    def _emitKeyword(self, tokIdx: int, construct: ast.Construct) -> None:
        if tokIdx < 0:
            return
        spec = self._keywordSpec(self._texts[tokIdx], construct)
        if spec is not None:
            self._emitLeafSpan(spec, self._starts[tokIdx], self._ends[tokIdx])

    def _emitName(self, tokIdx: int, construct: ast.Construct) -> None:
        if tokIdx < 0:
            return
        spec = self._nameSpec(self._texts[tokIdx], construct)
        if spec is not None:
            self._emitLeafSpan(spec, self._starts[tokIdx], self._ends[tokIdx])

    def _emitTypeName(self, tokIdx: int, construct: ast.Construct) -> None:
        if tokIdx < 0:
            return
        spec = self._typeNameSpec(self._texts[tokIdx], construct)
        if spec is not None:
            self._emitLeafSpan(spec, self._starts[tokIdx], self._ends[tokIdx])

    def _emitEnumValue(self, tokIdx: int, construct: ast.Construct) -> None:
        spec = self._enumValueSpec(self._texts[tokIdx], construct)
        if spec is not None:
            self._emitLeafSpan(spec, self._starts[tokIdx], self._ends[tokIdx])

    def _checkDictionaryArguments(self, argList: ast.ArgumentList) -> None:
        assert self._symbolTable is not None
        checkDictionaryArguments(argList, self._symbolTable, self._ui)

    def _emitPrimitiveSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        self._emitLeafSpan(self._primitiveTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)

    def _emitStringSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        self._emitLeafSpan(self._stringTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)

    def _emitBufferSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        self._emitLeafSpan(self._bufferTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)

    def _emitObjectSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        self._emitLeafSpan(self._objectTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)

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
        if self._symbolTable is not None and argList.arguments:
            self._checkDictionaryArguments(argList)

    def _visitType(self, idlType: ast.IdlType, construct: ast.Construct, *, wrapType: bool = True) -> None:
        prevTypeParent: t.ElementT | None = None
        if wrapType and self._isDebug:
            typeText = idlType.stream.slice(idlType.startTok, idlType.endTok)
            prevTypeParent = self._pushWrapper(self._typeSpec(typeText, construct), self._starts[idlType.startTok])

        if idlType.extAttrs is not None:
            self._visitExtAttrs(idlType.extAttrs)

        kind = idlType.kind
        if kind == ast.TYPE_NAMED:
            self._emitTypeName(idlType.innerStartTok, construct)
        elif kind == ast.TYPE_PRIMITIVE:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitPrimitiveSpan(startChar, endChar, construct)
            else:
                prevPrim = self._pushWrapper(
                    self._primitiveTypeSpec(self._raw[startChar:endChar], construct),
                    startChar,
                )
                for tokIdx in range(idlType.innerStartTok, idlType.baseEndTok):
                    self._emitKeyword(tokIdx, construct)
                self._popWrapper(prevPrim, endChar)
        elif kind == ast.TYPE_STRING:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitStringSpan(startChar, endChar, construct)
            else:
                prevStr = self._pushWrapper(self._stringTypeSpec(self._raw[startChar:endChar], construct), startChar)
                self._emitKeyword(idlType.innerStartTok, construct)
                self._popWrapper(prevStr, endChar)
        elif kind == ast.TYPE_BUFFER:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitBufferSpan(startChar, endChar, construct)
            else:
                prevBuf = self._pushWrapper(self._bufferTypeSpec(self._raw[startChar:endChar], construct), startChar)
                self._emitKeyword(idlType.innerStartTok, construct)
                self._popWrapper(prevBuf, endChar)
        elif kind == ast.TYPE_OBJECT:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitObjectSpan(startChar, endChar, construct)
            else:
                prevObj = self._pushWrapper(self._objectTypeSpec(self._raw[startChar:endChar], construct), startChar)
                self._emitKeyword(idlType.innerStartTok, construct)
                self._popWrapper(prevObj, endChar)
        elif kind == ast.TYPE_ANY:
            self._emitKeyword(idlType.innerStartTok, construct)
        elif kind in (ast.TYPE_SEQUENCE, ast.TYPE_PROMISE):
            self._emitKeyword(idlType.innerStartTok, construct)
            assert idlType.innerType is not None
            self._visitType(idlType.innerType, construct, wrapType=True)
        elif kind == ast.TYPE_RECORD:
            self._emitKeyword(idlType.innerStartTok, construct)
            keyStart = self._starts[idlType.keyTok]
            keyEnd = self._ends[idlType.keyTok]
            if not self._isDebug:
                self._emitStringSpan(keyStart, keyEnd, construct)
            else:
                prevKey = self._pushWrapper(self._stringTypeSpec(self._raw[keyStart:keyEnd], construct), keyStart)
                self._emitKeyword(idlType.keyTok, construct)
                self._popWrapper(prevKey, keyEnd)
            assert idlType.innerType is not None
            self._visitType(idlType.innerType, construct, wrapType=False)
        elif kind == ast.TYPE_UNION:
            assert idlType.unionMembers is not None
            for idx, member in enumerate(idlType.unionMembers):
                if idx > 0 and self._isDebug:
                    # Emit the "or" keyword right before this member in debug mode.
                    orTok = member.startTok - 1
                    self._emitKeyword(orTok, construct)
                self._visitType(member, construct, wrapType=True)

        if prevTypeParent is not None:
            self._popWrapper(prevTypeParent, self._ends[idlType.endTok - 1])

    def _visitInheritance(self, inh: ast.Inheritance | None, construct: ast.Construct) -> None:
        if inh is None:
            return
        self._emitTypeName(inh.baseTok, construct)
        if inh.extraBaseToks is not None:
            for tokIdx in inh.extraBaseToks:
                self._emitTypeName(tokIdx, construct)

    def _visitInterfaceContent(self, iface: ast.Interface, owner: ast.Construct) -> None:
        if self._isDebug:
            self._emitKeyword(iface.partialTok, owner)
            self._emitKeyword(iface.interfaceTok, owner)
            self._emitKeyword(iface.mixinTok, owner)
        self._emitName(iface.nameTok, owner)
        self._visitInheritance(iface.inheritance, owner)
        # Interface.members prepends constructor extended attributes (already visited via extendedAttributes).
        for member in iface.members:
            if not isinstance(member, ast.ExtendedAttribute):
                self._visitConstruct(member)

    def _visitConstruct(self, construct: ast.Construct) -> None:
        prevParent: t.ElementT | None = None
        if self._isDebug and construct.startTok < construct.endTok:
            prevParent = self._pushWrapper(self._constructSpec(construct), self._starts[construct.startTok])

        if construct.extendedAttributes is not None:
            self._visitExtAttrs(construct.extendedAttributes)

        if isinstance(construct, ast.Attribute):
            if construct.stringifierTok >= 0:
                self._emitKeyword(construct.stringifierTok, construct)
            if self._isDebug:
                self._emitKeyword(construct.staticTok, construct)
                self._emitKeyword(construct.inheritTok, construct)
                self._emitKeyword(construct.readonlyTok, construct)
                self._emitKeyword(construct.attrKeywordTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)

        elif isinstance(construct, ast.Operation):
            if construct.stringifierTok >= 0:
                self._emitKeyword(construct.stringifierTok, construct)
            if self._isDebug:
                self._emitKeyword(construct.staticTok, construct)
            if construct.specialToks is not None:
                for tokIdx in construct.specialToks:
                    self._emitKeyword(tokIdx, construct)
            if construct.returnType is not None:
                self._visitType(construct.returnType, construct)
            if construct.nameTok >= 0:
                self._emitName(construct.nameTok, construct)
            if construct.arguments is not None:
                self._visitArgumentList(construct.arguments)

        elif isinstance(construct, ast.Argument):
            if self._isDebug:
                self._emitKeyword(construct.optionalTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)
            if self._isDebug and construct.default is not None and construct.default.isKeyword:
                self._emitKeyword(construct.default.valueTok, construct)

        elif isinstance(construct, ast.DictionaryMember):
            if self._isDebug:
                self._emitKeyword(construct.requiredTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)
            if self._isDebug and construct.default is not None and construct.default.isKeyword:
                self._emitKeyword(construct.default.valueTok, construct)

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
                    self._visitType(construct.keyType, construct, wrapType=False)
                    self._visitType(construct.valueType, construct, wrapType=False)

        elif isinstance(construct, ast.Interface):
            self._visitInterfaceContent(construct, construct)

        elif isinstance(construct, ast.Dictionary):
            if self._isDebug:
                self._emitKeyword(construct.partialTok, construct)
                self._emitKeyword(construct.dictionaryTok, construct)
            self._emitName(construct.nameTok, construct)
            self._visitInheritance(construct.inheritance, construct)
            for member in construct.members:
                self._visitConstruct(member)

        elif isinstance(construct, ast.Namespace):
            if self._isDebug:
                self._emitKeyword(construct.partialTok, construct)
                self._emitKeyword(construct.namespaceTok, construct)
            self._emitName(construct.nameTok, construct)
            for member in construct.members:
                self._visitConstruct(member)

        elif isinstance(construct, ast.Const):
            if self._isDebug:
                self._emitKeyword(construct.constTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)
            if self._isDebug and construct.valueIsKeyword:
                self._emitKeyword(construct.valueTok, construct)

        elif isinstance(construct, ast.Enum):
            if self._isDebug:
                self._emitKeyword(construct.enumTok, construct)
            self._emitName(construct.nameTok, construct)
            for valTok in construct.valueToks:
                self._emitEnumValue(valTok, construct)

        elif isinstance(construct, ast.Typedef):
            if self._isDebug:
                self._emitKeyword(construct.typedefTok, construct)
            self._visitType(construct.type, construct)
            self._emitName(construct.nameTok, construct)

        elif isinstance(construct, ast.Callback):
            if self._isDebug:
                self._emitKeyword(construct.callbackTok, construct)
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
            if self._isDebug:
                self._emitKeyword(construct.readonlyTok, construct)
            self._emitKeyword(construct.keywordTok, construct)
            self._visitType(construct.keyType, construct)
            self._visitType(construct.valueType, construct)

        elif isinstance(construct, ast.SetlikeMember):
            if self._isDebug:
                self._emitKeyword(construct.readonlyTok, construct)
            self._emitKeyword(construct.keywordTok, construct)
            self._visitType(construct.type, construct)

        elif isinstance(construct, ast.ImplementsStatement):
            self._emitTypeName(construct.nameTok, construct)
            if self._isDebug:
                self._emitKeyword(construct.keywordTok, construct)
            self._emitTypeName(construct.implementsTok, construct)

        elif isinstance(construct, ast.IncludesStatement):
            self._emitTypeName(construct.nameTok, construct)
            if self._isDebug:
                self._emitKeyword(construct.keywordTok, construct)
            self._emitTypeName(construct.includesTok, construct)

        if prevParent is not None:
            self._popWrapper(prevParent, self._ends[construct.endTok - 1])

    def _constructSpec(self, construct: ast.Construct) -> ElementSpecT:
        del construct
        return None

    def _typeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _primitiveTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _bufferTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _stringTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _objectTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _typeNameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _nameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _keywordSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None

    def _enumValueSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return None


class DebugIDLBuilder(IDLTreeBuilder):
    """Debugging builder that wraps every WebIDL AST construct, type, keyword, and name."""

    _isDebug = True

    def _constructSpec(self, construct: ast.Construct) -> ElementSpecT:
        return (f"construct-{construct.idlType}", {})

    def _typeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("type", {"for": construct.idlType, "idltype": text})

    def _primitiveTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("primitive", {"for": construct.idlType, "idltype": text})

    def _bufferTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("buffer", {"for": construct.idlType, "idltype": text})

    def _stringTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("string", {"for": construct.idlType, "idltype": text})

    def _objectTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("object", {"for": construct.idlType, "idltype": text})

    def _typeNameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text
        return ("type-name", {"idltype": construct.idlType})

    def _nameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text
        return ("name", {"idltype": construct.idlType})

    def _keywordSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text
        return ("keyword", {"idltype": construct.idlType})

    def _enumValueSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text
        return ("enum-value", {"for": construct.idlType})


class IDLBuilder(IDLTreeBuilder):
    errors: list[_BuilderError]

    def __init__(self) -> None:
        super().__init__()
        self.errors = []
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
        self._preResolvedRefs = doc.preResolvedRefs
        self._newIdlDfns = newIdlDfns
        self._updatedLocalDfns = updatedLocalDfns
        self._builtinCache = builtinCache
        try:
            self._runConstructs(container, constructs, symbolTable=None, ui=ui)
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

    def _emitDirectBuiltinLink(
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
        if self._canPreResolve and self._directDoc is not None and self._builtinCache is not None:
            ref = resolveWebIDLBuiltin(self._directDoc, text, linkType, self._builtinCache)
            if ref is not None and self._preResolvedRefs is not None:
                self._preResolvedRefs[child] = ref
        self._appendLeafElement(child, text, endChar)

    def _emitDirectLink(
        self,
        linkType: str,
        startChar: int,
        endChar: int,
        *,
        bsLt: str | None = None,
        bsLinkFor: str | None = None,
        extraAttrs: dict[str, str] | None = None,
        rareBs: dict[str, str] | None = None,
        preRef: Ref | None = None,
    ) -> None:
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        child = h.Element.newEmpty("a")
        if extraAttrs is not None:
            attrs = {"data-link-type": linkType}
            attrs.update(extraAttrs)
            child.attrs = attrs
        else:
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

    def _emitDirectIdl(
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
    ) -> None:
        # Direct emission replicates `dfns.classifyDfns()` (`bikeshed/dfns/main.py`) for IDL
        # definitions (ID generation, `<code>` wrapping, `data-export`/`data-noexport`, and
        # validation); keep changes to IDL dfn classification in sync between both places.
        doc = self._directDoc
        assert doc is not None
        forceDfn = bool(
            self._forcedInterfaces
            and idlType == "interface"
            and any(lt in self._forcedInterfaces for lt in linkingTexts),
        )
        ref: Ref | str | None = None
        matchedText = ""
        if not forceDfn:
            ref, matchedText = findLocalManualDfn(doc, idlType, linkingTexts, forList)

        if ref is not None and not isinstance(ref, str):
            dfn = ref.el
            assert dfn is not None
            assert self._updatedLocalDfns is not None
            mergeManualDfnLinkingTexts(dfn, linkingTexts, self._updatedLocalDfns)
            self._emitDirectLink(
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
                f"Dfn has extremely long text - did you forget the </dfn> tag?\n{h.outerHTML(el)}",
                el=el,
            )

        if effectiveForStr and idlType in config.typesNotUsingFor:
            m.die(
                f"'{idlType}' definitions don't use a 'for' attribute, but this one claims it's for '{effectiveForStr}' (perhaps inherited from an ancestor). This is probably a markup error.\n{h.outerHTML(el)}",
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
            if idlType in _IDL_FUNCTIONISH_TYPES:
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
        self._appendLeafElement(el, text, endChar)

    def _emitPrimitiveSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        if self._directDoc is not None:
            self._emitDirectBuiltinLink("interface", startChar, endChar)
        else:
            super()._emitPrimitiveSpan(startChar, endChar, construct)

    def _emitStringSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        if self._directDoc is not None:
            self._emitDirectBuiltinLink("interface", startChar, endChar)
        else:
            super()._emitStringSpan(startChar, endChar, construct)

    def _emitBufferSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        if self._directDoc is not None:
            self._emitDirectBuiltinLink("interface", startChar, endChar)
        else:
            super()._emitBufferSpan(startChar, endChar, construct)

    def _emitObjectSpan(self, startChar: int, endChar: int, construct: ast.Construct) -> None:
        if self._directDoc is not None:
            self._emitDirectBuiltinLink("interface", startChar, endChar)
        else:
            super()._emitObjectSpan(startChar, endChar, construct)

    def _emitKeyword(self, tokIdx: int, construct: ast.Construct) -> None:
        if self._directDoc is None:
            super()._emitKeyword(tokIdx, construct)
            return
        if tokIdx < 0:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if text == "stringifier":
            assert construct.parent is not None and construct.parent.fullName is not None
            parentName = construct.parent.fullName
            if construct.name is None:
                self._emitDirectLink(
                    "dfn",
                    startChar,
                    endChar,
                    bsLt="stringification behavior",
                    extraAttrs={"for": parentName},
                )
            else:
                self._emitDirectIdl(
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
            if construct.name == f"__{text}__":
                assert construct.parent is not None and construct.parent.fullName is not None
                self._emitDirectLink(
                    "method",
                    startChar,
                    endChar,
                    bsLt=t.cast(str, construct.normalName),
                    bsLinkFor=construct.parent.fullName,
                    rareBs={"bs-okay-to-fail": "", "bs-unwrap-on-link-fail": ""},
                )
            return
        builtinType = _BUILTIN_TYPES.get(text)
        if builtinType is not None:
            self._emitDirectBuiltinLink(builtinType, startChar, endChar, explicitWebidlSpec=True)

    def _emitTypeName(self, tokIdx: int, construct: ast.Construct) -> None:
        if self._directDoc is None:
            super()._emitTypeName(tokIdx, construct)
            return
        if tokIdx < 0:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if construct.idlType == "extended-attribute":
            if construct.name == "Exposed":
                return
            if construct.name == "PutForwards" and isinstance(construct.parent, ast.Attribute):
                typeName = construct.parent.type.unattributedNonNullText.strip()
                self._emitDirectLink("attribute", startChar, endChar, bsLinkFor=typeName)
                return
            if construct.name == "LegacyWindowAlias":
                self._emitDirectIdl("interface", [text], forList=[], forStr=None, startChar=startChar, endChar=endChar)
                return
        elif construct.idlType == "constructor":
            assert construct.parent is not None and construct.parent.name is not None
            methodName = construct.normalName
            assert methodName is not None
            parentName = construct.parent.name
            self._emitDirectIdl(
                "constructor",
                [methodName],
                forList=[parentName],
                forStr=parentName,
                startChar=startChar,
                endChar=endChar,
            )
            return
        self._emitDirectLink("idl-name", startChar, endChar)

    def _emitName(self, tokIdx: int, construct: ast.Construct) -> None:
        if self._directDoc is None:
            super()._emitName(tokIdx, construct)
            return
        if tokIdx < 0:
            return
        idlType = construct.idlType
        if idlType not in config.idlTypes:
            return
        text = self._texts[tokIdx]
        startChar = self._starts[tokIdx]
        endChar = self._ends[tokIdx]
        if idlType == "constructor":
            if text == "Constructor":
                return
            self._emitDirectLink("extended-attribute", startChar, endChar, bsLinkFor="")
            return
        if idlType == "argument" and construct.parent is not None and construct.parent.idlType == "constructor":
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
            self._emitDirectLink(idlType, startChar, endChar, bsLt=linkingTexts[0])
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

        self._emitDirectIdl(
            idlType,
            linkingTexts,
            forList=forList,
            forStr=forStr,
            startChar=startChar,
            endChar=endChar,
        )

    def _emitEnumValue(self, tokIdx: int, construct: ast.Construct) -> None:
        if self._directDoc is None:
            super()._emitEnumValue(tokIdx, construct)
            return
        text = self._texts[tokIdx]
        parentName = t.cast(str, construct.name)
        # Split on "|" to match the indirect `<idl bs-lt="...">` -> `data-lt` splitting in `classifyDfns`.
        linkingTexts = text.split("|") if "|" in text else [text]
        self._emitDirectIdl(
            "enum-value",
            linkingTexts,
            forList=[parentName],
            forStr=parentName,
            startChar=self._starts[tokIdx],
            endChar=self._ends[tokIdx],
        )

    def _primitiveTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return _SPEC_LINK_INTERFACE

    def _stringTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return _SPEC_LINK_INTERFACE

    def _bufferTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return _SPEC_LINK_INTERFACE

    def _objectTypeSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        del text, construct
        return _SPEC_LINK_INTERFACE

    def _typeNameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        # Fires for non-defining type names, such as arg types.
        # The names in [Exposed=Foo] are [Global] tokens, not interface names.
        # Since I don't track globals as a link target yet, don't link them at all.
        if construct.idlType == "extended-attribute" and construct.name == "Exposed":
            return None

        # The name in [PutForwards=foo] is an attribute of the same interface.
        if (
            construct.idlType == "extended-attribute"
            and construct.name == "PutForwards"
            and isinstance(construct.parent, ast.Attribute)
        ):
            # In [PutForwards=value] attribute DOMString foo
            # the "value" is a DOMString attr
            typeName = construct.parent.type.unattributedNonNullText.strip()
            return ("a", {"data-link-type": "attribute", "bs-link-for": typeName})

        # LegacyWindowAlias defines additional names for the construct,
        # so all the names should be forced <dfn>s, just like the interface name itself.
        if construct.idlType == "extended-attribute" and construct.name == "LegacyWindowAlias":
            return ("idl", {"bs-idl-type": "interface", "bs-lt": text})

        # The constructor name in [LegacyFactoryFunction], needs to actually be marked up
        # as the definition of the function.
        if construct.idlType == "constructor":
            assert construct.parent is not None and construct.parent.name is not None
            methodName = construct.normalName
            assert methodName is not None
            return ("idl", {"bs-idl-type": "constructor", "bs-idl-for": construct.parent.name, "bs-lt": methodName})

        return _SPEC_LINK_IDL_NAME

    def _keywordSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        # Fires on the various "keywords" of WebIDL -
        # words that are part of the WebIDL syntax,
        # rather than names exposed to JS.
        if text == "stringifier":
            assert construct.parent is not None and construct.parent.fullName is not None
            parentName = construct.parent.fullName
            if construct.name is None:
                # If no name was defined, you're required to define stringification behavior.
                return ("a", {"data-link-type": "dfn", "for": parentName, "bs-lt": "stringification behavior"})
            # Otherwise, you *can* point to/dfn stringification behavior if you want.
            return (
                "idl",
                {
                    "data-export": "",
                    "bs-idl-type": "dfn",
                    "bs-idl-for": parentName,
                    "bs-lt": "stringification behavior",
                    "id": f"{parentName}-stringification-behavior",
                },
            )
        if text in ("getter", "setter", "deleter") and construct.idlType == "method":
            # An unnamed special operation gets the pretend name __getter__ etc,
            # so the keyword stands in for the name.
            # Link it to the method dfn if the spec has one;
            # most specs don't define these, so fail silently otherwise.
            if construct.name == f"__{text}__":
                assert construct.parent is not None and construct.parent.fullName is not None
                return (
                    "a",
                    {
                        "data-link-type": "method",
                        "bs-link-for": construct.parent.fullName,
                        "bs-lt": t.cast(str, construct.normalName),
                        "bs-okay-to-fail": "",
                        "bs-unwrap-on-link-fail": "",
                    },
                )
            return None
        # The remaining built-in types that aren't covered by a more specific function.
        return _SPEC_BUILTIN_TYPES.get(text)

    def _nameSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        # Fires for defining names: method names, arg names, interface names, etc.
        idlType = construct.idlType
        if idlType not in config.idlTypes:
            return None

        if idlType == "constructor":
            # one of the constructor extended attr, now deprecated
            if text == "Constructor":
                parentName = construct.parent.name if construct.parent is not None else None
                tok = (
                    construct.attrTok
                    if isinstance(construct, ast.ExtendedAttribute) and construct.attrTok >= 0
                    else construct.startTok
                )
                self.errors.append(
                    _BuilderError(
                        f"The [Constructor] extended attribute (on {parentName}) is deprecated, please switch to a constructor() method.",
                        construct.stream.formatLineAt(tok),
                    ),
                )
                return None
            # Otherwise it's [LegacyNamedConstructor] / [LegacyFactoryFunction], which is allowed
            return _SPEC_LINK_EXT_ATTR

        if idlType == "argument" and construct.parent is not None and construct.parent.idlType == "constructor":
            # Don't mark up the arguments to [Constructor] either
            return None

        attrs: dict[str, str] = {}
        refType = "idl"

        if idlType == "method":
            assert isinstance(construct, ast.Operation)
            if construct.isConstructor:
                idlType = "constructor"
            linkingTexts = self._getMethodLinkingTexts(construct)
            idlTitle: str | None = "|".join(linkingTexts)
        elif idlType in config.functionishTypes:
            assert isinstance(construct, ast.Operation)
            idlTitle = "|".join(self._getMethodLinkingTexts(construct))
        else:
            idlTitle = construct.normalName
        assert idlTitle is not None

        if idlType in config.functionishTypes:
            pass
        elif idlType == "extended-attribute":
            refType = "link"
        elif idlType in ("interface", "namespace", "dictionary"):
            if isinstance(construct, (ast.Interface, ast.Namespace, ast.Dictionary)) and construct.partial:
                refType = "link"

        elementName = "a" if refType == "link" else "idl"

        if idlType in config.typesUsingFor and construct.parent is not None:
            if idlType == "argument" and construct.parent.idlType == "method":
                assert isinstance(construct.parent, ast.Operation)
                attrs["bs-idl-for"] = self._getMethodArgFor(construct.parent)
            else:
                parentName = construct.parent.fullName
                if parentName is not None:
                    attrs["bs-idl-for"] = parentName

        attrs["bs-lt"] = idlTitle
        if refType == "link":
            attrs["data-link-type"] = idlType
        else:
            attrs["bs-idl-type"] = idlType
        return (elementName, attrs)

    def _getMethodLinkingTexts(self, method: ast.Operation) -> list[str]:
        if self._cachedMethod is not method:
            self._cachedMethod = method
            self._cachedMethodTexts = self.methodLinkingTexts(method)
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

    def _getMethodArgFor(self, method: ast.Operation) -> str:
        return self._getMethodArgForAndList(method)[0]

    def _enumValueSpec(self, text: str, construct: ast.Construct) -> ElementSpecT:
        return ("idl", {"bs-idl-type": "enum-value", "bs-idl-for": t.cast(str, construct.name), "bs-lt": text})

    def methodLinkingTexts(self, method: ast.Operation) -> list[str]:
        """
        Given a method-ish Construct, finds all possible linking texts.
        The full linking text is "foo(bar, baz)"; beyond that, any optional
        or variadic arguments can be omitted.
        """
        args = method.arguments.arguments if method.arguments is not None else []
        methodName = t.cast(str, method.name)
        isCtor = method.isConstructor
        parentName = t.cast(str, method.parent.name) if isCtor and method.parent is not None else ""

        if not args:
            return [f"{parentName}()", "constructor()"] if isCtor else [f"{methodName}()"]

        # Valid WebIDL forbids required args after optional/variadic args (and anything after
        # variadic), so truncating at every prefix `args[:i]` from `optStart` produces all valid
        # call-arity variants, while the final full signature preserves the `...` variadic marker.
        optStart: int | None = None
        for i, arg in enumerate(args):
            if arg.optional or arg.variadic:
                optStart = i
                break

        fullArgStr = ", ".join(f"...{arg.name}" if arg.variadic else arg.name for arg in args if arg.name)
        fullName = f"{methodName}({fullArgStr})"
        if optStart is None:
            return [f"{parentName}({fullArgStr})", fullName] if isCtor else [fullName]

        texts: list[str] = []
        prefixes = [methodName, parentName] if isCtor else [methodName]
        for i in range(optStart, len(args)):
            argText = ", ".join(arg.name for arg in args[:i])
            for prefix in prefixes:
                texts.append(f"{prefix}({argText})")

        texts.append(fullName)
        if isCtor:
            texts.append(f"{parentName}({fullArgStr})")
        texts.reverse()
        return texts
