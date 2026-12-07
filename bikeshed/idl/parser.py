from __future__ import annotations

import itertools
import re

from .. import t
from . import ast
from .tokenizer import (
    ARGUMENT_NAME_KEYWORDS,
    ATTRIBUTE_NAME_KEYWORDS,
    BUFFER_TYPES,
    CONST_BOOL_NULL_KEYWORDS,
    FLOAT_KEYWORDS,
    FLOAT_LITERAL_KEYWORDS,
    GENERIC_SEQUENCE_TYPES,
    OBJECT_TYPES,
    OPERATION_NAME_KEYWORDS,
    PRIMITIVE_SIMPLE_KEYWORDS,
    SPECIAL_KEYWORDS,
    STRING_TYPES,
    TOK_EOF,
    TOK_FLOAT,
    TOK_IDENT,
    TOK_INT,
    TOK_KEYWORD,
    TOK_PUNCT,
    TOK_STRING,
    TokenStream,
    stripLeadingUnderscore,
)

if t.TYPE_CHECKING:
    from .tokenizer import IDLUIProtocol

_STRIP_PARENS_RE = re.compile(r"(.*)\(.*\)(.*)")
_METHOD_SIG_RE = re.compile(r"(.*)\((.*)\)(.*)")
_FIND_METHOD_RE = re.compile(r"(?:([^./(]+)[./])?([^./(]+)(?:\((.*)\))?")
# Comma-separated bare argument names (with optional `...` variadic prefix) cannot be a typed WebIDL ArgumentList
# because every WebIDL Argument requires `<Type> <name>` (at least two tokens per argument).
_BARE_ARG_NAMES_RE = re.compile(r"^(?:\.\.\.)?[A-Za-z0-9_-]+(?:\s*,\s*(?:\.\.\.)?[A-Za-z0-9_-]+)*$")


def _setExtAttrParent(extAttrs: ast.ExtendedAttributeList | None, parent: ast.Construct) -> None:
    if extAttrs is not None:
        for ea in extAttrs.attributes:
            ea.parent = parent


def _consumeTypeSuffix(stream: TokenStream) -> None:
    """Consume `TypeSuffix := ("[" "]" [TypeSuffix]) | ("?" [TypeSuffixStartingWithArray])`."""
    kinds = stream.kinds
    texts = stream.texts
    pos = stream.pos
    n = stream.n
    while pos < n and kinds[pos] == TOK_PUNCT:
        ch = texts[pos]
        if ch == "[" and pos + 1 < n and kinds[pos + 1] == TOK_PUNCT and texts[pos + 1] == "]":
            pos += 2
        elif ch == "?":
            pos += 1
            if not (
                pos + 1 < n
                and kinds[pos] == TOK_PUNCT
                and texts[pos] == "["
                and kinds[pos + 1] == TOK_PUNCT
                and texts[pos + 1] == "]"
            ):
                break
        else:
            break
    stream.pos = pos


def _consumeTypeSuffixStartingWithArray(stream: TokenStream) -> None:
    """Consume `TypeSuffixStartingWithArray := "[" "]" [TypeSuffix]`."""
    pos = stream.pos
    if (
        pos + 1 < stream.n
        and stream.kinds[pos] == TOK_PUNCT
        and stream.texts[pos] == "["
        and stream.kinds[pos + 1] == TOK_PUNCT
        and stream.texts[pos + 1] == "]"
    ):
        stream.pos = pos + 2
        _consumeTypeSuffix(stream)


def _consumeArgumentName(stream: TokenStream) -> int:
    """Consume `ArgumentName := Identifier | ArgumentNameKeyword` and return its token index or -1."""
    pos = stream.pos
    kind = stream.kinds[pos]
    if kind == TOK_IDENT or (kind == TOK_KEYWORD and stream.texts[pos] in ARGUMENT_NAME_KEYWORDS):
        stream.pos = pos + 1
        return pos
    return -1


def _consumeAttributeName(stream: TokenStream) -> int:
    """Consume `AttributeName := Identifier | AttributeNameKeyword` and return its token index or -1."""
    pos = stream.pos
    kind = stream.kinds[pos]
    if kind == TOK_IDENT or (kind == TOK_KEYWORD and stream.texts[pos] in ATTRIBUTE_NAME_KEYWORDS):
        stream.pos = pos + 1
        return pos
    return -1


def _consumeOperationName(stream: TokenStream) -> int:
    """Consume `OperationName := Identifier | OperationNameKeyword` and return its token index or -1."""
    pos = stream.pos
    kind = stream.kinds[pos]
    if kind == TOK_IDENT or (kind == TOK_KEYWORD and stream.texts[pos] in OPERATION_NAME_KEYWORDS):
        stream.pos = pos + 1
        return pos
    return -1


class _ConstValue(t.NamedTuple):
    tokIdx: int
    isKeyword: bool


_EXT_LITERAL_KIND: dict[int, int] = {
    TOK_STRING: ast.EXT_STRING,
    TOK_FLOAT: ast.EXT_DECIMAL,
    TOK_INT: ast.EXT_INT,
}


def _parseConstValue(stream: TokenStream) -> _ConstValue | None:
    """Parse `ConstValue := "true" | "false" | FloatLiteral | <integer> | "null"`."""
    pos = stream.pos
    kind = stream.kinds[pos]
    if kind in (TOK_INT, TOK_FLOAT):
        stream.pos = pos + 1
        return _ConstValue(pos, False)
    if kind == TOK_KEYWORD:
        tok = stream.texts[pos]
        if tok in CONST_BOOL_NULL_KEYWORDS or tok in FLOAT_LITERAL_KEYWORDS:
            stream.pos = pos + 1
            return _ConstValue(pos, True)
    return None


