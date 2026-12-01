from __future__ import annotations

import contextlib
import dataclasses
import re

from .. import config, h, t
from .. import messages as m
from . import ast
from .tokenizer import TokenStream

if t.TYPE_CHECKING:
    from .parser import IDLParser

    ElementSpecT = tuple[str, dict[str, str]] | None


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


@dataclasses.dataclass
class IDLUI:
    lineStart: int | None
    parseContext: str | None = None
    buffered: bool = False
    messages: list[tuple[bool, m.MessageOptions]] = dataclasses.field(default_factory=list)

    @staticmethod
    def fromEl(el: t.ElementT, *, buffered: bool = False) -> IDLUI:
        lineNum = h.parseLineNumber(el)
        if lineNum is not None:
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
            self.messages.append((True, opts))
        else:
            opts.die()

    def warn(self, msg: str) -> None:
        opts = self.formatMessage(msg)
        if self.buffered:
            self.messages.append((True, opts))
        else:
            opts.die()

    def note(self, detail: str, lineNum: int | None = None) -> None:
        if lineNum is not None:
            opts = m.MessageOptions(detail, lineNum=self.formatLineNum(lineNum))
        else:
            opts = self.formatMessage(detail)
        if self.buffered:
            self.messages.append((False, opts))
        else:
            opts.warn()

    def flush(self) -> None:
        for isError, opts in self.messages:
            if isError:
                opts.die()
            else:
                opts.warn()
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
        self._curLineStr = str(self._lineBase + 1) if self._lineBase is not None else None

    def buildIntoConstructs(
        self,
        container: t.ElementT,
        constructs: t.Sequence[ast.Construct],
        *,
        symbolTable: dict[str, ast.Construct] | None = None,
        ui: IDLUI | None = None,
    ) -> None:
        container.clearContents()
        self._parentEl = container
        self._strippingLeading = True
        self._symbolTable = symbolTable
        self._ui = ui
        self._lineBase = ui.lineStart if ui is not None else None
        self._parseContext = ui.parseContext if ui is not None else None
        self.idlElements = []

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

    def buildNodes(self, widl: IDLParser) -> list[t.NodeT]:
        return self.buildNodesFromConstructs(widl.constructs, symbolTable=widl.symbolTable)

    def buildNodesFromConstructs(
        self,
        constructs: t.Sequence[ast.Construct],
        *,
        symbolTable: dict[str, ast.Construct] | None = None,
        ui: IDLUI | None = None,
    ) -> list[t.NodeT]:
        container = h.Element("div")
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
        assert self._parentEl is not None
        self._parentEl.appendText(text)

    def _emitLeafSpan(self, spec: ElementSpecT, startChar: int, endChar: int) -> None:
        if spec is None:
            return
        self._emitRawSlice(startChar)
        self._strippingLeading = False
        assert self._parentEl is not None
        tag, attrs = spec
        child = h.Element(tag, attrs)
        child.lineNumber = self._curLineStr
        child.parseContext = self._parseContext
        text = self._raw[startChar:endChar]
        if text:
            child.appendText(text)
        self._parentEl.appendElement(child)
        if tag == "idl":
            self.idlElements.append(child)
        self._cursor = endChar
        self._advanceLines(text)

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

    def _emitTokenLeaf(self, spec: ElementSpecT, tokIdx: int) -> None:
        if spec is None:
            return
        self._emitLeafSpan(spec, self._starts[tokIdx], self._ends[tokIdx])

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
        args = argList.arguments
        if not args:
            return
        for index, argument in enumerate(args):
            if argument.required:
                for typeName in argument.type.typeNames:
                    sym = self._symbolTable.get(typeName)
                    if (
                        isinstance(sym, ast.Dictionary)
                        and not sym.hasRequiredMembers(self._symbolTable)
                        and not any(arg2.required for arg2 in args[index + 1 :])
                    ):
                        lineOffset = (
                            argList.stream.lineAt(argList.closeParenTok)
                            if argList.closeParenTok >= 0
                            else argList.stream.lineAfter(argList.endTok - 1)
                        )
                        lineNum = self._ui.formatLineNum(lineOffset) if self._ui is not None else None
                        m.die(
                            f'Dictionary argument "{argument.name}" without required members must be marked optional',
                            lineNum=lineNum,
                        )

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
                self._emitLeafSpan(self._primitiveTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)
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
                self._emitLeafSpan(self._stringTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)
            else:
                prevStr = self._pushWrapper(self._stringTypeSpec(self._raw[startChar:endChar], construct), startChar)
                self._emitKeyword(idlType.innerStartTok, construct)
                self._popWrapper(prevStr, endChar)
        elif kind == ast.TYPE_BUFFER:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitLeafSpan(self._bufferTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)
            else:
                prevBuf = self._pushWrapper(self._bufferTypeSpec(self._raw[startChar:endChar], construct), startChar)
                self._emitKeyword(idlType.innerStartTok, construct)
                self._popWrapper(prevBuf, endChar)
        elif kind == ast.TYPE_OBJECT:
            startChar = self._starts[idlType.innerStartTok]
            endChar = self._ends[idlType.baseEndTok - 1]
            if not self._isDebug:
                self._emitLeafSpan(self._objectTypeSpec(self._raw[startChar:endChar], construct), startChar, endChar)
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
                self._emitLeafSpan(self._stringTypeSpec(self._raw[keyStart:keyEnd], construct), keyStart, keyEnd)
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
        for member in iface.members:
            if member.idlType != "constructor":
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
    errors: list[tuple[str, str | None]]

    def __init__(self) -> None:
        super().__init__()
        self.errors = []
        self._cachedMethod: ast.Operation | None = None
        self._cachedMethodTexts: list[str] = []
        self._cachedMethodFor: str | None = None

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
        if construct.idlType == "extended-attribute" and construct.name == "PutForwards":
            # In [PutForwards=value] attribute DOMString foo
            # the "value" is a DOMString attr
            assert isinstance(construct.parent, ast.Attribute)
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
                    (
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

        if idlType in config.typesUsingFor:
            assert construct.parent is not None
            if idlType == "argument" and construct.parent.idlType == "method":
                assert isinstance(construct.parent, ast.Operation)
                attrs["bs-idl-for"] = self._getMethodArgFor(construct.parent)
            else:
                parentName = construct.parent.fullName
                assert parentName is not None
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
        return self._cachedMethodTexts

    def _getMethodArgFor(self, method: ast.Operation) -> str:
        if self._cachedMethod is method and self._cachedMethodFor is not None:
            return self._cachedMethodFor
        linkingTexts = self._getMethodLinkingTexts(method)
        assert method.parent is not None
        interfaceName = method.parent.name
        result = ", ".join(f"{interfaceName}/{meth}" for meth in linkingTexts)
        self._cachedMethodFor = result
        return result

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
        isCtor = methodName == "constructor"
        parentName = t.cast(str, method.parent.name) if isCtor and method.parent is not None else ""

        if not args:
            return [f"{parentName}()", "constructor()"] if isCtor else [f"{methodName}()"]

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
