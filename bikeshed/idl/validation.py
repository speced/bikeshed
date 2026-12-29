from __future__ import annotations

import dataclasses
from collections import defaultdict

from .. import h, t
from .. import messages as m
from . import ast
from .tokenizer import BUFFER_TYPES, NO_TOK, STRING_TYPES

if t.TYPE_CHECKING:
    type _Tri = bool | None
    type _Optionality = t.Literal["required", "optional", "variadic"]
    type _OverloadKind = t.Literal["regular", "static", "constructor", "factory"]
    type _Callable = ast.Operation | ast.ExtendedAttribute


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
) -> bool:
    """Validate that a `typedef` does not refer to itself, directly or indirectly. Returns True if cyclic."""
    rootName = typedef.name
    if not rootName:
        return False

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
        return True
    return False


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
    recursive `typedef` checks, `sequence<T>` attribute/constant checks, and union / nullable-union
    type checks) directly on parsed constructs with exact line numbers, without building DOM.
    """
    ancestorCache: dict[str, tuple[set[str], bool]] = {}

    def checkArgList(argList: ast.ArgumentList | None) -> None:
        if argList is None or not argList.arguments:
            return
        checkDictionaryArguments(argList, symbolTable, ui)
        for arg in argList.arguments:
            _checkUnionType(arg.type, symbolTable, ancestorCache)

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
            else:
                checkArgList(ea.arguments)
            _checkUnionType(ea.keyType, symbolTable, ancestorCache)
            _checkUnionType(ea.valueType, symbolTable, ancestorCache)

    def walkConstruct(construct: ast.Construct) -> None:
        checkExtAttrs(construct.extendedAttributes)
        if isinstance(construct, ast.Typedef):
            if not checkTypedefRecursion(construct, symbolTable):
                _checkUnionType(construct.type, symbolTable, ancestorCache)
        elif isinstance(construct, (ast.Attribute, ast.Const)):
            checkSequenceMemberType(construct, symbolTable)
            _checkUnionType(construct.type, symbolTable, ancestorCache)
        elif isinstance(construct, (ast.DictionaryMember, ast.SetlikeMember)):
            _checkUnionType(construct.type, symbolTable, ancestorCache)
        elif isinstance(construct, ast.MaplikeMember):
            _checkUnionType(construct.keyType, symbolTable, ancestorCache)
            _checkUnionType(construct.valueType, symbolTable, ancestorCache)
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
            else:
                _checkUnionType(construct.returnType, symbolTable, ancestorCache)
                checkArgList(construct.arguments)
        elif isinstance(construct, (ast.Dictionary, ast.Namespace)):
            for member in construct.members:
                walkConstruct(member)
        elif isinstance(construct, ast.Operation):
            _checkUnionType(construct.returnType, symbolTable, ancestorCache)
            checkArgList(construct.arguments)
        elif isinstance(construct, ast.IterableMember):
            _checkUnionType(construct.type, symbolTable, ancestorCache)
            _checkUnionType(construct.keyType, symbolTable, ancestorCache)
            _checkUnionType(construct.valueType, symbolTable, ancestorCache)
            checkArgList(construct.arguments)

    for construct in constructs:
        walkConstruct(construct)


# ---------------------------------------------------------------------------
# WebIDL overloading validation (https://webidl.spec.whatwg.org/#idl-overloading)
# ---------------------------------------------------------------------------
#
# Uses three-valued logic (`True` / `False` / `None` for unknown) over the local
# AST, `symbolTable`, and WebIDL's built-in types/common definitions so that
# unresolved cross-spec references never cause false positives.

_NUMERIC_TYPES: frozenset[str] = frozenset(
    (
        "byte",
        "octet",
        "short",
        "unsigned short",
        "long",
        "unsigned long",
        "long long",
        "unsigned long long",
        "float",
        "unrestricted float",
        "double",
        "unrestricted double",
    ),
)
# `tokenizer.BUFFER_TYPES` omits `BigInt64Array`, `BigUint64Array`, and `SharedArrayBuffer`.
_BUFFER_VIEW_TYPES: frozenset[str] = (BUFFER_TYPES - {"ArrayBuffer"}) | {"BigInt64Array", "BigUint64Array"}
_BUFFER_SOURCE_TYPES: frozenset[str] = _BUFFER_VIEW_TYPES | {"ArrayBuffer", "SharedArrayBuffer"}

# Extended attributes applicable to types (https://webidl.spec.whatwg.org/#idl-annotated-types).
_TYPE_EXT_ATTRS: frozenset[str] = frozenset(
    ("AllowResizable", "AllowShared", "Clamp", "EnforceRange", "LegacyNullToEmptyString"),
)

# Types absent from #distinguishable-table; not distinguishable from any type (even unknown ones).
_NON_DISTINGUISHABLE_KINDS: frozenset[str] = frozenset(("any", "promise", "observable-array"))

_KIND_TO_CATEGORY: dict[str, str] = {
    "undefined": "undefined",
    "boolean": "boolean",
    "numeric": "numeric",
    "bigint": "bigint",
    "string": "string",
    "object": "object",
    "symbol": "symbol",
    "buffer": "interface-like",
    "interface": "interface-like",
    "callback-fn": "callback-fn",
    "callback-iface": "dictionary-like",
    "dictionary": "dictionary-like",
    "record": "dictionary-like",
    "async-sequence": "async-sequence",
    "sequence-like": "sequence-like",
}

# Off-diagonal blank cells in WebIDL's #distinguishable-table.
# All diagonal cells are also blank except `interface-like` (note a).
# `numeric` x `bigint` (note b) is distinguishable in the table and restricted separately below.
# `callback-fn` x `dictionary-like` (note c) depends on `[LegacyTreatNonObjectAsNull]`.
# `string` x `async-sequence` (note d) is distinguishable.
_INDISTINGUISHABLE_CATEGORY_PAIRS: frozenset[frozenset[str]] = frozenset(
    (
        frozenset(("undefined", "dictionary-like")),
        frozenset(("object", "interface-like")),
        frozenset(("object", "callback-fn")),
        frozenset(("object", "dictionary-like")),
        frozenset(("object", "async-sequence")),
        frozenset(("object", "sequence-like")),
        frozenset(("async-sequence", "sequence-like")),
    ),
)
_CALLBACK_DICT_PAIR: frozenset[str] = frozenset(("callback-fn", "dictionary-like"))


@dataclasses.dataclass(frozen=True, slots=True)
class _ResolvedType:
    kind: str
    name: str = ""
    nullable: bool = False
    extAttrs: frozenset[str] = frozenset()
    key: str = ""
    inner: _ResolvedType | None = None
    members: tuple[_ResolvedType, ...] = ()
    treatNonObjectAsNull: bool = False


_UNKNOWN = _ResolvedType("unknown")
_ALLOW_SHARED = frozenset(("AllowShared",))
_ARRAY_BUFFER_VIEW_MEMBERS = tuple(_ResolvedType("buffer", name) for name in sorted(_BUFFER_VIEW_TYPES))

# Common definitions from https://webidl.spec.whatwg.org/#common (used unless shadowed locally).
_BUILTIN_COMMON_TYPES: dict[str, _ResolvedType] = {
    "ArrayBufferView": _ResolvedType("union", members=_ARRAY_BUFFER_VIEW_MEMBERS),
    "BufferSource": _ResolvedType(
        "union",
        members=(_ResolvedType("buffer", "ArrayBuffer"), *_ARRAY_BUFFER_VIEW_MEMBERS),
    ),
    "AllowSharedBufferSource": _ResolvedType(
        "union",
        members=(
            _ResolvedType("buffer", "ArrayBuffer"),
            _ResolvedType("buffer", "SharedArrayBuffer"),
            *(_ResolvedType("buffer", name, extAttrs=_ALLOW_SHARED) for name in sorted(_BUFFER_VIEW_TYPES)),
        ),
    ),
    "DOMException": _ResolvedType("interface", "DOMException"),
    "Function": _ResolvedType("callback-fn", "Function"),
    "VoidFunction": _ResolvedType("callback-fn", "VoidFunction"),
}


class _OverloadItem(t.NamedTuple):
    callable: _Callable
    types: list[_ResolvedType]
    labels: list[str]
    opts: list[_Optionality]


def _triAnd(a: _Tri, b: _Tri) -> _Tri:
    if a is False or b is False:
        return False
    if a is True and b is True:
        return True
    return None


def _triOr(a: _Tri, b: _Tri) -> _Tri:
    if a is True or b is True:
        return True
    if a is False and b is False:
        return False
    return None


def _extractTypeExtAttrs(extAttrs: ast.ExtendedAttributeList | None) -> frozenset[str]:
    if extAttrs is None:
        return frozenset()
    return frozenset(ea.name for ea in extAttrs.attributes if ea.name in _TYPE_EXT_ATTRS)


def _applyTypeModifiers(rt: _ResolvedType, *, nullable: bool, extAttrs: frozenset[str]) -> _ResolvedType:
    if not nullable and not extAttrs:
        return rt
    if rt.kind == "union":
        members = (
            tuple(_applyTypeModifiers(mem, nullable=False, extAttrs=extAttrs) for mem in rt.members)
            if extAttrs
            else rt.members
        )
        return _ResolvedType("union", nullable=rt.nullable or nullable, members=members)
    return dataclasses.replace(rt, nullable=rt.nullable or nullable, extAttrs=rt.extAttrs | extAttrs)


def _resolveNamedType(
    name: str,
    symbolTable: dict[str, ast.Construct],
    *,
    nullable: bool,
    extAttrs: frozenset[str],
    seenTypedefs: frozenset[str],
) -> _ResolvedType:
    sym = symbolTable.get(name)
    if sym is not None:
        if isinstance(sym, ast.Typedef):
            if name in seenTypedefs:
                return _UNKNOWN
            resolved = _resolveType(
                sym.type,
                symbolTable,
                extraExtAttrs=extAttrs,
                seenTypedefs=seenTypedefs | {name},
            )
            return _applyTypeModifiers(resolved, nullable=nullable, extAttrs=frozenset())
        if isinstance(sym, ast.Interface):
            if sym.isMixin:
                return _UNKNOWN
            return _ResolvedType("interface", name, nullable=nullable, extAttrs=extAttrs)
        if isinstance(sym, ast.Dictionary):
            return _ResolvedType("dictionary", name, nullable=nullable, extAttrs=extAttrs)
        if isinstance(sym, ast.Enum):
            return _ResolvedType("string", name, nullable=nullable, extAttrs=extAttrs)
        if isinstance(sym, ast.Callback):
            if sym.interface is not None:
                return _ResolvedType("callback-iface", name, nullable=nullable, extAttrs=extAttrs)
            treatNull = sym.extendedAttributes is not None and any(
                ea.name == "LegacyTreatNonObjectAsNull" for ea in sym.extendedAttributes.attributes
            )
            return _ResolvedType(
                "callback-fn",
                name,
                nullable=nullable,
                extAttrs=extAttrs,
                treatNonObjectAsNull=treatNull,
            )
        return _UNKNOWN

    if name == "symbol":
        return _ResolvedType("symbol", "symbol", nullable=nullable, extAttrs=extAttrs)
    if name in _BUFFER_SOURCE_TYPES:
        return _ResolvedType("buffer", name, nullable=nullable, extAttrs=extAttrs)
    builtin = _BUILTIN_COMMON_TYPES.get(name)
    if builtin is not None:
        return _applyTypeModifiers(builtin, nullable=nullable, extAttrs=extAttrs)
    return _ResolvedType("unknown", name, nullable=nullable, extAttrs=extAttrs)


def _resolveType(
    idlType: ast.IdlType,
    symbolTable: dict[str, ast.Construct],
    *,
    extraExtAttrs: frozenset[str] = frozenset(),
    seenTypedefs: frozenset[str] = frozenset(),
) -> _ResolvedType:
    nullable = False
    if idlType.endTok > idlType.baseEndTok:
        if idlType.stream.texts[idlType.baseEndTok : idlType.endTok] != ["?"]:
            # Legacy array suffix (e.g. `long[]`) or malformed suffix; stay conservative.
            return _UNKNOWN
        nullable = True

    extAttrs = extraExtAttrs | _extractTypeExtAttrs(idlType.extAttrs)
    kind = idlType.kind

    if kind == ast.TYPE_PRIMITIVE:
        prim = " ".join(idlType.stream.texts[idlType.innerStartTok : idlType.baseEndTok])
        if prim in ("undefined", "boolean", "bigint"):
            return _ResolvedType(prim, prim, nullable=nullable, extAttrs=extAttrs)
        if prim in _NUMERIC_TYPES:
            return _ResolvedType("numeric", prim, nullable=nullable, extAttrs=extAttrs)
        return _UNKNOWN
    if kind == ast.TYPE_STRING:
        return _ResolvedType("string", idlType.name or "", nullable=nullable, extAttrs=extAttrs)
    if kind == ast.TYPE_BUFFER:
        return _ResolvedType("buffer", idlType.name or "", nullable=nullable, extAttrs=extAttrs)
    if kind == ast.TYPE_OBJECT:
        if idlType.name == "object":
            return _ResolvedType("object", "object", nullable=nullable, extAttrs=extAttrs)
        return _ResolvedType("unknown", idlType.name or "", nullable=nullable, extAttrs=extAttrs)
    if kind == ast.TYPE_ANY:
        return _ResolvedType("any", "any", nullable=nullable, extAttrs=extAttrs)
    if kind == ast.TYPE_NAMED:
        if not idlType.name:
            return _UNKNOWN
        return _resolveNamedType(
            idlType.name,
            symbolTable,
            nullable=nullable,
            extAttrs=extAttrs,
            seenTypedefs=seenTypedefs,
        )
    if kind == ast.TYPE_SEQUENCE:
        inner = (
            _resolveType(idlType.innerType, symbolTable, seenTypedefs=seenTypedefs)
            if idlType.innerType is not None
            else _UNKNOWN
        )
        if idlType.name in ("sequence", "FrozenArray"):
            return _ResolvedType("sequence-like", idlType.name, nullable=nullable, extAttrs=extAttrs, inner=inner)
        if idlType.name == "async_sequence":
            return _ResolvedType("async-sequence", "async_sequence", nullable=nullable, extAttrs=extAttrs, inner=inner)
        if idlType.name == "ObservableArray":
            return _ResolvedType(
                "observable-array",
                "ObservableArray",
                nullable=nullable,
                extAttrs=extAttrs,
                inner=inner,
            )
        return _UNKNOWN
    if kind == ast.TYPE_RECORD:
        key = idlType.stream.texts[idlType.keyTok] if idlType.keyTok != NO_TOK else ""
        inner = (
            _resolveType(idlType.innerType, symbolTable, seenTypedefs=seenTypedefs)
            if idlType.innerType is not None
            else _UNKNOWN
        )
        return _ResolvedType("record", "record", nullable=nullable, extAttrs=extAttrs, key=key, inner=inner)
    if kind == ast.TYPE_PROMISE:
        inner = (
            _resolveType(idlType.innerType, symbolTable, seenTypedefs=seenTypedefs)
            if idlType.innerType is not None
            else _UNKNOWN
        )
        return _ResolvedType("promise", "Promise", nullable=nullable, extAttrs=extAttrs, inner=inner)
    if kind == ast.TYPE_UNION:
        if not idlType.unionMembers:
            return _UNKNOWN
        members = tuple(
            _resolveType(mem, symbolTable, extraExtAttrs=extAttrs, seenTypedefs=seenTypedefs)
            for mem in idlType.unionMembers
        )
        return _ResolvedType("union", nullable=nullable, members=members)
    return _UNKNOWN


def _resolveArgType(arg: ast.Argument, symbolTable: dict[str, ast.Construct]) -> _ResolvedType:
    # Per #idl-annotated-types, type-applicable extended attributes on a non-optional
    # argument's `Argument` production belong to the argument's type.
    argExtAttrs = frozenset() if arg.optional else _extractTypeExtAttrs(arg.extendedAttributes)
    return _resolveType(arg.type, symbolTable, extraExtAttrs=argExtAttrs)


def _formatArgType(arg: ast.Argument) -> str:
    text = " ".join(str(arg.type).split())
    if not arg.optional and arg.extendedAttributes is not None:
        names = [ea.name for ea in arg.extendedAttributes.attributes if ea.name in _TYPE_EXT_ATTRS]
        if names:
            return f"[{', '.join(names)}] {text}"
    return text


def _includesNullable(rt: _ResolvedType) -> _Tri:
    if rt.nullable:
        return True
    if rt.kind == "unknown":
        return None
    if rt.kind == "union":
        res: _Tri = False
        for mem in rt.members:
            res = _triOr(res, _includesNullable(mem))
            if res is True:
                return True
        return res
    return False


def _includesDictionary(rt: _ResolvedType) -> _Tri:
    if rt.kind == "dictionary":
        return True
    if rt.kind == "unknown":
        return None
    if rt.kind == "union":
        res: _Tri = False
        for mem in rt.members:
            res = _triOr(res, _includesDictionary(mem))
            if res is True:
                return True
        return res
    return False


def _isPromiseReturn(rt: _ResolvedType) -> _Tri:
    if rt.kind == "promise":
        return True
    if rt.kind == "unknown":
        return False if rt.name == "void" else None
    return False


def _containsUnknown(rt: _ResolvedType, *, anonymousOnly: bool = False) -> bool:
    if rt.kind == "unknown":
        return not rt.name if anonymousOnly else True
    if rt.kind == "record" and rt.key not in STRING_TYPES:
        return not rt.key if anonymousOnly else True
    if rt.inner is not None:
        return _containsUnknown(rt.inner, anonymousOnly=anonymousOnly)
    if rt.kind == "union":
        return any(_containsUnknown(mem, anonymousOnly=anonymousOnly) for mem in rt.members)
    return False


def _flattenUnionLeaves(rt: _ResolvedType, out: set[_ResolvedType]) -> None:
    if rt.kind == "union":
        for mem in rt.members:
            _flattenUnionLeaves(mem, out)
    else:
        out.add(dataclasses.replace(rt, nullable=False) if rt.nullable else rt)


def _sameType(a: _ResolvedType, b: _ResolvedType) -> _Tri:
    """Return whether `a` and `b` are the same IDL type (`None` if unknown due to foreign types)."""
    if a == b:
        return None if _containsUnknown(a, anonymousOnly=True) else True
    if a.kind == "unknown" or b.kind == "unknown":
        if (a.kind == "unknown" and not a.name) or (b.kind == "unknown" and not b.name):
            return None
        if a.kind == "unknown" and b.kind == "unknown":
            if a.name == b.name and a.nullable != b.nullable:
                return False
            return None
        unk, known = (a, b) if a.kind == "unknown" else (b, a)
        if unk.nullable and _includesNullable(known) is False:
            return False
        return None
    if a.kind != b.kind:
        return False
    if a.kind == "union":
        nullA = _includesNullable(a)
        nullB = _includesNullable(b)
        if (nullA is True and nullB is False) or (nullA is False and nullB is True):
            return False
        flatA: set[_ResolvedType] = set()
        flatB: set[_ResolvedType] = set()
        _flattenUnionLeaves(a, flatA)
        _flattenUnionLeaves(b, flatB)
        if _containsUnknown(a) or _containsUnknown(b):
            if flatA == flatB and nullA == nullB and not _containsUnknown(a, anonymousOnly=True):
                return True
            return None
        return flatA == flatB
    if a.name != b.name or a.nullable != b.nullable or a.extAttrs != b.extAttrs:
        return False
    res: _Tri = True
    if a.kind == "record" and a.key != b.key:
        if a.key in STRING_TYPES and b.key in STRING_TYPES:
            return False
        res = None
    if a.inner is not None and b.inner is not None:
        return _triAnd(res, _sameType(a.inner, b.inner))
    return res


def _interfaceAncestors(
    name: str,
    symbolTable: dict[str, ast.Construct],
    cache: dict[str, tuple[set[str], bool]],
) -> tuple[set[str], bool]:
    """Return `(knownAncestors, complete)` for interface `name` (including `name` itself)."""
    cached = cache.get(name)
    if cached is not None:
        return cached
    ancestors = {name}
    cur = name
    complete = False
    while True:
        sym = symbolTable.get(cur)
        if sym is None:
            complete = cur == "DOMException"
            break
        if not isinstance(sym, ast.Interface) or sym.isMixin or sym.partial:
            break
        if sym.inheritance is None:
            complete = True
            break
        if sym.inheritance.extraBaseToks:
            break
        base = sym.inheritance.base
        if base in ancestors:
            break
        ancestors.add(base)
        cur = base
    result = (ancestors, complete)
    cache[name] = result
    return result


def _interfacesDisjoint(
    a: str,
    b: str,
    symbolTable: dict[str, ast.Construct],
    cache: dict[str, tuple[set[str], bool]],
) -> _Tri:
    if a == b:
        return False
    ancA, completeA = _interfaceAncestors(a, symbolTable, cache)
    ancB, completeB = _interfaceAncestors(b, symbolTable, cache)
    if b in ancA or a in ancB:
        return False
    if completeA and completeB:
        return True
    return None


def _distinguishableInner(
    a: _ResolvedType,
    b: _ResolvedType,
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> _Tri:
    if a.kind == "union" and b.kind == "union":
        res: _Tri = True
        for ma in a.members:
            for mb in b.members:
                res = _triAnd(res, _distinguishable(ma, mb, symbolTable, ancestorCache))
                if res is False:
                    return False
        return res
    if a.kind == "union":
        res = True
        for ma in a.members:
            res = _triAnd(res, _distinguishable(ma, b, symbolTable, ancestorCache))
            if res is False:
                return False
        return res
    if b.kind == "union":
        res = True
        for mb in b.members:
            res = _triAnd(res, _distinguishable(a, mb, symbolTable, ancestorCache))
            if res is False:
                return False
        return res

    if a.kind in _NON_DISTINGUISHABLE_KINDS or b.kind in _NON_DISTINGUISHABLE_KINDS:
        return False
    if a.kind == "unknown" or b.kind == "unknown":
        if a.kind == "unknown" and b.kind == "unknown":
            # No WebIDL type is distinguishable from itself.
            return False if (a.name and a.name == b.name) else None
        unk, known = (a, b) if a.kind == "unknown" else (b, a)
        if known.kind == "interface" and unk.name:
            ancestors, _ = _interfaceAncestors(known.name, symbolTable, ancestorCache)
            if unk.name in ancestors:
                return False
        return None

    catA = _KIND_TO_CATEGORY[a.kind]
    catB = _KIND_TO_CATEGORY[b.kind]
    if catA == catB:
        if catA == "interface-like":
            if a.kind == "buffer" and b.kind == "buffer":
                return a.name != b.name
            if a.kind != b.kind:
                return True
            return _interfacesDisjoint(a.name, b.name, symbolTable, ancestorCache)
        return False

    pair = frozenset((catA, catB))
    if pair in _INDISTINGUISHABLE_CATEGORY_PAIRS:
        return False
    if pair == _CALLBACK_DICT_PAIR:
        cb = a if a.kind == "callback-fn" else b
        return not cb.treatNonObjectAsNull
    return True


def _distinguishable(
    a: _ResolvedType,
    b: _ResolvedType,
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> _Tri:
    """Three-valued WebIDL distinguishability (https://webidl.spec.whatwg.org/#dfn-distinguishable)."""
    nullA = _includesNullable(a)
    nullB = _includesNullable(b)
    conflict = _triOr(
        _triAnd(nullA, _triOr(nullB, _includesDictionary(b))),
        _triAnd(nullB, _triOr(nullA, _includesDictionary(a))),
    )
    if conflict is True:
        return False
    inner = _distinguishableInner(a, b, symbolTable, ancestorCache)
    if inner is False:
        return False
    return None if conflict is None else inner


def _hasNullableSuffix(idlType: ast.IdlType) -> bool:
    return idlType.endTok > idlType.baseEndTok and idlType.stream.texts[idlType.baseEndTok : idlType.endTok] == ["?"]


def _countNullable(rt: _ResolvedType) -> int:
    """Return a lower bound on nullable occurrences in `rt` (unknown types count as 0)."""
    count = 1 if rt.nullable else 0
    if rt.kind == "union":
        for mem in rt.members:
            count += _countNullable(mem)
    return count


def _findDictionaryName(rt: _ResolvedType) -> str | None:
    if rt.kind == "dictionary":
        return rt.name
    if rt.kind == "union":
        for mem in rt.members:
            if (found := _findDictionaryName(mem)) is not None:
                return found
    return None


def _flattenUnionList(rt: _ResolvedType, out: list[_ResolvedType]) -> None:
    if rt.kind == "union":
        for mem in rt.members:
            _flattenUnionList(mem, out)
    else:
        out.append(
            dataclasses.replace(rt, nullable=False, extAttrs=frozenset()) if (rt.nullable or rt.extAttrs) else rt,
        )


def _formatUnionLeaf(leaf: _ResolvedType, member: _ResolvedType, memberText: str) -> str:
    if member.kind != "union":
        return f"'{memberText}'"
    leafName = f"{leaf.name}<...>" if leaf.inner is not None else leaf.name
    return f"'{leafName}' (in '{memberText}')"


def _findIndistinguishableLeafPair(
    leavesA: list[_ResolvedType],
    leavesB: list[_ResolvedType],
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> tuple[_ResolvedType, _ResolvedType] | None:
    for leafA in leavesA:
        if leafA.kind in ("any", "promise"):
            continue
        for leafB in leavesB:
            if leafB.kind in ("any", "promise"):
                continue
            if _distinguishable(leafA, leafB, symbolTable, ancestorCache) is False:
                return leafA, leafB
    return None


def _checkUnionType(
    idlType: ast.IdlType | None,
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> None:
    """
    Validate union and nullable-union constraints (#idl-union and #idl-nullable-type) on `idlType`
    and any nested types. Unresolved cross-spec types are treated conservatively.
    """
    if idlType is None:
        return
    if idlType.innerType is not None:
        _checkUnionType(idlType.innerType, symbolTable, ancestorCache)
        return

    kind = idlType.kind
    if kind == ast.TYPE_NAMED:
        # Built-in common unions (ArrayBufferView/BufferSource/AllowSharedBufferSource) are
        # non-nullable and contain no dictionaries, so only local typedefs need checking.
        if not (idlType.name and _hasNullableSuffix(idlType)):
            return
        if not isinstance(symbolTable.get(idlType.name), ast.Typedef):
            return
        inner = _resolveNamedType(
            idlType.name,
            symbolTable,
            nullable=False,
            extAttrs=frozenset(),
            seenTypedefs=frozenset(),
        )
        if inner.kind != "union":
            return
        typeText = " ".join(str(idlType).split())
        lineNum = idlType.stream.formatLineAt(idlType.innerStartTok)
        if inner.nullable:
            m.die(
                f"Invalid nullable union type '{typeText}': '{idlType.name}' is already nullable.",
                lineNum=lineNum,
            )
        elif _includesNullable(inner) is True:
            m.die(
                f"Invalid nullable union type '{typeText}': '{idlType.name}' already includes "
                + "a nullable member type and cannot be nullable.",
                lineNum=lineNum,
            )
        elif (dictName := _findDictionaryName(inner)) is not None:
            m.die(
                f"Invalid nullable union type '{typeText}': '{idlType.name}' contains "
                + f"dictionary type '{dictName}' and cannot be nullable.",
                lineNum=lineNum,
            )
        return

    if kind != ast.TYPE_UNION or not idlType.unionMembers:
        return

    members = idlType.unionMembers
    for mem in members:
        _checkUnionType(mem, symbolTable, ancestorCache)

    resolved = [_resolveType(mem, symbolTable) for mem in members]
    texts = [" ".join(str(mem).split()) for mem in members]
    typeText = " ".join(str(idlType).split())
    lineNum = idlType.stream.formatLineAt(idlType.innerStartTok)

    # Check direct non-union members for `any` / `Promise`; nested unions and union typedefs
    # are already diagnosed at their own definition site.
    for rt, memText in zip(resolved, texts, strict=True):
        if rt.kind == "any":
            m.die(
                f"Invalid union type '{typeText}': 'any' cannot be a union member type.",
                lineNum=lineNum,
            )
        elif rt.kind == "promise":
            m.die(
                f"Invalid union type '{typeText}': Promise type '{memText}' cannot be a union member type.",
                lineNum=lineNum,
            )

    nullCounts = [_countNullable(rt) for rt in resolved]
    dictNames = [_findDictionaryName(rt) for rt in resolved]
    totalNull = sum(nullCounts)
    # Avoid re-reporting a violation already contained wholly inside a single nested/typedef union.
    if sum(1 for c in nullCounts if c > 0) >= 2:
        m.die(
            f"Invalid union type '{typeText}': a union type can have at most one nullable member type.",
            lineNum=lineNum,
        )
    nullDictName: str | None = None
    for i, nc in enumerate(nullCounts):
        if nc == 0:
            continue
        for j, dName in enumerate(dictNames):
            if dName is not None and (i != j or resolved[i].kind != "union"):
                nullDictName = dName
                break
        if nullDictName is not None:
            break
    if nullDictName is not None:
        m.die(
            f"Invalid union type '{typeText}': a union type cannot have both a nullable member type "
            + f"and a dictionary type ('{nullDictName}').",
            lineNum=lineNum,
        )

    if _hasNullableSuffix(idlType):
        if totalNull >= 1:
            m.die(
                f"Invalid nullable union type '{typeText}': a union type that already includes "
                + "a nullable member type cannot be nullable.",
                lineNum=lineNum,
            )
        elif (anyDict := next((d for d in dictNames if d is not None), None)) is not None:
            m.die(
                f"Invalid nullable union type '{typeText}': a union type containing "
                + f"dictionary type '{anyDict}' cannot be nullable.",
                lineNum=lineNum,
            )

    flattened: list[list[_ResolvedType]] = []
    for rt in resolved:
        leaves: list[_ResolvedType] = []
        _flattenUnionList(rt, leaves)
        flattened.append(leaves)
    for i in range(len(resolved)):
        for j in range(i + 1, len(resolved)):
            conflict = _findIndistinguishableLeafPair(flattened[i], flattened[j], symbolTable, ancestorCache)
            if conflict is not None:
                labelA = _formatUnionLeaf(conflict[0], resolved[i], texts[i])
                labelB = _formatUnionLeaf(conflict[1], resolved[j], texts[j])
                m.die(
                    f"Invalid union type '{typeText}': member types {labelA} and {labelB} are not distinguishable.",
                    lineNum=lineNum,
                )


def _computeEffectiveOverloadSet(
    callables: t.Sequence[_Callable],
    symbolTable: dict[str, ast.Construct],
) -> dict[int, list[_OverloadItem]]:
    """Compute the effective overload set (grouped by arity) for `N = maxarg`."""
    maxArg = max((len(c.arguments.arguments) if c.arguments is not None else 0) for c in callables)
    byArity: dict[int, list[_OverloadItem]] = defaultdict(list)
    for fn in callables:
        args = fn.arguments.arguments if fn.arguments is not None else []
        n = len(args)
        types = [_resolveArgType(arg, symbolTable) for arg in args]
        labels = [_formatArgType(arg) for arg in args]
        opts: list[_Optionality] = [
            "variadic" if (idx == n - 1 and arg.variadic) else ("optional" if arg.optional else "required")
            for idx, arg in enumerate(args)
        ]
        byArity[n].append(_OverloadItem(fn, types, labels, opts))
        if args and args[-1].variadic:
            for size in range(n + 1, maxArg + 1):
                extra = size - n
                byArity[size].append(
                    _OverloadItem(
                        fn,
                        [*types, *([types[-1]] * extra)],
                        [*labels, *([labels[-1]] * extra)],
                        [*opts, *([opts[-1]] * extra)],
                    ),
                )
        i = n - 1
        while i >= 0 and (args[i].optional or (i == n - 1 and args[i].variadic)):
            byArity[i].append(_OverloadItem(fn, types[:i], labels[:i], opts[:i]))
            i -= 1
    return byArity


def _pairwiseDistinguishable(
    items: list[_OverloadItem],
    idx: int,
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> tuple[_Tri, tuple[int, int] | None]:
    res: _Tri = True
    for p in range(len(items)):
        for q in range(p + 1, len(items)):
            d = _distinguishable(items[p].types[idx], items[q].types[idx], symbolTable, ancestorCache)
            if d is False:
                return False, (p, q)
            res = _triAnd(res, d)
    return res, None


def _includesKind(rt: _ResolvedType, kind: str) -> bool:
    if rt.kind == kind:
        return True
    if rt.kind == "union":
        return any(_includesKind(mem, kind) for mem in rt.members)
    return False


def _findBigintNumericPair(items: list[_OverloadItem], idx: int) -> tuple[int, int] | None:
    """Return `(biIdx, numIdx)` for two distinct overloads including `bigint` and a numeric type."""
    biIndices = [pos for pos, item in enumerate(items) if _includesKind(item.types[idx], "bigint")]
    if not biIndices:
        return None
    for pos, item in enumerate(items):
        if _includesKind(item.types[idx], "numeric"):
            for biIdx in biIndices:
                if biIdx != pos:
                    return biIdx, pos
    return None


def _findTypeMismatch(items: list[_OverloadItem], idx: int) -> tuple[int, int] | None:
    for p in range(len(items)):
        for q in range(p + 1, len(items)):
            if _sameType(items[p].types[idx], items[q].types[idx]) is False:
                return p, q
    return None


def _findOptMismatch(items: list[_OverloadItem], idx: int) -> tuple[int, int] | None:
    first = items[0].opts[idx]
    for q in range(1, len(items)):
        if items[q].opts[idx] != first:
            return 0, q
    return None


def _reportNoDistinguishingArg(
    label: str,
    arity: int,
    items: list[_OverloadItem],
    idx: int,
    pair: tuple[int, int],
) -> None:
    p, q = pair
    l1, l2 = items[p].labels[idx], items[q].labels[idx]
    lineNum = items[q].callable.nameLineNum
    if arity == 1:
        m.die(
            f"Invalid overloads for '{label}' at 1 argument: argument 1 has indistinguishable types '{l1}' and '{l2}'.",
            lineNum=lineNum,
        )
    else:
        m.die(
            f"Invalid overloads for '{label}' at {arity} arguments: no argument distinguishes all overloads "
            + f"(e.g. argument {idx + 1} has indistinguishable types '{l1}' and '{l2}').",
            lineNum=lineNum,
        )


def _reportBigintNumericMix(
    label: str,
    arityStr: str,
    items: list[_OverloadItem],
    idx: int,
    pair: tuple[int, int],
    *,
    distinguishing: bool,
) -> None:
    biIdx, numIdx = pair
    biLabel, numLabel = items[biIdx].labels[idx], items[numIdx].labels[idx]
    lineNum = items[max(biIdx, numIdx)].callable.nameLineNum
    if distinguishing:
        m.die(
            f"Invalid overloads for '{label}' at {arityStr}: distinguishing argument {idx + 1} "
            + f"cannot have both a bigint type ('{biLabel}') and a numeric type ('{numLabel}').",
            lineNum=lineNum,
        )
    else:
        m.die(
            f"Invalid overloads for '{label}' at {arityStr}: argument {idx + 1} "
            + f"cannot mix a bigint type ('{biLabel}') and a numeric type ('{numLabel}').",
            lineNum=lineNum,
        )


def _checkOverloadArity(
    label: str,
    arity: int,
    items: list[_OverloadItem],
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> bool:
    """Validate one arity bucket of an effective overload set. Returns True if an error was emitted."""
    if arity == 0:
        m.die(
            f"Invalid overloads for '{label}': multiple overloads can be called with 0 arguments.",
            lineNum=items[1].callable.nameLineNum,
        )
        return True

    arityStr = "1 argument" if arity == 1 else f"{arity} arguments"
    firstBad: tuple[int, tuple[int, int]] | None = None
    firstBiNum: tuple[int, tuple[int, int]] | None = None

    for i in range(arity):
        dist, badPair = _pairwiseDistinguishable(items, i, symbolTable, ancestorCache)
        if dist is not False:
            biNum = _findBigintNumericPair(items, i)
            if biNum is None:
                # `i` is (or, for unknown foreign types, could be) a valid distinguishing index.
                return False
            if dist is True:
                _reportBigintNumericMix(label, arityStr, items, i, biNum, distinguishing=True)
                return True
            # `i` cannot be a valid distinguishing index, though unions with unknown members
            # (e.g. `(bigint or ForeignA)` vs `(long or ForeignB)`) might still resolve to the
            # same prefix type if a later argument distinguishes the overloads.
            if _findTypeMismatch(items, i) is not None or _findOptMismatch(items, i) is not None:
                _reportBigintNumericMix(label, arityStr, items, i, biNum, distinguishing=False)
                return True
            if firstBiNum is None:
                firstBiNum = (i, biNum)
            continue

        assert badPair is not None
        if firstBad is None:
            firstBad = (i, badPair)

        typeMismatch = _findTypeMismatch(items, i)
        optMismatch = _findOptMismatch(items, i)
        if typeMismatch is None and optMismatch is None:
            continue

        # No later index can be valid either; check whether one exists for a clearer message.
        laterIdx: int | None = None
        laterCertain = False
        for d in range(i + 1, arity):
            dDist, _ = _pairwiseDistinguishable(items, d, symbolTable, ancestorCache)
            if dDist is not False:
                laterIdx = d
                laterCertain = dDist is True
                break
        if laterIdx is None:
            if firstBiNum is not None:
                _reportBigintNumericMix(label, arityStr, items, firstBiNum[0], firstBiNum[1], distinguishing=False)
            else:
                _reportNoDistinguishingArg(label, arity, items, i, badPair)
            return True

        where = (
            f"before distinguishing argument {laterIdx + 1}" if laterCertain else "before any distinguishing argument"
        )
        if typeMismatch is not None:
            p, q = typeMismatch
            m.die(
                f"Invalid overloads for '{label}' at {arityStr}: argument {i + 1} ({where}) "
                + f"must have the same type in all overloads, but got '{items[p].labels[i]}' and '{items[q].labels[i]}'.",
                lineNum=items[q].callable.nameLineNum,
            )
        else:
            assert optMismatch is not None
            p, q = optMismatch
            m.die(
                f"Invalid overloads for '{label}' at {arityStr}: argument {i + 1} ({where}) "
                + f"must have the same optionality in all overloads, but got '{items[p].opts[i]}' and '{items[q].opts[i]}'.",
                lineNum=items[q].callable.nameLineNum,
            )
        return True

    if firstBiNum is not None:
        _reportBigintNumericMix(label, arityStr, items, firstBiNum[0], firstBiNum[1], distinguishing=False)
        return True
    assert firstBad is not None
    _reportNoDistinguishingArg(label, arity, items, firstBad[0], firstBad[1])
    return True


def _checkOverloadSet(
    label: str,
    callables: t.Sequence[_Callable],
    symbolTable: dict[str, ast.Construct],
    ancestorCache: dict[str, tuple[set[str], bool]],
) -> None:
    firstPromise: bool | None = None
    for fn in callables:
        if isinstance(fn, ast.Operation) and fn.returnType is not None:
            isPromise = _isPromiseReturn(_resolveType(fn.returnType, symbolTable))
            if isPromise is None:
                continue
            if firstPromise is None:
                firstPromise = isPromise
            elif isPromise != firstPromise:
                m.die(
                    f"Invalid overloads for '{label}': overloaded operations must either all return "
                    + "a Promise type or none of them may.",
                    lineNum=fn.nameLineNum,
                )
                break

    byArity = _computeEffectiveOverloadSet(callables, symbolTable)
    reportedSets: set[frozenset[int]] = set()
    for arity in sorted(byArity):
        items = byArity[arity]
        if len(items) < 2:
            continue
        callableIds = frozenset(id(item.callable) for item in items)
        if callableIds in reportedSets:
            continue
        if _checkOverloadArity(label, arity, items, symbolTable, ancestorCache):
            reportedSets.add(callableIds)


def _interfaceDefKind(iface: ast.Interface) -> str:
    if iface.isMixin:
        return "partial interface mixin" if iface.partial else "interface mixin"
    return "partial interface" if iface.partial else "interface"


def _formatOpName(kind: _OverloadKind, name: str) -> str:
    return f"static {name}()" if kind == "static" else f"{name}()"


def validateIDLOverloads(
    constructs: t.Sequence[ast.Construct],
    *,
    symbolTable: dict[str, ast.Construct],
) -> None:
    """
    Validate WebIDL overloading rules (https://webidl.spec.whatwg.org/#idl-overloading) across all
    parsed constructs of a spec.

    Checks all-or-none `Promise` return types, cross-definition overloading across `interface` /
    `partial interface` / `interface mixin` / `partial interface mixin` (including `includes`),
    effective-overload-set distinguishability, the `bigint`-vs-numeric restriction, and matching
    prefix argument types and optionality. Unresolved cross-spec types are treated conservatively
    so valid specs are never rejected.
    """
    ancestorCache: dict[str, tuple[set[str], bool]] = {}
    firstIfaceDef: dict[tuple[str, bool, _OverloadKind, str], ast.Interface] = {}
    ifaceOps: dict[str, list[tuple[_OverloadKind, str]]] = defaultdict(list)
    mixinOps: dict[str, list[tuple[_OverloadKind, str]]] = defaultdict(list)
    nsGroups: dict[tuple[str, str], list[_Callable]] = defaultdict(list)
    includes: list[ast.IncludesStatement] = []

    for construct in constructs:
        if isinstance(construct, ast.Interface):
            owner = construct.name
            if not owner:
                continue
            localGroups: dict[tuple[_OverloadKind, str], list[_Callable]] = defaultdict(list)
            for member in construct.members:
                if isinstance(member, ast.Operation):
                    if member.isConstructor:
                        localGroups[("constructor", "constructor")].append(member)
                    elif member.idlType == "method" and member.nameTok != NO_TOK and member.name:
                        kind: _OverloadKind = "static" if member.isStatic else "regular"
                        localGroups[(kind, member.name)].append(member)
                elif (
                    isinstance(member, ast.ExtendedAttribute)
                    and member.idlType == "constructor"
                    and member.attribute in ("LegacyFactoryFunction", "NamedConstructor")
                    and member.name
                ):
                    localGroups[("factory", member.name)].append(member)

            for (kind, name), group in localGroups.items():
                label = f"{owner}/{_formatOpName(kind, name)}"
                if kind in ("regular", "static"):
                    defKey = (owner, construct.isMixin, kind, name)
                    prevDef = firstIfaceDef.get(defKey)
                    if prevDef is None:
                        firstIfaceDef[defKey] = construct
                        (mixinOps if construct.isMixin else ifaceOps)[owner].append((kind, name))
                    else:
                        m.die(
                            f"Operation '{label}' must not be overloaded across separate "
                            + f"{_interfaceDefKind(prevDef)} and {_interfaceDefKind(construct)} definitions.",
                            lineNum=group[0].nameLineNum,
                        )
                if len(group) >= 2:
                    _checkOverloadSet(label, group, symbolTable, ancestorCache)

        elif isinstance(construct, ast.Namespace):
            owner = construct.name
            if not owner:
                continue
            for member in construct.members:
                if (
                    isinstance(member, ast.Operation)
                    and member.idlType == "method"
                    and not member.isConstructor
                    and member.nameTok != NO_TOK
                    and member.name
                ):
                    nsGroups[(owner, member.name)].append(member)

        elif isinstance(construct, ast.IncludesStatement):
            includes.append(construct)

    # WebIDL's cross-definition prohibition only names interface/mixin definitions, so check
    # namespace overloads across combined `namespace` and `partial namespace` blocks.
    for (owner, name), group in nsGroups.items():
        if len(group) >= 2:
            _checkOverloadSet(f"{owner}/{name}()", group, symbolTable, ancestorCache)

    if includes and mixinOps:
        seenByTarget: dict[str, dict[tuple[_OverloadKind, str], str]] = {}
        seenMixinsByTarget: dict[str, set[str]] = defaultdict(set)
        for stmt in includes:
            target = stmt.name
            mixin = stmt.includes
            if not target or not mixin or mixin in seenMixinsByTarget[target]:
                continue
            seenMixinsByTarget[target].add(mixin)
            ops = mixinOps.get(mixin)
            if not ops:
                continue
            seen = seenByTarget.get(target)
            if seen is None:
                seen = dict.fromkeys(ifaceOps.get(target, ()), target)
                seenByTarget[target] = seen
            for opKey in ops:
                prevOwner = seen.get(opKey)
                if prevOwner is not None:
                    opLabel = _formatOpName(opKey[0], opKey[1])
                    m.die(
                        f"Including mixin '{mixin}' in '{target}' overloads operation '{opLabel}' "
                        + f"across separate definitions (also defined on '{prevOwner}').",
                        lineNum=stmt.nameLineNum,
                    )
                else:
                    seen[opKey] = mixin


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