def _parseDefault(stream: TokenStream) -> ast.DefaultValue | None:
    """Parse `Default := "=" (ConstValue | String | "[" "]" | "{" "}")`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[startTok] != TOK_PUNCT or texts[startTok] != "=":
        return None
    pos = startTok + 1
    kind = kinds[pos]
    if kind == TOK_STRING:
        stream.pos = pos + 1
        return ast.DefaultValue(stream, startTok, pos + 1, valueTok=pos, isKeyword=False)
    if kind == TOK_PUNCT:
        ch = texts[pos]
        if ch == "[" and kinds[pos + 1] == TOK_PUNCT and texts[pos + 1] == "]":
            stream.pos = pos + 2
            return ast.DefaultValue(stream, startTok, pos + 2)
        if ch == "{" and kinds[pos + 1] == TOK_PUNCT and texts[pos + 1] == "}":
            stream.pos = pos + 2
            return ast.DefaultValue(stream, startTok, pos + 2)
        return None
    stream.pos = pos
    cv = _parseConstValue(stream)
    if cv is None:
        stream.pos = startTok
        return None
    valTok, isKw = cv
    return ast.DefaultValue(stream, startTok, stream.pos, valueTok=valTok, isKeyword=isKw)


def _parsePrimitiveTypeTokens(stream: TokenStream) -> bool:
    """
    Consume tokens of a `PrimitiveType` (`UnsignedIntegerType | UnrestrictedFloatType | simple primitive`).
    Returns True if matched, False (leaving `stream.pos` unchanged) otherwise.
    """
    pos = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[pos] != TOK_KEYWORD:
        return False
    tok = texts[pos]
    if tok in PRIMITIVE_SIMPLE_KEYWORDS or tok in FLOAT_KEYWORDS or tok == "short":
        stream.pos = pos + 1
        return True
    if tok == "long":
        pos += 1
        if kinds[pos] == TOK_KEYWORD and texts[pos] == "long":
            pos += 1
        stream.pos = pos
        return True
    if tok == "unsigned":
        nxt = pos + 1
        if kinds[nxt] == TOK_KEYWORD:
            ntok = texts[nxt]
            if ntok == "short":
                stream.pos = nxt + 1
                return True
            if ntok == "long":
                nxt += 1
                if kinds[nxt] == TOK_KEYWORD and texts[nxt] == "long":
                    nxt += 1
                stream.pos = nxt
                return True
        return False
    if tok == "unrestricted":
        nxt = pos + 1
        if kinds[nxt] == TOK_KEYWORD and texts[nxt] in FLOAT_KEYWORDS:
            stream.pos = nxt + 1
            return True
        return False
    return False


def _parseConstType(stream: TokenStream) -> ast.IdlType | None:
    """Parse `ConstType := (PrimitiveType | TypeIdentifier) ["?"]`."""
    startTok = stream.pos
    if _parsePrimitiveTypeTokens(stream):
        baseEnd = stream.pos
        if stream.kinds[baseEnd] == TOK_PUNCT and stream.texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_PRIMITIVE,
            startTok,
            innerStartTok=startTok,
            baseEndTok=baseEnd,
            endTok=stream.pos,
        )
    if stream.kinds[startTok] == TOK_IDENT:
        name = stripLeadingUnderscore(stream.texts[startTok])
        baseEnd = startTok + 1
        stream.pos = baseEnd
        if stream.kinds[baseEnd] == TOK_PUNCT and stream.texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_NAMED,
            startTok,
            innerStartTok=startTok,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            name=name,
        )
    return None


def _parseType(
    stream: TokenStream,
    *,
    withExtAttrs: bool = False,
    parent: ast.Construct | None = None,
    isUnionMember: bool = False,
) -> ast.IdlType | None:
    """Parse `Type`, `TypeWithExtendedAttributes`, or `UnionMemberType`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if withExtAttrs and kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, parent)
        if extAttrs is None:
            stream.pos = startTok
            return None

    innerStart = stream.pos
    kind = kinds[innerStart]
    tok = texts[innerStart]

    # UnionType: "(" UnionMemberType ("or" UnionMemberType)* ")" [TypeSuffix]
    if kind == TOK_PUNCT and tok == "(":
        # WebIDL grammar: `UnionMemberType := ExtendedAttributeList DistinguishableType | UnionType "?"?`
        # — nested unions cannot carry leading extended attributes.
        if isUnionMember and extAttrs is not None:
            stream.pos = startTok
            return None
        stream.pos = innerStart + 1
        members: list[ast.IdlType] = []
        while True:
            member = _parseType(stream, withExtAttrs=True, parent=parent, isUnionMember=True)
            if member is None:
                stream.pos = startTok
                return None
            members.append(member)
            cur = stream.pos
            if kinds[cur] == TOK_KEYWORD and texts[cur] == "or":
                stream.pos = cur + 1
                continue
            if kinds[cur] == TOK_PUNCT and texts[cur] == ")":
                stream.pos = cur + 1
                break
            stream.pos = startTok
            return None
        baseEnd = stream.pos
        _consumeTypeSuffix(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_UNION,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            unionMembers=members,
        )

    # Named type identifier: Identifier [TypeSuffix]
    if kind == TOK_IDENT:
        stream.pos = innerStart + 1
        baseEnd = stream.pos
        _consumeTypeSuffix(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_NAMED,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name=stripLeadingUnderscore(tok),
        )

    if kind != TOK_KEYWORD:
        stream.pos = startTok
        return None

    # AnyType: "any" [TypeSuffixStartingWithArray]
    if tok == "any":
        # WebIDL grammar: `any` is not a `DistinguishableType`, so it cannot carry extended attributes
        # as a `UnionMemberType` (matches widlparser).
        if isUnionMember and extAttrs is not None:
            stream.pos = startTok
            return None
        stream.pos = innerStart + 1
        baseEnd = stream.pos
        _consumeTypeSuffixStartingWithArray(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_ANY,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name="any",
        )

    # PrimitiveType [TypeSuffix]
    if _parsePrimitiveTypeTokens(stream):
        baseEnd = stream.pos
        _consumeTypeSuffix(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_PRIMITIVE,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
        )

    # String types [TypeSuffix]
    if tok in STRING_TYPES:
        stream.pos = innerStart + 1
        baseEnd = stream.pos
        _consumeTypeSuffix(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_STRING,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name=tok,
        )

    # Object types [TypeSuffix]
    if tok in OBJECT_TYPES:
        stream.pos = innerStart + 1
        baseEnd = stream.pos
        _consumeTypeSuffix(stream)
        return ast.IdlType(
            stream,
            ast.TYPE_OBJECT,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name=tok,
        )

    # Buffer-related types ["?"]
    if tok in BUFFER_TYPES:
        baseEnd = innerStart + 1
        stream.pos = baseEnd
        if kinds[baseEnd] == TOK_PUNCT and texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_BUFFER,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name=tok,
        )

    # sequence / async_sequence / FrozenArray / ObservableArray "<" TypeWithExtendedAttributes ">" ["?"]
    if tok in GENERIC_SEQUENCE_TYPES:
        pos = innerStart + 1
        if kinds[pos] != TOK_PUNCT or texts[pos] != "<":
            stream.pos = startTok
            return None
        stream.pos = pos + 1
        inner = _parseType(stream, withExtAttrs=True, parent=parent)
        if inner is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
            stream.pos = startTok
            return None
        baseEnd = stream.pos + 1
        stream.pos = baseEnd
        if kinds[baseEnd] == TOK_PUNCT and texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_SEQUENCE,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name=tok,
            innerType=inner,
        )

    # Promise "<" Type ">" ["?"]
    if tok == "Promise":
        pos = innerStart + 1
        if kinds[pos] != TOK_PUNCT or texts[pos] != "<":
            stream.pos = startTok
            return None
        stream.pos = pos + 1
        inner = _parseType(stream, withExtAttrs=False, parent=parent)
        if inner is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
            stream.pos = startTok
            return None
        baseEnd = stream.pos + 1
        stream.pos = baseEnd
        if kinds[baseEnd] == TOK_PUNCT and texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_PROMISE,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name="Promise",
            innerType=inner,
        )

    # record "<" StringType "," TypeWithExtendedAttributes ">" ["?"]
    if tok == "record":
        pos = innerStart + 1
        if kinds[pos] != TOK_PUNCT or texts[pos] != "<":
            stream.pos = startTok
            return None
        keyTok = pos + 1
        if kinds[keyTok] != TOK_KEYWORD or texts[keyTok] not in STRING_TYPES:
            stream.pos = startTok
            return None
        commaTok = keyTok + 1
        if kinds[commaTok] != TOK_PUNCT or texts[commaTok] != ",":
            stream.pos = startTok
            return None
        stream.pos = commaTok + 1
        inner = _parseType(stream, withExtAttrs=True, parent=parent)
        if inner is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
            stream.pos = startTok
            return None
        baseEnd = stream.pos + 1
        stream.pos = baseEnd
        if kinds[baseEnd] == TOK_PUNCT and texts[baseEnd] == "?":
            stream.pos = baseEnd + 1
        return ast.IdlType(
            stream,
            ast.TYPE_RECORD,
            startTok,
            innerStartTok=innerStart,
            baseEndTok=baseEnd,
            endTok=stream.pos,
            extAttrs=extAttrs,
            name="record",
            keyTok=keyTok,
            innerType=inner,
        )

    stream.pos = startTok
    return None


def _parseIgnoreInOut(stream: TokenStream) -> int:
    """Return token index if current token is legacy `in`/`out`, else -1."""
    pos = stream.pos
    if stream.kinds[pos] == TOK_IDENT and stream.texts[pos] in ("in", "out"):
        stream.pos = pos + 1
        return pos
    return -1


def _parseIgnoreClause(stream: TokenStream) -> None:
    """Consume deprecated `inherits getter` or `getraises/setraises/raises(...)` clause if present."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[startTok] != TOK_IDENT:
        return
    word = texts[startTok]
    if word == "inherits" and kinds[startTok + 1] == TOK_KEYWORD and texts[startTok + 1] == "getter":
        stream.pos = startTok + 2
        stream.reportIgnored(startTok, stream.pos)
        return
    if word in ("getraises", "setraises", "raises") and kinds[startTok + 1] == TOK_PUNCT and texts[startTok + 1] == "(":
        saved = stream.pos
        stream.pos = startTok + 2
        endTok = stream.seekMatching((")",))
        if endTok > startTok + 2 and kinds[endTok - 1] == TOK_PUNCT and texts[endTok - 1] == ")":
            stream.reportIgnored(startTok, endTok)
        else:
            stream.pos = saved


def _parseInheritance(stream: TokenStream) -> ast.Inheritance | None:
    """Parse `Inheritance := ":" Identifier ["," Identifier ...]`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[startTok] != TOK_PUNCT or texts[startTok] != ":":
        return None
    baseTok = startTok + 1
    if kinds[baseTok] != TOK_IDENT:
        return None
    pos = baseTok + 1
    extraStart = pos
    extraBaseToks: list[int] | None = None
    while kinds[pos] == TOK_PUNCT and texts[pos] == "," and kinds[pos + 1] == TOK_IDENT:
        if extraBaseToks is None:
            extraBaseToks = []
        extraBaseToks.append(pos + 1)
        pos += 2
    stream.pos = pos
    if extraBaseToks is not None:
        stream.reportIgnored(extraStart, pos)
    return ast.Inheritance(
        stream,
        startTok,
        pos,
        baseTok=baseTok,
        base=stripLeadingUnderscore(texts[baseTok]),
        extraBaseToks=extraBaseToks,
    )


