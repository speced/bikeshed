from __future__ import annotations

import dataclasses

from .. import h, t
from .. import messages as m
from . import ast
from .tokenizer import NO_TOK


class _BufferedMessage(t.NamedTuple):
    isError: bool
    opts: m.MessageOptions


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
                        if argList.closeParenTok != NO_TOK
                        else argList.stream.lineAfter(argList.endTok - 1)
                    )
                    lineNum = ui.formatLineNum(lineOffset) if ui is not None else None
                    m.die(
                        f'Dictionary argument "{argument.name}" without required members must be marked optional',
                        lineNum=lineNum,
                    )
                    break


def checkTypedefRecursion(
    typedef: ast.Typedef,
    symbolTable: dict[str, ast.Construct],
) -> None:
    """Validate that a `typedef` does not refer to itself, directly or indirectly."""
    rootName = typedef.name
    if not rootName:
        return

    visited: set[str] = set()

    def findCycle(idlType: ast.IdlType, path: list[str]) -> list[str] | None:
        for refName in idlType.iterReferencedTypeNames():
            if refName == rootName:
                return [*path, rootName]
            if refName in visited:
                continue
            visited.add(refName)
            sym = symbolTable.get(refName)
            if isinstance(sym, ast.Typedef):
                cycle = findCycle(sym.type, [*path, refName])
                if cycle is not None:
                    return cycle
        return None

    cycle = findCycle(typedef.type, [rootName])
    if cycle is not None:
        if len(cycle) == 2:
            msg = f"Typedef '{rootName}' cannot refer to itself."
        else:
            msg = f"Typedef '{rootName}' cannot refer to itself (cycle: {' -> '.join(cycle)})."
        m.die(msg, lineNum=typedef.nameLineNum)


def _containsSequenceType(
    idlType: ast.IdlType,
    symbolTable: dict[str, ast.Construct],
    _seenTypedefs: set[str] | None = None,
) -> bool:
    """Return True if `idlType` is a `sequence<T>` or a union containing one (unwrapping `typedef`s)."""
    if idlType.kind == ast.TYPE_SEQUENCE:
        return idlType.name == "sequence"
    if idlType.kind == ast.TYPE_UNION and idlType.unionMembers is not None:
        return any(_containsSequenceType(member, symbolTable, _seenTypedefs) for member in idlType.unionMembers)
    if idlType.kind == ast.TYPE_NAMED and idlType.name is not None:
        sym = symbolTable.get(idlType.name)
        if isinstance(sym, ast.Typedef):
            seen = _seenTypedefs if _seenTypedefs is not None else set()
            if idlType.name not in seen:
                seen.add(idlType.name)
                return _containsSequenceType(sym.type, symbolTable, seen)
    return False


def checkSequenceMemberType(
    construct: ast.Attribute | ast.Const,
    symbolTable: dict[str, ast.Construct],
) -> None:
    """Validate that a `sequence<T>` type is not used as the type of an attribute or constant."""
    if not _containsSequenceType(construct.type, symbolTable):
        return
    if isinstance(construct, ast.Attribute):
        m.die(
            f"Attribute '{construct.name}' cannot have a sequence type (use FrozenArray<...> or ObservableArray<...> instead).",
            lineNum=construct.nameLineNum,
        )
    else:
        m.die(
            f"Constant '{construct.name}' cannot have a sequence type.",
            lineNum=construct.nameLineNum,
        )


def validateIDLConstructs(
    constructs: t.Sequence[ast.Construct],
    *,
    symbolTable: dict[str, ast.Construct],
    ui: IDLUI | None,
) -> None:
    """
    Run semantic WebIDL validations (`[Constructor]` deprecation, required-dictionary-argument checks,
    recursive `typedef` checks, and `sequence<T>` attribute/constant checks) directly on parsed constructs
    with exact line numbers, without building DOM.
    """

    def checkExtAttrs(extAttrs: ast.ExtendedAttributeList | None) -> None:
        if extAttrs is None:
            return
        for ea in extAttrs.attributes:
            if ea.idlType == "constructor" and ea.attribute == "Constructor":
                parentName = ea.parent.name if ea.parent is not None else None
                tok = ea.attrTok if ea.attrTok != NO_TOK else ea.startTok
                lineNum = ea.stream.formatLineAt(tok)
                m.die(
                    f"The [Constructor] extended attribute (on {parentName}) is deprecated, please switch to a constructor() method.",
                    lineNum=lineNum,
                )
            elif ea.arguments is not None and ea.arguments.arguments:
                checkDictionaryArguments(ea.arguments, symbolTable, ui)

    def walkConstruct(construct: ast.Construct) -> None:
        checkExtAttrs(construct.extendedAttributes)
        if isinstance(construct, ast.Typedef):
            checkTypedefRecursion(construct, symbolTable)
        elif isinstance(construct, (ast.Attribute, ast.Const)):
            checkSequenceMemberType(construct, symbolTable)
        elif isinstance(construct, ast.Interface):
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
        return IDLUI(
            lineStart=h.contentLineOffset(el),
            parseContext=el.get("bs-parse-context", None),
            buffered=buffered,
        )

    def formatLineNum(self, localNum: int) -> str:
        ret = str((self.lineStart or 0) + localNum)
        if self.parseContext:
            ret += f" of {self.parseContext}"
        return ret

    def error(self, detail: str, lineNum: int | None = None) -> None:
        opts = m.MessageOptions(detail, lineNum=self.formatLineNum(lineNum) if lineNum is not None else None)
        if self.buffered:
            self.messages.append(_BufferedMessage(True, opts))
        else:
            opts.die()

    def note(self, detail: str, lineNum: int | None = None) -> None:
        opts = m.MessageOptions(detail, lineNum=self.formatLineNum(lineNum) if lineNum is not None else None)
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

    def note(self, detail: str, lineNum: int | None = None) -> None:
        pass

    def formatLineNum(self, localNum: int) -> str | None:
        del localNum
        return None