def _parseArgument(stream: TokenStream, parent: ast.Construct | None) -> ast.Argument | None:
    """Parse `Argument`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return None

    pos = stream.pos
    if kinds[pos] == TOK_KEYWORD and texts[pos] == "optional":
        optTok = pos
        stream.pos = pos + 1
        ignTok = _parseIgnoreInOut(stream)
        argType = _parseType(stream, withExtAttrs=True, parent=None)
        if argType is None:
            stream.pos = startTok
            return None
        nameTok = _consumeArgumentName(stream)
        if nameTok < 0:
            stream.pos = startTok
            return None
        default = _parseDefault(stream)
        if ignTok >= 0:
            stream.reportIgnored(ignTok, ignTok + 1)
        arg = ast.Argument(
            stream,
            startTok,
            stream.pos,
            argType=argType,
            nameTok=nameTok,
            name=stripLeadingUnderscore(texts[nameTok]),
            parent=parent,
            extendedAttributes=extAttrs,
            optional=True,
            optionalTok=optTok,
            default=default,
        )
        _setExtAttrParent(extAttrs, arg)
        return arg

    # Required / variadic argument: [IgnoreInOut] Type ["..."] ArgumentName
    ignTok = _parseIgnoreInOut(stream)
    while True:
        argType = _parseType(stream, withExtAttrs=False, parent=None)
        variadicTok = -1
        nameTok = -1
        if argType is not None:
            if kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "...":
                variadicTok = stream.pos
                stream.pos += 1
            nameTok = _consumeArgumentName(stream)
        if (argType is None or nameTok < 0) and ignTok >= 0:
            # Retry treating the legacy `in`/`out` token itself as a type name.
            stream.pos = ignTok
            ignTok = -1
            continue
        break
    if argType is None or nameTok < 0:
        stream.pos = startTok
        return None
    if ignTok >= 0:
        stream.reportIgnored(ignTok, ignTok + 1)
    arg = ast.Argument(
        stream,
        startTok,
        stream.pos,
        argType=argType,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        parent=parent,
        extendedAttributes=extAttrs,
        variadic=variadicTok >= 0,
        variadicTok=variadicTok,
    )
    _setExtAttrParent(extAttrs, arg)
    return arg


def _checkVariadicArgs(stream: TokenStream, argList: ast.ArgumentList) -> None:
    args = argList.arguments
    for i in range(1, len(args)):
        if args[i - 1].variadic:
            stream.reportError(
                f'Argument "{args[i].name}" not allowed to follow variadic argument "{args[i - 1].name}"',
                stream.lineAt(args[i].endTok),
            )


def _parseArgumentList(
    stream: TokenStream,
    parent: ast.Construct | None,
    *,
    allowEmpty: bool = True,
) -> ast.ArgumentList | None:
    """Parse `[Argument ("," Argument)*]`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    first = _parseArgument(stream, parent)
    if first is None:
        if allowEmpty:
            return ast.ArgumentList(stream, startTok, startTok, [])
        return None

    args = [first]
    while kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ",":
        commaPos = stream.pos
        stream.pos = commaPos + 1
        nxt = _parseArgument(stream, parent)
        if nxt is None:
            stream.pos = startTok
            return None
        args.append(nxt)
    return ast.ArgumentList(stream, startTok, stream.pos, args)


def _isExtAttrDelimiter(stream: TokenStream) -> bool:
    pos = stream.pos
    kind = stream.kinds[pos]
    return kind == TOK_EOF or (kind == TOK_PUNCT and stream.texts[pos] in (",", "]"))


def _parseExtendedAttribute(stream: TokenStream, parent: ast.Construct | None) -> ast.ExtendedAttribute:
    """Parse a single `ExtendedAttribute` inside `[...]` using LL(k) dispatch with unknown fallback."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    if kinds[startTok] == TOK_IDENT:
        attrTok = startTok
        attrName = stripLeadingUnderscore(texts[attrTok])
        pos = startTok + 1
        k1 = kinds[pos]
        t1 = texts[pos]

        # 1. ExtendedAttributeNoArgs: Ident
        if k1 == TOK_EOF or (k1 == TOK_PUNCT and t1 in (",", "]")):
            stream.pos = pos
            return ast.ExtendedAttribute(
                stream,
                startTok,
                pos,
                ast.EXT_NO_ARGS,
                parent=parent,
                attrTok=attrTok,
                attribute=attrName,
            )

        # 2. "=" forms: NamedArgList | Ident | IdentList | String | Decimal | Integer | IntegerList
        if k1 == TOK_PUNCT and t1 == "=":
            p2 = pos + 1
            k2 = kinds[p2]
            t2 = texts[p2]

            if k2 == TOK_IDENT:
                valName = stripLeadingUnderscore(t2)
                p3 = p2 + 1
                # Ident = Ident ( [ArgumentList] )
                if kinds[p3] == TOK_PUNCT and texts[p3] == "(":
                    stream.pos = p3 + 1
                    args = _parseArgumentList(stream, None, allowEmpty=True)
                    if args is not None and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ")":
                        closeParen = stream.pos
                        stream.pos = closeParen + 1
                        if _isExtAttrDelimiter(stream):
                            args.closeParenTok = closeParen
                            _checkVariadicArgs(stream, args)
                            ea = ast.ExtendedAttribute(
                                stream,
                                startTok,
                                stream.pos,
                                ast.EXT_NAMED_ARG_LIST,
                                parent=parent,
                                attrTok=attrTok,
                                attribute=attrName,
                                valueToks=[p2],
                                value=valName,
                                arguments=args,
                            )
                            for arg in args.arguments:
                                arg.parent = ea
                            return ea
                # Ident = Ident
                elif kinds[p3] == TOK_EOF or (kinds[p3] == TOK_PUNCT and texts[p3] in (",", "]")):
                    stream.pos = p3
                    return ast.ExtendedAttribute(
                        stream,
                        startTok,
                        p3,
                        ast.EXT_IDENT,
                        parent=parent,
                        attrTok=attrTok,
                        attribute=attrName,
                        valueToks=[p2],
                        value=valName,
                    )

            elif k2 == TOK_PUNCT and t2 == "(":
                p3 = p2 + 1
                # Ident = ( Ident (, Ident)* )
                if kinds[p3] == TOK_IDENT:
                    valToks = [p3]
                    cur = p3 + 1
                    while kinds[cur] == TOK_PUNCT and texts[cur] == "," and kinds[cur + 1] == TOK_IDENT:
                        valToks.append(cur + 1)
                        cur += 2
                    if kinds[cur] == TOK_PUNCT and texts[cur] == ")":
                        stream.pos = cur + 1
                        if _isExtAttrDelimiter(stream):
                            return ast.ExtendedAttribute(
                                stream,
                                startTok,
                                stream.pos,
                                ast.EXT_IDENT_LIST,
                                parent=parent,
                                attrTok=attrTok,
                                attribute=attrName,
                                valueToks=valToks,
                                value=stripLeadingUnderscore(texts[p3]),
                            )
                # Ident = ( Integer (, Integer)* )
                elif kinds[p3] == TOK_INT:
                    valToks = [p3]
                    cur = p3 + 1
                    while kinds[cur] == TOK_PUNCT and texts[cur] == "," and kinds[cur + 1] == TOK_INT:
                        valToks.append(cur + 1)
                        cur += 2
                    if kinds[cur] == TOK_PUNCT and texts[cur] == ")":
                        stream.pos = cur + 1
                        if _isExtAttrDelimiter(stream):
                            return ast.ExtendedAttribute(
                                stream,
                                startTok,
                                stream.pos,
                                ast.EXT_INT_LIST,
                                parent=parent,
                                attrTok=attrTok,
                                attribute=attrName,
                                valueToks=valToks,
                                value=texts[p3],
                            )

            elif (extLiteralKind := _EXT_LITERAL_KIND.get(k2)) is not None:
                stream.pos = p2 + 1
                if _isExtAttrDelimiter(stream):
                    return ast.ExtendedAttribute(
                        stream,
                        startTok,
                        stream.pos,
                        extLiteralKind,
                        parent=parent,
                        attrTok=attrTok,
                        attribute=attrName,
                        valueToks=[p2],
                        value=t2,
                    )

        # 3. "(" forms: ExtendedAttributeArgList | ExtendedAttributeTypePair
        elif k1 == TOK_PUNCT and t1 == "(":
            # Try ExtendedAttributeArgList first (matches widlparser precedence)
            stream.pos = pos + 1
            args = _parseArgumentList(stream, None, allowEmpty=True)
            if args is not None and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ")":
                closeParen = stream.pos
                stream.pos = closeParen + 1
                if _isExtAttrDelimiter(stream):
                    args.closeParenTok = closeParen
                    _checkVariadicArgs(stream, args)
                    ea = ast.ExtendedAttribute(
                        stream,
                        startTok,
                        stream.pos,
                        ast.EXT_ARG_LIST,
                        parent=parent,
                        attrTok=attrTok,
                        attribute=attrName,
                        arguments=args,
                    )
                    for arg in args.arguments:
                        arg.parent = ea
                    return ea

            # Try ExtendedAttributeTypePair: Ident "(" Type "," Type ")"
            stream.pos = pos + 1
            keyType = _parseType(stream, withExtAttrs=False, parent=parent)
            if keyType is not None and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ",":
                stream.pos += 1
                valType = _parseType(stream, withExtAttrs=False, parent=parent)
                if valType is not None and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ")":
                    stream.pos += 1
                    if _isExtAttrDelimiter(stream):
                        return ast.ExtendedAttribute(
                            stream,
                            startTok,
                            stream.pos,
                            ast.EXT_TYPE_PAIR,
                            parent=parent,
                            attrTok=attrTok,
                            attribute=attrName,
                            keyType=keyType,
                            valueType=valType,
                        )

    # Fallback: ExtendedAttributeUnknown (seek to ',' or ']', restoring delimiter)
    stream.pos = startTok
    endTok = stream.seekMatching((",", "]"))
    if endTok > startTok and kinds[endTok - 1] == TOK_PUNCT and texts[endTok - 1] in (",", "]"):
        endTok -= 1
        stream.pos = endTok
    return ast.ExtendedAttribute(stream, startTok, endTok, ast.EXT_UNKNOWN, parent=parent)


def _parseExtendedAttributeList(
    stream: TokenStream,
    parent: ast.Construct | None,
) -> ast.ExtendedAttributeList | None:
    """Parse `ExtendedAttributeList := "[" ExtendedAttribute ("," ExtendedAttribute)* "]"`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[startTok] != TOK_PUNCT or texts[startTok] != "[":
        return None
    stream.pos = startTok + 1
    attrs: list[ast.ExtendedAttribute] = []
    while stream.pos < stream.n:
        if kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "]":
            break
        attrs.append(_parseExtendedAttribute(stream, parent))
        pos = stream.pos
        if kinds[pos] == TOK_PUNCT:
            if texts[pos] == "]":
                break
            if texts[pos] == ",":
                stream.pos = pos + 1
                continue
    if kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != "]":
        stream.pos = startTok
        return None
    stream.pos += 1
    return ast.ExtendedAttributeList(stream, startTok, stream.pos, attrs)


def _consumeSemicolon(stream: TokenStream, *, consumeTail: bool = True) -> None:
    """Consume `;`, or report a missing-semicolon syntax error matching widlparser recovery."""
    pos = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[pos] == TOK_PUNCT and texts[pos] == ";":
        stream.pos = pos + 1
        return
    if kinds[pos] == TOK_PUNCT and texts[pos] == "}":
        stream.reportSyntaxError(None, expectedSemicolon=True)
        return
    if consumeTail:
        startTok, endTok = stream.reportSyntaxError((";", "}"), expectedSemicolon=True)
        if endTok > startTok and kinds[endTok - 1] == TOK_PUNCT and texts[endTok - 1] == "}":
            stream.pos = endTok - 1
    else:
        stream.reportSyntaxError(None, expectedSemicolon=True)


def _parseSyntaxError(stream: TokenStream, parent: ast.Construct | None) -> ast.SyntaxErrorConstruct:
    """Consume invalid tokens up to `;` or `}` and return a `SyntaxErrorConstruct`."""
    startTok, endTok = stream.reportSyntaxError((";", "}"), expectedSemicolon=False)
    if endTok - startTok > 1 and stream.kinds[endTok - 1] == TOK_PUNCT and stream.texts[endTok - 1] == "}":
        endTok -= 1
        stream.pos = endTok
    return ast.SyntaxErrorConstruct(stream, startTok, endTok, parent=parent)


def _parseConst(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
) -> ast.Const | None:
    """Parse `const ConstType Identifier "=" ConstValue ";"`."""
    constTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[constTok] != TOK_KEYWORD or texts[constTok] != "const":
        return None
    stream.pos = constTok + 1
    constType = _parseConstType(stream)
    if constType is None:
        return None
    nameTok = stream.pos
    if kinds[nameTok] != TOK_IDENT:
        return None
    eqTok = nameTok + 1
    if kinds[eqTok] != TOK_PUNCT or texts[eqTok] != "=":
        return None
    stream.pos = eqTok + 1
    cv = _parseConstValue(stream)
    if cv is None:
        return None
    valTok, valIsKw = cv
    _consumeSemicolon(stream)
    const = ast.Const(
        stream,
        startTok,
        stream.pos,
        constTok=constTok,
        constType=constType,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        valueTok=valTok,
        valueIsKeyword=valIsKw,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, const)
    return const


def _parseAttributeRest(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
    *,
    inheritTok: int = -1,
    staticTok: int = -1,
    stringifierTok: int = -1,
) -> ast.Attribute | None:
    """Parse `["readonly"] "attribute" TypeWithExtendedAttributes AttributeName [Ignore] ";"`."""
    kinds = stream.kinds
    texts = stream.texts
    pos = stream.pos
    readonlyTok = -1
    if kinds[pos] == TOK_KEYWORD and texts[pos] == "readonly":
        readonlyTok = pos
        pos += 1
    if kinds[pos] != TOK_KEYWORD or texts[pos] != "attribute":
        return None
    attrKwTok = pos
    stream.pos = pos + 1
    attrType = _parseType(stream, withExtAttrs=True, parent=None)
    if attrType is None:
        return None
    nameTok = _consumeAttributeName(stream)
    if nameTok < 0:
        return None
    _parseIgnoreClause(stream)
    _consumeSemicolon(stream)
    attr = ast.Attribute(
        stream,
        startTok,
        stream.pos,
        attrKeywordTok=attrKwTok,
        attrType=attrType,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        parent=parent,
        extendedAttributes=extAttrs,
        readonlyTok=readonlyTok,
        inheritTok=inheritTok,
        staticTok=staticTok,
        stringifierTok=stringifierTok,
    )
    _setExtAttrParent(extAttrs, attr)
    return attr


def _parseOperationRest(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
    returnType: ast.IdlType,
    *,
    idlType: str = "method",
    specialToks: list[int] | None = None,
    staticTok: int = -1,
    stringifierTok: int = -1,
) -> ast.Operation | None:
    """Parse `[OperationName] "(" [ArgumentList] ")" [Ignore] ";"`."""
    kinds = stream.kinds
    texts = stream.texts
    nameTok = _consumeOperationName(stream)
    openParen = stream.pos
    if kinds[openParen] != TOK_PUNCT or texts[openParen] != "(":
        return None
    stream.pos = openParen + 1
    args = _parseArgumentList(stream, None, allowEmpty=True)
    if args is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ")":
        return None
    closeParen = stream.pos
    args.closeParenTok = closeParen
    _checkVariadicArgs(stream, args)
    stream.pos = closeParen + 1
    _parseIgnoreClause(stream)
    _consumeSemicolon(stream)

    if nameTok >= 0:
        opName: str | None = stripLeadingUnderscore(texts[nameTok])
    elif specialToks:
        opName = f"__{texts[specialToks[0]]}__"
    elif stringifierTok >= 0:
        opName = "__stringifier__"
    else:
        opName = None

    op = ast.Operation(
        stream,
        startTok,
        stream.pos,
        idlType=idlType,
        name=opName,
        nameTok=nameTok,
        returnType=returnType,
        arguments=args,
        specialToks=specialToks,
        staticTok=staticTok,
        stringifierTok=stringifierTok,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    for arg in args.arguments:
        arg.parent = op
    _setExtAttrParent(extAttrs, op)
    return op


def _parseConstructor(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
) -> ast.Operation | None:
    """Parse `"constructor" "(" [ArgumentList] ")" ";"`."""
    ctorTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    openParen = ctorTok + 1
    if kinds[openParen] != TOK_PUNCT or texts[openParen] != "(":
        return None
    stream.pos = openParen + 1
    args = _parseArgumentList(stream, None, allowEmpty=True)
    if args is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ")":
        return None
    closeParen = stream.pos
    args.closeParenTok = closeParen
    _checkVariadicArgs(stream, args)
    stream.pos = closeParen + 1
    _consumeSemicolon(stream)
    op = ast.Operation(
        stream,
        startTok,
        stream.pos,
        idlType="method",
        name="constructor",
        nameTok=ctorTok,
        arguments=args,
        isConstructor=True,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    for arg in args.arguments:
        arg.parent = op
    _setExtAttrParent(extAttrs, op)
    return op


def _parseStringifier(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
) -> ast.Construct | None:
    """Parse `"stringifier" (AttributeRest | Type OperationRest | ";")`."""
    strTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    stream.pos = strTok + 1
    pos = stream.pos

    # stringifier [readonly] attribute ...
    if kinds[pos] == TOK_KEYWORD and texts[pos] in ("readonly", "attribute"):
        return _parseAttributeRest(stream, startTok, extAttrs, parent, stringifierTok=strTok)

    # Try stringifier Type OperationRest
    saved = stream.pos
    retType = _parseType(stream, withExtAttrs=False, parent=None)
    if retType is not None:
        op = _parseOperationRest(
            stream,
            startTok,
            extAttrs,
            parent,
            retType,
            idlType="stringifier",
            stringifierTok=strTok,
        )
        if op is not None:
            return op
        # If Type matched (e.g. `stringifier Foo;`) but OperationRest didn't, fail just like widlparser's peek.
        return None

    # Bare `stringifier;`
    stream.pos = saved
    _consumeSemicolon(stream)
    op = ast.Operation(
        stream,
        startTok,
        stream.pos,
        idlType="stringifier",
        name="__stringifier__",
        stringifierTok=strTok,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, op)
    return op


def _parseStaticMember(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
) -> ast.Construct | None:
    """Parse `"static" (AttributeRest | Type OperationRest)`."""
    staticTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    stream.pos = staticTok + 1
    pos = stream.pos
    if kinds[pos] == TOK_KEYWORD and texts[pos] in ("readonly", "attribute"):
        return _parseAttributeRest(stream, startTok, extAttrs, parent, staticTok=staticTok)
    retType = _parseType(stream, withExtAttrs=False, parent=None)
    if retType is None:
        return None
    return _parseOperationRest(stream, startTok, extAttrs, parent, retType, staticTok=staticTok)


def _parseIterable(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
    *,
    isAsync: bool = False,
) -> ast.IterableMember | None:
    """Parse `iterable`, `legacyiterable`, or `async_iterable` interface member."""
    kwTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    isLegacy = texts[kwTok] == "legacyiterable"
    if kinds[kwTok + 1] != TOK_PUNCT or texts[kwTok + 1] != "<":
        return None
    stream.pos = kwTok + 2
    firstType = _parseType(stream, withExtAttrs=not isLegacy, parent=None)
    if firstType is None:
        return None
    keyType: ast.IdlType | None = None
    valType: ast.IdlType | None = None
    singleType: ast.IdlType | None = firstType
    if not isLegacy and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == ",":
        stream.pos += 1
        valType = _parseType(stream, withExtAttrs=True, parent=None)
        if valType is None:
            return None
        keyType = firstType
        singleType = None
    if kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
        return None
    stream.pos += 1
    args: ast.ArgumentList | None = None
    if isAsync and kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "(":
        stream.pos += 1
        # Intentional: async_iterable arguments take the enclosing interface as `parent`
        # (not the IterableMember) so Bikeshed's `data-dfn-for` matches widlparser's
        # `Interface` scoping (e.g. Streams spec `async_iterable<...>(optional ...)`).
        # This might be a bug inherited from widlparser, though...
        args = _parseArgumentList(stream, parent, allowEmpty=True)
        if args is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ")":
            return None
        args.closeParenTok = stream.pos
        _checkVariadicArgs(stream, args)
        stream.pos += 1
    _consumeSemicolon(stream)
    member = ast.IterableMember(
        stream,
        startTok,
        stream.pos,
        keywordTok=kwTok,
        isAsync=isAsync,
        singleType=singleType,
        keyType=keyType,
        valueType=valType,
        arguments=args,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, member)
    return member


def _parseMaplike(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
    *,
    readonlyTok: int = -1,
) -> ast.MaplikeMember | None:
    """Parse `["readonly"] "maplike" "<" TypeWithExtAttrs "," TypeWithExtAttrs ">" ";"`."""
    kwTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[kwTok + 1] != TOK_PUNCT or texts[kwTok + 1] != "<":
        return None
    stream.pos = kwTok + 2
    keyType = _parseType(stream, withExtAttrs=True, parent=None)
    if keyType is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ",":
        return None
    stream.pos += 1
    valType = _parseType(stream, withExtAttrs=True, parent=None)
    if valType is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
        return None
    stream.pos += 1
    _consumeSemicolon(stream)
    member = ast.MaplikeMember(
        stream,
        startTok,
        stream.pos,
        keywordTok=kwTok,
        keyType=keyType,
        valueType=valType,
        readonlyTok=readonlyTok,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, member)
    return member


def _parseSetlike(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct | None,
    *,
    readonlyTok: int = -1,
) -> ast.SetlikeMember | None:
    """Parse `["readonly"] "setlike" "<" TypeWithExtAttrs ">" ";"`."""
    kwTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts
    if kinds[kwTok + 1] != TOK_PUNCT or texts[kwTok + 1] != "<":
        return None
    stream.pos = kwTok + 2
    elemType = _parseType(stream, withExtAttrs=True, parent=None)
    if elemType is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ">":
        return None
    stream.pos += 1
    _consumeSemicolon(stream)
    member = ast.SetlikeMember(
        stream,
        startTok,
        stream.pos,
        keywordTok=kwTok,
        elemType=elemType,
        readonlyTok=readonlyTok,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, member)
    return member


def _tryParseOperationMember(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    parent: ast.Construct,
) -> ast.Operation | None:
    retType = _parseType(stream, withExtAttrs=False, parent=None)
    if retType is None:
        return None
    return _parseOperationRest(stream, startTok, extAttrs, parent, retType)


def _parseInterfaceMember(stream: TokenStream, parent: ast.Construct) -> ast.Construct:
    """Parse a single `InterfaceMember`, falling back to `SyntaxErrorConstruct` on invalid syntax."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return _parseSyntaxError(stream, parent)

    pos = stream.pos
    kw = texts[pos] if kinds[pos] == TOK_KEYWORD else ""
    member: ast.Construct | None = None

    if kw == "constructor":
        member = _parseConstructor(stream, startTok, extAttrs, parent)
    elif kw == "const":
        member = _parseConst(stream, startTok, extAttrs, parent)
    elif kw == "stringifier":
        member = _parseStringifier(stream, startTok, extAttrs, parent)
    elif kw == "static":
        member = _parseStaticMember(stream, startTok, extAttrs, parent)
    elif kw == "async_iterable":
        member = _parseIterable(stream, startTok, extAttrs, parent, isAsync=True)
    elif kw in ("iterable", "legacyiterable"):
        member = _parseIterable(stream, startTok, extAttrs, parent, isAsync=False)
    elif kw == "readonly":
        if kinds[pos + 1] == TOK_KEYWORD:
            nxt = texts[pos + 1]
            if nxt == "maplike":
                stream.pos = pos + 1
                member = _parseMaplike(stream, startTok, extAttrs, parent, readonlyTok=pos)
            elif nxt == "setlike":
                stream.pos = pos + 1
                member = _parseSetlike(stream, startTok, extAttrs, parent, readonlyTok=pos)
            elif nxt == "attribute":
                member = _parseAttributeRest(stream, startTok, extAttrs, parent)
    elif kw == "maplike":
        member = _parseMaplike(stream, startTok, extAttrs, parent)
    elif kw == "setlike":
        member = _parseSetlike(stream, startTok, extAttrs, parent)
    elif kw == "inherit":
        stream.pos = pos + 1
        member = _parseAttributeRest(stream, startTok, extAttrs, parent, inheritTok=pos)
    elif kw == "attribute":
        member = _parseAttributeRest(stream, startTok, extAttrs, parent)
    elif kw in SPECIAL_KEYWORDS:
        specialToks = [pos]
        cur = pos + 1
        while kinds[cur] == TOK_KEYWORD and texts[cur] in SPECIAL_KEYWORDS:
            specialToks.append(cur)
            cur += 1
        stream.pos = cur
        retType = _parseType(stream, withExtAttrs=False, parent=None)
        if retType is not None:
            member = _parseOperationRest(stream, startTok, extAttrs, parent, retType, specialToks=specialToks)
    else:
        member = _tryParseOperationMember(stream, startTok, extAttrs, parent)

    if member is not None:
        return member
    stream.pos = startTok
    return _parseSyntaxError(stream, parent)


def _parseMixinMember(stream: TokenStream, parent: ast.Construct) -> ast.Construct:
    """Parse a single `MixinMember` (`Const | Stringifier | AttributeRest | Operation`)."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return _parseSyntaxError(stream, parent)

    pos = stream.pos
    kw = texts[pos] if kinds[pos] == TOK_KEYWORD else ""
    member: ast.Construct | None = None

    if kw == "const":
        member = _parseConst(stream, startTok, extAttrs, parent)
    elif kw == "stringifier":
        member = _parseStringifier(stream, startTok, extAttrs, parent)
    elif kw in ("readonly", "attribute"):
        member = _parseAttributeRest(stream, startTok, extAttrs, parent)
    else:
        member = _tryParseOperationMember(stream, startTok, extAttrs, parent)

    if member is not None:
        return member
    stream.pos = startTok
    return _parseSyntaxError(stream, parent)


def _parseNamespaceMember(stream: TokenStream, parent: ast.Construct) -> ast.Construct:
    """Parse a single `NamespaceMember` (`"readonly" Attribute | Const | Operation`)."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return _parseSyntaxError(stream, parent)

    pos = stream.pos
    kw = texts[pos] if kinds[pos] == TOK_KEYWORD else ""
    member: ast.Construct | None = None

    if kw == "readonly":
        member = _parseAttributeRest(stream, startTok, extAttrs, parent)
    elif kw == "const":
        member = _parseConst(stream, startTok, extAttrs, parent)
    else:
        member = _tryParseOperationMember(stream, startTok, extAttrs, parent)

    if member is not None:
        return member
    stream.pos = startTok
    return _parseSyntaxError(stream, parent)


def _parseDictionaryMember(stream: TokenStream, parent: ast.Construct) -> ast.Construct:
    """Parse a single `DictionaryMember` (`[ExtAttrs] ["required"] TypeWithExtAttrs Identifier [Default] ";"`)."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return _parseSyntaxError(stream, parent)

    requiredTok = -1
    if kinds[stream.pos] == TOK_KEYWORD and texts[stream.pos] == "required":
        requiredTok = stream.pos
        stream.pos += 1

    memberType = _parseType(stream, withExtAttrs=True, parent=None)
    if memberType is None:
        stream.pos = startTok
        return _parseSyntaxError(stream, parent)

    nameTok = stream.pos
    if kinds[nameTok] != TOK_IDENT:
        stream.pos = startTok
        return _parseSyntaxError(stream, parent)
    stream.pos = nameTok + 1

    default = _parseDefault(stream)
    _consumeSemicolon(stream)
    member = ast.DictionaryMember(
        stream,
        startTok,
        stream.pos,
        memberType=memberType,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        requiredTok=requiredTok,
        default=default,
        parent=parent,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, member)
    return member


def _parseInterfaceBody(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    *,
    partialTok: int,
    interfaceTok: int,
    mixinTok: int,
    ownerParent: ast.Construct | None = None,
) -> ast.Interface | None:
    """Parse `Identifier [Inheritance] "{" Member* "}" ";"` for `interface` or `interface mixin`."""
    kinds = stream.kinds
    texts = stream.texts
    nameTok = stream.pos
    if kinds[nameTok] != TOK_IDENT:
        return None
    stream.pos = nameTok + 1
    inheritance = _parseInheritance(stream)
    if kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != "{":
        return None
    stream.pos += 1

    iface = ast.Interface(
        stream,
        startTok,
        stream.pos,
        interfaceTok=interfaceTok,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        members=[],
        partialTok=partialTok,
        mixinTok=mixinTok,
        inheritance=inheritance,
        parent=ownerParent,
        extendedAttributes=extAttrs if ownerParent is None else None,
    )
    if ownerParent is None:
        _setExtAttrParent(extAttrs, iface)
    memberParent: ast.Construct = ownerParent if ownerParent is not None else iface

    parseMember = _parseMixinMember if mixinTok >= 0 else _parseInterfaceMember
    while stream.pos < stream.n:
        if kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "}":
            stream.pos += 1
            break
        iface.members.append(parseMember(stream, memberParent))
    _consumeSemicolon(stream, consumeTail=False)
    iface.endTok = stream.pos
    return iface


def _parseNamespace(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    *,
    partialTok: int,
    namespaceTok: int,
) -> ast.Namespace | None:
    """Parse `Identifier "{" NamespaceMember* "}" ";"`."""
    kinds = stream.kinds
    texts = stream.texts
    nameTok = stream.pos
    if kinds[nameTok] != TOK_IDENT:
        return None
    openBrace = nameTok + 1
    if kinds[openBrace] != TOK_PUNCT or texts[openBrace] != "{":
        return None
    stream.pos = openBrace + 1

    ns = ast.Namespace(
        stream,
        startTok,
        stream.pos,
        namespaceTok=namespaceTok,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        members=[],
        partialTok=partialTok,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, ns)
    while stream.pos < stream.n:
        if kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "}":
            stream.pos += 1
            break
        ns.members.append(_parseNamespaceMember(stream, ns))
    _consumeSemicolon(stream, consumeTail=False)
    ns.endTok = stream.pos
    return ns


def _parseDictionary(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    *,
    partialTok: int,
    dictionaryTok: int,
) -> ast.Dictionary | None:
    """Parse `Identifier [Inheritance] "{" DictionaryMember* "}" ";"`."""
    kinds = stream.kinds
    texts = stream.texts
    nameTok = stream.pos
    if kinds[nameTok] != TOK_IDENT:
        return None
    stream.pos = nameTok + 1
    inheritance = _parseInheritance(stream)
    if kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != "{":
        return None
    stream.pos += 1

    dct = ast.Dictionary(
        stream,
        startTok,
        stream.pos,
        dictionaryTok=dictionaryTok,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        members=[],
        partialTok=partialTok,
        inheritance=inheritance,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, dct)
    while stream.pos < stream.n:
        if kinds[stream.pos] == TOK_PUNCT and texts[stream.pos] == "}":
            stream.pos += 1
            break
        dct.members.append(_parseDictionaryMember(stream, dct))
    _consumeSemicolon(stream, consumeTail=False)
    dct.endTok = stream.pos
    return dct


def _parseEnum(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    enumTok: int,
) -> ast.Enum | None:
    """Parse `"enum" Identifier "{" String ("," String)* [","] "}" ";"`."""
    kinds = stream.kinds
    texts = stream.texts
    nameTok = enumTok + 1
    if kinds[nameTok] != TOK_IDENT:
        return None
    openBrace = nameTok + 1
    if kinds[openBrace] != TOK_PUNCT or texts[openBrace] != "{":
        return None
    pos = openBrace + 1
    valueToks: list[int] = []
    if kinds[pos] != TOK_STRING:
        return None
    while pos < stream.n:
        if kinds[pos] != TOK_STRING:
            return None
        valueToks.append(pos)
        pos += 1
        if kinds[pos] == TOK_PUNCT and texts[pos] == ",":
            pos += 1
            if kinds[pos] == TOK_PUNCT and texts[pos] == "}":
                break
            continue
        break
    if kinds[pos] != TOK_PUNCT or texts[pos] != "}":
        return None
    stream.pos = pos + 1
    _consumeSemicolon(stream, consumeTail=False)
    en = ast.Enum(
        stream,
        startTok,
        stream.pos,
        enumTok=enumTok,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        valueToks=valueToks,
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, en)
    return en


def _parseTypedef(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    typedefTok: int,
) -> ast.Typedef | None:
    """Parse `"typedef" TypeWithExtendedAttributes Identifier ";"`."""
    stream.pos = typedefTok + 1
    targetType = _parseType(stream, withExtAttrs=True, parent=None)
    if targetType is None:
        return None
    nameTok = stream.pos
    if stream.kinds[nameTok] != TOK_IDENT:
        return None
    stream.pos = nameTok + 1
    _consumeSemicolon(stream)
    td = ast.Typedef(
        stream,
        startTok,
        stream.pos,
        typedefTok=typedefTok,
        targetType=targetType,
        nameTok=nameTok,
        name=stripLeadingUnderscore(stream.texts[nameTok]),
        extendedAttributes=extAttrs,
    )
    _setExtAttrParent(extAttrs, td)
    return td


def _parseCallback(
    stream: TokenStream,
    startTok: int,
    extAttrs: ast.ExtendedAttributeList | None,
    callbackTok: int,
) -> ast.Callback | None:
    """Parse `"callback" (Interface | Mixin | Identifier "=" Type "(" [ArgumentList] ")" ";")`."""
    kinds = stream.kinds
    texts = stream.texts
    pos = callbackTok + 1

    # callback [partial] interface [mixin] ...
    if kinds[pos] == TOK_KEYWORD and texts[pos] in ("partial", "interface"):
        partialTok = -1
        if texts[pos] == "partial":
            partialTok = pos
            pos += 1
        if kinds[pos] != TOK_KEYWORD or texts[pos] != "interface":
            return None
        ifaceTok = pos
        pos += 1
        mixinTok = -1
        if kinds[pos] == TOK_KEYWORD and texts[pos] == "mixin":
            mixinTok = pos
            pos += 1
        stream.pos = pos
        # Pre-create callback so interface members get callback as their parent (matching widlparser).
        if kinds[pos] != TOK_IDENT:
            return None
        cbName = stripLeadingUnderscore(texts[pos])
        cb = ast.Callback(
            stream,
            startTok,
            pos,
            callbackTok=callbackTok,
            nameTok=pos,
            name=cbName,
            extendedAttributes=extAttrs,
        )
        _setExtAttrParent(extAttrs, cb)
        iface = _parseInterfaceBody(
            stream,
            ifaceTok if partialTok < 0 else partialTok,
            None,
            partialTok=partialTok,
            interfaceTok=ifaceTok,
            mixinTok=mixinTok,
            ownerParent=cb,
        )
        if iface is None:
            return None
        cb.interface = iface
        cb.endTok = iface.endTok
        return cb

    # callback Identifier "=" Type "(" [ArgumentList] ")" ";"
    if kinds[pos] != TOK_IDENT:
        return None
    nameTok = pos
    eqTok = nameTok + 1
    if kinds[eqTok] != TOK_PUNCT or texts[eqTok] != "=":
        return None
    stream.pos = eqTok + 1
    retType = _parseType(stream, withExtAttrs=False, parent=None)
    if retType is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != "(":
        return None
    stream.pos += 1
    args = _parseArgumentList(stream, None, allowEmpty=True)
    if args is None or kinds[stream.pos] != TOK_PUNCT or texts[stream.pos] != ")":
        return None
    closeParen = stream.pos
    args.closeParenTok = closeParen
    _checkVariadicArgs(stream, args)
    stream.pos = closeParen + 1
    _consumeSemicolon(stream)
    cb = ast.Callback(
        stream,
        startTok,
        stream.pos,
        callbackTok=callbackTok,
        nameTok=nameTok,
        name=stripLeadingUnderscore(texts[nameTok]),
        returnType=retType,
        arguments=args,
        extendedAttributes=extAttrs,
    )
    for arg in args.arguments:
        arg.parent = cb
    _setExtAttrParent(extAttrs, cb)
    return cb


def _parseTopLevel(stream: TokenStream) -> ast.Construct:
    """Parse a single top-level WebIDL definition, falling back to `SyntaxErrorConstruct`."""
    startTok = stream.pos
    kinds = stream.kinds
    texts = stream.texts

    extAttrs: ast.ExtendedAttributeList | None = None
    if kinds[startTok] == TOK_PUNCT and texts[startTok] == "[":
        extAttrs = _parseExtendedAttributeList(stream, None)
        if extAttrs is None:
            stream.pos = startTok
            return _parseSyntaxError(stream, None)

    pos = stream.pos
    kind = kinds[pos]
    tok = texts[pos]
    construct: ast.Construct | None = None

    if kind == TOK_KEYWORD:
        if tok == "callback":
            construct = _parseCallback(stream, startTok, extAttrs, pos)
        elif tok == "partial":
            nxt = pos + 1
            if kinds[nxt] == TOK_KEYWORD:
                ntok = texts[nxt]
                if ntok == "interface":
                    mixinTok = -1
                    after = nxt + 1
                    if kinds[after] == TOK_KEYWORD and texts[after] == "mixin":
                        mixinTok = after
                        after += 1
                    stream.pos = after
                    construct = _parseInterfaceBody(
                        stream,
                        startTok,
                        extAttrs,
                        partialTok=pos,
                        interfaceTok=nxt,
                        mixinTok=mixinTok,
                    )
                elif ntok == "namespace":
                    stream.pos = nxt + 1
                    construct = _parseNamespace(stream, startTok, extAttrs, partialTok=pos, namespaceTok=nxt)
                elif ntok == "dictionary":
                    stream.pos = nxt + 1
                    construct = _parseDictionary(stream, startTok, extAttrs, partialTok=pos, dictionaryTok=nxt)
        elif tok == "interface":
            mixinTok = -1
            after = pos + 1
            if kinds[after] == TOK_KEYWORD and texts[after] == "mixin":
                mixinTok = after
                after += 1
            stream.pos = after
            construct = _parseInterfaceBody(
                stream,
                startTok,
                extAttrs,
                partialTok=-1,
                interfaceTok=pos,
                mixinTok=mixinTok,
            )
        elif tok == "namespace":
            stream.pos = pos + 1
            construct = _parseNamespace(stream, startTok, extAttrs, partialTok=-1, namespaceTok=pos)
        elif tok == "dictionary":
            stream.pos = pos + 1
            construct = _parseDictionary(stream, startTok, extAttrs, partialTok=-1, dictionaryTok=pos)
        elif tok == "enum":
            construct = _parseEnum(stream, startTok, extAttrs, pos)
        elif tok == "typedef":
            construct = _parseTypedef(stream, startTok, extAttrs, pos)
        elif tok == "const" and extAttrs is None:
            construct = _parseConst(stream, startTok, None, None)

    elif kind == TOK_IDENT:
        kwPos = pos + 1
        if kinds[kwPos] == TOK_KEYWORD:
            kw = texts[kwPos]
            rhsPos = kwPos + 1
            if kw == "implements" and kinds[rhsPos] == TOK_IDENT:
                stream.pos = rhsPos + 1
                _consumeSemicolon(stream)
                impl = ast.ImplementsStatement(
                    stream,
                    startTok,
                    stream.pos,
                    nameTok=pos,
                    name=stripLeadingUnderscore(tok),
                    keywordTok=kwPos,
                    implementsTok=rhsPos,
                    implements=stripLeadingUnderscore(texts[rhsPos]),
                    extendedAttributes=extAttrs,
                )
                _setExtAttrParent(extAttrs, impl)
                construct = impl
            elif kw == "includes" and extAttrs is None and kinds[rhsPos] == TOK_IDENT:
                stream.pos = rhsPos + 1
                _consumeSemicolon(stream)
                construct = ast.IncludesStatement(
                    stream,
                    startTok,
                    stream.pos,
                    nameTok=pos,
                    name=stripLeadingUnderscore(tok),
                    keywordTok=kwPos,
                    includesTok=rhsPos,
                    includes=stripLeadingUnderscore(texts[rhsPos]),
                )

    if construct is not None:
        return construct
    stream.pos = startTok
    return _parseSyntaxError(stream, None)


def parseArgumentListText(argText: str, ui: IDLUIProtocol | None = None) -> ast.ArgumentList | None:
    """Try to parse `argText` as a non-empty WebIDL `ArgumentList` (used for method signature normalization)."""
    stripped = argText.strip()
    if not stripped or _BARE_ARG_NAMES_RE.match(stripped) is not None:
        return None
    stream = TokenStream(argText, ui)
    if stream.n == 0:
        return None
    args = _parseArgumentList(stream, None, allowEmpty=False)
    if args is None:
        return None
    if stream.pos != stream.n:
        trailing = stream.slice(stream.pos, stream.n)
        stream.reportError(f'Unexpected trailing tokens in WebIDL argument list: "{trailing}"')
        return None
    return args


class IDLParser:
    """Single-pass WebIDL parser with symbol table and indexed Bikeshed query helpers."""

    __slots__ = (
        "_constructsByName",
        "_methodsByName",
        "_typedMembersByFull",
        "_typedMembersByNoFor",
        "constructs",
        "symbolTable",
        "ui",
    )

    ui: IDLUIProtocol | None
    symbolTable: dict[str, ast.Construct]
    constructs: list[ast.Construct]
    _constructsByName: dict[str, list[ast.Construct]]
    _methodsByName: dict[str, list[ast.Construct]] | None
    _typedMembersByFull: dict[tuple[str, str, str], list[ast.Attribute | ast.DictionaryMember]] | None
    _typedMembersByNoFor: dict[tuple[str, str], list[ast.Attribute | ast.DictionaryMember]] | None

    def __init__(
        self,
        text: str | None = None,
        ui: IDLUIProtocol | None = None,
        symbolTable: dict[str, ast.Construct] | None = None,
    ) -> None:
        self.ui = ui
        self.symbolTable = symbolTable if symbolTable is not None else {}
        self.constructs = []
        self._constructsByName = {}
        self._methodsByName = None
        self._typedMembersByFull = None
        self._typedMembersByNoFor = None
        if text:
            self.parse(text)

    def reset(self) -> None:
        """Clear all parsed constructs and query indices."""
        self.constructs = []
        self._constructsByName = {}
        self._methodsByName = None
        self._typedMembersByFull = None
        self._typedMembersByNoFor = None

    def parse(self, text: str, ui: IDLUIProtocol | None = None) -> list[ast.Construct]:
        """Parse `text`, append constructs and register top-level symbols, and return the new constructs."""
        activeUi = ui if ui is not None else self.ui
        stream = TokenStream(text, activeUi)
        startIdx = len(self.constructs)
        constructsByName = self._constructsByName
        while stream.pos < stream.n:
            construct = _parseTopLevel(stream)
            self.constructs.append(construct)
            cname = construct.name
            if cname:
                bucket = constructsByName.get(cname)
                if bucket is None:
                    constructsByName[cname] = [construct]
                else:
                    bucket.append(construct)
                if isinstance(
                    construct,
                    (ast.Interface, ast.Namespace, ast.Dictionary, ast.Enum, ast.Typedef, ast.Callback),
                ):
                    existing = self.symbolTable.get(cname)
                    if isinstance(construct, ast.Dictionary) and isinstance(existing, ast.Dictionary):
                        if construct.partial:
                            existing.partials.append(construct)
                        elif existing.partial:
                            construct.partials.append(existing)
                            if existing.partials:
                                construct.partials.extend(existing.partials)
                                existing.partials.clear()
                            self.symbolTable[cname] = construct
                        else:
                            self.symbolTable[cname] = construct
                    elif (
                        isinstance(construct, (ast.Interface, ast.Namespace))
                        and construct.partial
                        and type(existing) is type(construct)
                        and not existing.partial
                    ):
                        pass
                    else:
                        self.symbolTable[cname] = construct
        self._methodsByName = None
        self._typedMembersByFull = None
        self._typedMembersByNoFor = None
        return self.constructs[startIdx:]

    def _getMethodsByName(self) -> dict[str, list[ast.Construct]]:
        if self._methodsByName is None:
            methodsByName: dict[str, list[ast.Construct]] = {}
            for construct in self.constructs:
                for member in construct:
                    if member.idlType == "method" and member.name:
                        bucket = methodsByName.get(member.name)
                        if bucket is None:
                            methodsByName[member.name] = [member]
                        else:
                            bucket.append(member)
            self._methodsByName = methodsByName
        return self._methodsByName

    def _ensureTypedMemberIndex(self) -> None:
        if self._typedMembersByFull is not None:
            return
        byFull: dict[tuple[str, str, str], list[ast.Attribute | ast.DictionaryMember]] = {}
        byNoFor: dict[tuple[str, str], list[ast.Attribute | ast.DictionaryMember]] = {}
        for construct in self.constructs:
            for member in construct:
                if isinstance(member, (ast.Attribute, ast.DictionaryMember)):
                    refType = member.idlType
                    mName = member.name
                    noForKey = (refType, mName)
                    bucket = byNoFor.get(noForKey)
                    if bucket is None:
                        byNoFor[noForKey] = [member]
                    else:
                        bucket.append(member)
                    parentName = member.parent.fullName if member.parent is not None else None
                    if parentName:
                        fullKey = (refType, mName, parentName)
                        fBucket = byFull.get(fullKey)
                        if fBucket is None:
                            byFull[fullKey] = [member]
                        else:
                            fBucket.append(member)
        self._typedMembersByFull = byFull
        self._typedMembersByNoFor = byNoFor

    def findTypedMembers(
        self,
        refType: str,
        memberName: str,
        containerName: str | None = None,
    ) -> list[ast.Attribute | ast.DictionaryMember]:
        """Find all `Attribute` or `DictionaryMember` AST nodes matching `(refType, memberName[, containerName])`."""
        self._ensureTypedMemberIndex()
        if containerName is not None:
            assert self._typedMembersByFull is not None
            return self._typedMembersByFull.get((refType, memberName, containerName), [])
        assert self._typedMembersByNoFor is not None
        return self._typedMembersByNoFor.get((refType, memberName), [])

    def __bool__(self) -> bool:
        return bool(self.constructs)

    def __len__(self) -> int:
        return len(self.constructs)

    def __iter__(self) -> t.Iterator[ast.Construct]:
        return iter(self.constructs)

    def find(self, name: str) -> ast.Construct | None:
        """Find the last parsed construct, member, or argument matching `name`."""
        if "(" in name:
            match = _STRIP_PARENS_RE.match(name)
            while match:
                name = match.group(1) + match.group(2)
                match = _STRIP_PARENS_RE.match(name)

        path: list[str] | None = None
        if "/" in name:
            path = name.split("/")
        elif "." in name:
            path = name.split(".")

        if path:
            constructName = path[0]
            memberName = path[1]
            argName = path[2] if len(path) > 2 else memberName
            for construct in reversed(self._constructsByName.get(constructName, ())):
                for member in reversed(construct):
                    if member.name == memberName:
                        if len(path) > 2:
                            arg = member.findArgument(argName)
                            if arg is not None:
                                return arg
                        else:
                            return member
                if len(path) == 2:
                    arg = construct.findArgument(argName, searchMembers=False)
                    if arg is not None:
                        return arg
            return None

        topMatches = self._constructsByName.get(name)
        if topMatches:
            return topMatches[-1]
        for construct in reversed(self.constructs):
            member = construct.findMember(name)
            if member is not None:
                return member
        for construct in reversed(self.constructs):
            arg = construct.findArgument(name)
            if arg is not None:
                return arg
        return None

    def findAll(self, name: str) -> list[ast.Construct]:
        """Find all constructs, members, or arguments matching `name`."""
        if "(" in name:
            match = _STRIP_PARENS_RE.match(name)
            while match:
                name = match.group(1) + match.group(2)
                match = _STRIP_PARENS_RE.match(name)

        path: list[str] | None = None
        if "/" in name:
            path = name.split("/")
        elif "." in name:
            path = name.split(".")

        result: list[ast.Construct] = []
        if path:
            constructName = path[0]
            memberName = path[1]
            argName = path[2] if len(path) > 2 else memberName
            for construct in self._constructsByName.get(constructName, ()):
                for member in construct:
                    if member.name == memberName:
                        if len(path) > 2:
                            arg = member.findArgument(argName)
                            if arg is not None:
                                result.append(arg)
                        else:
                            result.append(member)
                if len(path) == 2:
                    arg = construct.findArgument(argName, searchMembers=False)
                    if arg is not None:
                        result.append(arg)
            return result

        topMatches = self._constructsByName.get(name)
        if topMatches:
            result.extend(topMatches)
        for construct in self.constructs:
            result.extend(construct.findMembers(name))
        for construct in self.constructs:
            result.extend(construct.findArguments(name))
        return result

    def findMethods(self, methodText: str, ui: IDLUIProtocol | None = None) -> list[ast.Construct]:
        """Find all methods matching a WebIDL method specifier such as `Foo/bar(a, b)` or `bar()`."""
        match = _FIND_METHOD_RE.match(methodText)
        if not match:
            return []
        interfaceName, name, argText = match.groups()

        emptyArgs = False
        argumentNames: list[str] | None
        if argText is not None:
            parsedArgs = parseArgumentListText(argText, ui=ui if ui is not None else self.ui)
            if parsedArgs is not None:
                argText = parsedArgs.argumentNames[0]
            argumentNames = [arg.strip() for arg in argText.split(",") if arg.strip() != ""]
            if not argumentNames:
                emptyArgs = True
        else:
            argumentNames = None

        if interfaceName:
            for interface in self._constructsByName.get(interfaceName, ()):
                methods = interface.findMethods(name, argumentNames)
                if not methods and emptyArgs:
                    methods = interface.findMethods(name)
                if methods:
                    methods.reverse()
                    return methods
            return []

        candidates = self._getMethodsByName().get(name)
        if not candidates:
            return []
        if argumentNames is None:
            return list(reversed(candidates))
        if not emptyArgs:
            result = [m for m in candidates if m.matchesArgumentNames(argumentNames)]
        else:
            # `_getMethodsByName()` walks `self.constructs` in order, so all methods belonging
            # to the same container object are contiguous in `candidates` (distinct `partial
            # interface` blocks are separate container objects and intentionally form separate groups).
            result = []
            i = 0
            n = len(candidates)
            while i < n:
                parent = candidates[i].parent
                j = i + 1
                while j < n and candidates[j].parent is parent:
                    j += 1
                group = candidates[i:j]
                matched = [m for m in group if m.matchesArgumentNames(argumentNames)]
                result.extend(matched or group)
                i = j
        if result:
            result.reverse()
            return result

        # Fallback: matches widlparser behavior when `name` exists as a method even with mismatched args.
        return [candidates[-1]]

    def normalizedMethodNames(
        self,
        methodText: str,
        interfaceName: str | None = None,
        ui: IDLUIProtocol | None = None,
    ) -> list[str]:
        """Return all possible normalized linking names for a WebIDL method signature."""
        argumentNames: list[str] | None
        match = _METHOD_SIG_RE.match(methodText)
        if match:
            parsedArgs = parseArgumentListText(match.group(2), ui=ui if ui is not None else self.ui)
            if parsedArgs is not None:
                prefix = match.group(1).strip()
                return [f"{prefix}({argName})" for argName in parsedArgs.argumentNames]
            name = match.group(1).strip() + match.group(3)
            argumentNames = [arg.strip() for arg in match.group(2).split(",")]
        else:
            name = methodText
            argumentNames = None

        if interfaceName:
            topMatches = self._constructsByName.get(interfaceName)
            if topMatches:
                for iface in reversed(topMatches):
                    methods = iface.findMethods(name, argumentNames)
                    if methods:
                        return list(itertools.chain.from_iterable(m.methodNames for m in methods))
            return [f"{name}({', '.join(argumentNames or [])})"]

        candidates = self._getMethodsByName().get(name)
        if candidates:
            # Relies on `_getMethodsByName()` keeping each container's methods contiguous so
            # we return all overloads from the first matching container object.
            if argumentNames is None:
                firstParent = candidates[0].parent
                matched = [m for m in candidates if m.parent is firstParent]
                return list(itertools.chain.from_iterable(m.methodNames for m in matched))
            matchedParent: ast.Construct | None = None
            matched = []
            for cand in candidates:
                if matchedParent is not None and cand.parent is not matchedParent:
                    break
                if cand.matchesArgumentNames(argumentNames):
                    matchedParent = cand.parent
                    matched.append(cand)
            if matched:
                return list(itertools.chain.from_iterable(m.methodNames for m in matched))
            return candidates[-1].methodNames

        return [f"{name}({', '.join(argumentNames or [])})"]
