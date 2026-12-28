from __future__ import annotations

import itertools

from .. import t
from .tokenizer import NO_TOK, TokenStream

if t.TYPE_CHECKING:
    from typing import Literal

    type IdlTypeKind = Literal[0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
    type ExtAttrKind = Literal[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    type IdlConstructType = Literal[
        "argument",
        "async-iterable",
        "attribute",
        "callback",
        "const",
        "constructor",
        "dict-member",
        "dictionary",
        "enum",
        "extended-attribute",
        "implements",
        "includes",
        "interface",
        "iterable",
        "maplike",
        "method",
        "namespace",
        "setlike",
        "stringifier",
        "typedef",
        "unknown",
    ]

# IdlType kind constants
TYPE_PRIMITIVE: Literal[0] = 0
TYPE_STRING: Literal[1] = 1
TYPE_BUFFER: Literal[2] = 2
TYPE_OBJECT: Literal[3] = 3
TYPE_ANY: Literal[4] = 4
TYPE_NAMED: Literal[5] = 5
TYPE_SEQUENCE: Literal[6] = 6
TYPE_PROMISE: Literal[7] = 7
TYPE_RECORD: Literal[8] = 8
TYPE_UNION: Literal[9] = 9

# ExtendedAttribute kind constants
EXT_NO_ARGS: Literal[0] = 0
EXT_ARG_LIST: Literal[1] = 1
EXT_IDENT: Literal[2] = 2
EXT_IDENT_LIST: Literal[3] = 3
EXT_NAMED_ARG_LIST: Literal[4] = 4
EXT_TYPE_PAIR: Literal[5] = 5
EXT_STRING: Literal[6] = 6
EXT_INT: Literal[7] = 7
EXT_DECIMAL: Literal[8] = 8
EXT_INT_LIST: Literal[9] = 9
EXT_UNKNOWN: Literal[10] = 10


class IdlType:
    """Compact unified AST node for all WebIDL types (single, generic, union, const)."""

    __slots__ = (
        "baseEndTok",
        "endTok",
        "extAttrs",
        "innerStartTok",
        "innerType",
        "keyTok",
        "kind",
        "name",
        "startTok",
        "stream",
        "unionMembers",
    )

    def __init__(
        self,
        stream: TokenStream,
        kind: IdlTypeKind,
        startTok: int,
        *,
        innerStartTok: int,
        baseEndTok: int,
        endTok: int,
        extAttrs: ExtendedAttributeList | None = None,
        name: str | None = None,
        keyTok: int = NO_TOK,
        innerType: IdlType | None = None,
        unionMembers: list[IdlType] | None = None,
    ) -> None:
        self.stream = stream
        self.kind = kind
        self.startTok = startTok
        self.innerStartTok = innerStartTok
        self.baseEndTok = baseEndTok
        self.endTok = endTok
        self.extAttrs = extAttrs
        self.name = name
        self.keyTok = keyTok
        self.innerType = innerType
        self.unionMembers = unionMembers

    @property
    def nullable(self) -> bool:
        """Return True if this type has a trailing `?` nullable suffix."""
        return self.endTok > self.baseEndTok and self.stream.texts[self.endTok - 1] == "?"

    @property
    def suffixText(self) -> str:
        """Return any trailing `?` / `[]` type suffix text."""
        if self.endTok > self.baseEndTok:
            return self.stream.slice(self.baseEndTok, self.endTok)
        return ""

    @property
    def unattributedText(self) -> str:
        """Return the type text without leading extended attributes (e.g. for `bs-type`)."""
        return self.stream.slice(self.innerStartTok, self.endTok)

    @property
    def unattributedNonNullText(self) -> str:
        """Return the type text without leading extended attributes or a trailing `?`."""
        endTok = self.endTok - 1 if self.nullable else self.endTok
        return self.stream.slice(self.innerStartTok, endTok)

    @property
    def typeNames(self) -> list[str]:
        """Return top-level and flattened-union named type identifiers referenced directly by this type."""
        if self.kind == TYPE_NAMED:
            return [self.name] if self.name is not None else []
        if self.kind == TYPE_UNION and self.unionMembers is not None:
            names: list[str] = []
            for member in self.unionMembers:
                names.extend(member.typeNames)
            return names
        return []

    def iterReferencedTypeNames(self) -> t.Iterator[str]:
        """Yield every named type identifier referenced anywhere within this type (including inside generics and unions)."""
        if self.kind == TYPE_NAMED:
            if self.name is not None:
                yield self.name
        elif self.innerType is not None:
            yield from self.innerType.iterReferencedTypeNames()
        elif self.unionMembers is not None:
            for member in self.unionMembers:
                yield from member.iterReferencedTypeNames()

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class DefaultValue:
    """Default value production (`= ConstValue | = String | = [] | = {}`)."""

    __slots__ = ("endTok", "startTok", "stream")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok

    @property
    def valueText(self) -> str:
        """Return normalized RHS value text (without leading `=`, collapsing `[...]` / `{...}` to `[]` / `{}`)."""
        value = str(self).split("=", 1)[1].strip()
        if value.startswith("["):
            return "[]"
        if value.startswith("{"):
            return "{}"
        return value

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class Inheritance:
    """Inheritance clause (`: Base [, LegacyBase...]`)."""

    __slots__ = ("base", "baseTok", "endTok", "extraBaseToks", "startTok", "stream")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        baseTok: int,
        base: str,
        extraBaseToks: list[int] | None = None,
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok
        self.baseTok = baseTok
        self.base = base
        self.extraBaseToks = extraBaseToks

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class ArgumentList:
    """Comma-separated list of WebIDL `Argument` constructs."""

    __slots__ = ("arguments", "closeParenTok", "endTok", "startTok", "stream")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        arguments: list[Argument],
        closeParenTok: int = NO_TOK,
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok
        self.arguments = arguments
        self.closeParenTok = closeParenTok

    @property
    def argumentNames(self) -> list[str]:
        """Return all valid normalized argument-name lists (full list plus trailing-optional/variadic omissions)."""
        if not self.arguments:
            return [""]
        args = list(self.arguments)
        names: list[str] = []
        full = ", ".join(f"...{arg.name}" if arg.variadic else arg.name for arg in args if arg.name)
        names.append(full)
        while args and (args[-1].optional or args[-1].variadic):
            args.pop()
            names.append(", ".join(arg.name for arg in args if arg.name))
        return names

    def matchesNames(self, argumentNames: t.Sequence[str]) -> bool:
        """Check whether `argumentNames` matches this argument list (allowing omitted optional/variadic args)."""
        for name, arg in itertools.zip_longest(argumentNames, self.arguments, fillvalue=None):
            if name:
                if arg is None:
                    return False
                if arg.variadic and name.startswith("..."):
                    if arg.name != name[3:]:
                        return False
                elif arg.name != name:
                    return False
            elif arg is not None and arg.required:
                return False
        return True

    def __bool__(self) -> bool:
        return bool(self.arguments)

    def __len__(self) -> int:
        return len(self.arguments)

    def __iter__(self) -> t.Iterator[Argument]:
        return iter(self.arguments)

    def __getitem__(self, idx: int) -> Argument:
        return self.arguments[idx]

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class ExtendedAttributeList:
    """Bracketed list of WebIDL extended attributes (`[Attr1, Attr2]`)."""

    __slots__ = ("attributes", "endTok", "startTok", "stream")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        attributes: list[ExtendedAttribute],
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok
        self.attributes = attributes

    def __len__(self) -> int:
        return len(self.attributes)

    def __iter__(self) -> t.Iterator[ExtendedAttribute]:
        return iter(self.attributes)

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class TargetInfoFields(t.NamedTuple):
    """Summary fields for `attribute-info` and `dict-member-info` spans."""

    type: str
    nullable: bool
    readonly: bool
    default: str | None = None


class Construct:
    """Base class for all WebIDL constructs."""

    __slots__ = ("endTok", "extendedAttributes", "nameTok", "parent", "startTok", "stream")

    _IDL_TYPE: t.ClassVar[IdlConstructType] = "unknown"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int = NO_TOK,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok
        self.nameTok = nameTok
        self.parent = parent
        self.extendedAttributes = extendedAttributes

    @property
    def idlType(self) -> IdlConstructType:
        return self._IDL_TYPE

    @property
    def name(self) -> str | None:
        return None

    @property
    def methodName(self) -> str | None:
        return None

    @property
    def methodNames(self) -> list[str]:
        return []

    @property
    def linkingTexts(self) -> list[str]:
        """Return all canonical linking texts for a method-ish construct (including constructor aliases)."""
        return self.methodNames

    @property
    def argumentForValues(self) -> list[str]:
        """Return canonical `Interface/method(...)` `for` values for this construct's arguments."""
        if self.parent is None or not self.parent.name:
            return []
        parentName = self.parent.name
        return [f"{parentName}/{meth}" for meth in self.linkingTexts]

    @property
    def normalName(self) -> str | None:
        return self.methodName if self.methodName else self.name

    @property
    def fullName(self) -> str | None:
        nn = self.normalName
        if not nn:
            return None
        if self.parent is not None and self.parent.fullName:
            return f"{self.parent.fullName}/{nn}"
        return nn

    @property
    def arguments(self) -> ArgumentList | None:
        return None

    @property
    def constructors(self) -> list[ExtendedAttribute]:
        if self.extendedAttributes is None:
            return []
        return [ea for ea in self.extendedAttributes.attributes if ea.idlType == "constructor"]

    def __iter__(self) -> t.Iterator[Construct]:
        return iter(())

    def __reversed__(self) -> t.Iterator[Construct]:
        return iter(())

    def findMember(self, name: str) -> Construct | None:
        del name
        return None

    def findMembers(self, name: str) -> list[Construct]:
        del name
        return []

    def findMethod(self, name: str, argumentNames: t.Sequence[str] | None = None) -> Construct | None:
        del name, argumentNames
        return None

    def findMethods(self, name: str, argumentNames: t.Sequence[str] | None = None) -> list[Construct]:
        del name, argumentNames
        return []

    def findArgument(self, name: str, searchMembers: bool = True) -> Argument | None:
        del searchMembers
        args = self.arguments
        if args is not None:
            for arg in args.arguments:
                if arg.name == name:
                    return arg
        return None

    def findArguments(self, name: str, searchMembers: bool = True) -> list[Argument]:
        del searchMembers
        args = self.arguments
        if args is not None:
            return [arg for arg in args.arguments if arg.name == name]
        return []

    def matchesArgumentNames(self, argumentNames: t.Sequence[str]) -> bool:
        args = self.arguments
        if args:
            return args.matchesNames(argumentNames)
        return not argumentNames

    @property
    def lineNum(self) -> str | None:
        """Return formatted source line number at the start of this construct, if available."""
        return self.stream.formatLineAt(self.startTok)

    @property
    def nameLineNum(self) -> str | None:
        """Return formatted source line number at this construct's identifier token (falling back to startTok)."""
        return self.stream.formatLineAt(self.nameTok if self.nameTok != NO_TOK else self.startTok)

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class _NamedConstruct(Construct):
    """Base class for WebIDL constructs that always carry an identifier name."""

    __slots__ = ("_name",)

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        name: str,
        nameTok: int = NO_TOK,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self._name = name

    @property
    def name(self) -> str:
        return self._name


class ExtendedAttribute(Construct):
    """Single WebIDL extended attribute (all 10 standard forms plus unknown fallback)."""

    __slots__ = (
        "_arguments",
        "attrTok",
        "attribute",
        "keyType",
        "kind",
        "value",
        "valueToks",
        "valueType",
    )

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        kind: ExtAttrKind,
        *,
        parent: Construct | None = None,
        attrTok: int = NO_TOK,
        attribute: str | None = None,
        valueToks: list[int] | None = None,
        value: str | None = None,
        arguments: ArgumentList | None = None,
        keyType: IdlType | None = None,
        valueType: IdlType | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent)
        self.kind = kind
        self.attrTok = attrTok
        self.attribute = attribute
        self.valueToks = valueToks
        self.value = value
        self._arguments = arguments
        self.keyType = keyType
        self.valueType = valueType

    @property
    def idlType(self) -> IdlConstructType:
        if self.kind in (EXT_NO_ARGS, EXT_ARG_LIST):
            return "constructor" if self.attribute == "Constructor" else "extended-attribute"
        if self.kind in (
            EXT_IDENT,
            EXT_STRING,
            EXT_INT,
            EXT_DECIMAL,
            EXT_IDENT_LIST,
            EXT_INT_LIST,
            EXT_NAMED_ARG_LIST,
        ):
            return (
                "constructor"
                if self.attribute in ("LegacyFactoryFunction", "NamedConstructor")
                else "extended-attribute"
            )
        return "extended-attribute"

    @property
    def name(self) -> str | None:
        if self.idlType == "constructor":
            if self.kind in (EXT_NO_ARGS, EXT_ARG_LIST):
                return self.parent.name if self.parent is not None else None
            return self.value
        return self.attribute

    @property
    def methodName(self) -> str | None:
        if self.idlType != "constructor":
            return None
        if self.kind == EXT_NO_ARGS:
            parentName = self.parent.name if self.parent is not None else ""
            return f"{parentName}()"
        if self.kind == EXT_ARG_LIST:
            parentName = self.parent.name if self.parent is not None else ""
            argStr = self._arguments.argumentNames[0] if self._arguments else ""
            return f"{parentName}({argStr})"
        if self.kind == EXT_NAMED_ARG_LIST:
            argStr = self._arguments.argumentNames[0] if self._arguments else ""
            return f"{self.value}({argStr})"
        return f"{self.value}()"

    @property
    def methodNames(self) -> list[str]:
        if self.idlType != "constructor":
            return []
        if self.kind in (EXT_NO_ARGS, EXT_ARG_LIST):
            prefix = self.parent.name if self.parent is not None and self.parent.name else ""
        else:
            prefix = self.value or ""
        if self._arguments:
            return [f"{prefix}({argStr})" for argStr in self._arguments.argumentNames]
        return [f"{prefix}()"]

    @property
    def normalName(self) -> str | None:
        if self.idlType == "constructor":
            return self.methodName
        return self.attribute

    @property
    def arguments(self) -> ArgumentList | None:
        return self._arguments


class Argument(_NamedConstruct):
    """WebIDL operation / callback / extended-attribute argument."""

    __slots__ = ("default", "optional", "type", "variadic")

    _IDL_TYPE = "argument"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        argType: IdlType,
        nameTok: int,
        name: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
        optional: bool = False,
        variadic: bool = False,
        default: DefaultValue | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = argType
        self.optional = optional
        self.variadic = variadic
        self.default = default

    @property
    def required(self) -> bool:
        return not self.optional and not self.variadic


class Const(_NamedConstruct):
    """WebIDL `const` construct (interface/mixin/namespace member or legacy top-level)."""

    __slots__ = ("type",)

    _IDL_TYPE = "const"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        constType: IdlType,
        nameTok: int,
        name: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = constType


class Attribute(_NamedConstruct):
    """WebIDL attribute member (regular, mixin, readonly, inherit, static, or stringifier)."""

    __slots__ = (
        "isStatic",
        "readonly",
        "staticClashes",
        "stringifierTok",
        "type",
    )

    _IDL_TYPE = "attribute"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        attrType: IdlType,
        nameTok: int,
        name: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
        readonly: bool = False,
        isStatic: bool = False,
        stringifierTok: int = NO_TOK,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = attrType
        self.readonly = readonly
        self.isStatic = isStatic
        self.staticClashes = False
        self.stringifierTok = stringifierTok

    @property
    def linkingTexts(self) -> list[str]:
        """Return canonical linking texts for this attribute (adding or switching to `static ` when static)."""
        if not self.isStatic:
            return [self.name]
        staticName = f"static {self.name}"
        return [staticName] if self.staticClashes else [self.name, staticName]

    @property
    def normalName(self) -> str:
        return f"static {self.name}" if self.staticClashes else self.name

    def targetInfoFields(self) -> TargetInfoFields:
        """Return `TargetInfoFields` for `attribute-info` spans."""
        return TargetInfoFields(
            type=self.type.unattributedNonNullText.strip(),
            nullable=self.type.nullable,
            readonly=self.readonly,
        )


class Operation(Construct):
    """WebIDL operation member (regular, special, static, stringifier, or constructor)."""

    __slots__ = (
        "_arguments",
        "_idlType",
        "_name",
        "isConstructor",
        "isStatic",
        "returnType",
        "specialToks",
        "staticClashes",
        "stringifierTok",
    )

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        idlType: IdlConstructType = "method",
        name: str | None = None,
        nameTok: int = NO_TOK,
        returnType: IdlType | None = None,
        arguments: ArgumentList | None = None,
        specialToks: list[int] | None = None,
        stringifierTok: int = NO_TOK,
        isConstructor: bool = False,
        isStatic: bool = False,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self._idlType = idlType
        self._name = name
        self.returnType = returnType
        self._arguments = arguments
        self.specialToks = specialToks
        self.stringifierTok = stringifierTok
        self.isConstructor = isConstructor
        self.isStatic = isStatic
        self.staticClashes = False

    @property
    def idlType(self) -> IdlConstructType:
        return self._idlType

    @property
    def name(self) -> str | None:
        return self._name

    @property
    def arguments(self) -> ArgumentList | None:
        return self._arguments

    @property
    def methodName(self) -> str | None:
        if self._arguments is None:
            return None
        prefix = f"{self._name}(" if self._name else "("
        return f"{prefix}{self._arguments.argumentNames[0]})"

    @property
    def methodNames(self) -> list[str]:
        if self._arguments is None:
            return []
        prefix = self._name or ""
        return [f"{prefix}({argName})" for argName in self._arguments.argumentNames]

    @property
    def normalName(self) -> str | None:
        base = self.methodName if self.methodName else self._name
        if base is not None and self.staticClashes:
            return f"static {base}"
        return base

    @property
    def linkingTexts(self) -> list[str]:
        """
        Return all canonical linking texts for this operation.
        The full linking text is "foo(bar, baz)"; beyond that, any optional
        or variadic arguments can be omitted, constructors also include
        the owning interface's name before each `constructor(...)` variant,
        and static operations append `static `-prefixed variants (or emit only
        those when `staticClashes` is set).
        """
        args = self._arguments.arguments if self._arguments is not None else []
        methodName = t.cast(str, self._name)
        isCtor = self.isConstructor
        parentName = t.cast(str, self.parent.name) if isCtor and self.parent is not None else ""

        texts: list[str]
        if not args:
            texts = [f"{parentName}()", "constructor()"] if isCtor else [f"{methodName}()"]
        else:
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
                texts = [f"{parentName}({fullArgStr})", fullName] if isCtor else [fullName]
            else:
                texts = []
                prefixes = [methodName, parentName] if isCtor else [methodName]
                for i in range(optStart, len(args)):
                    argText = ", ".join(arg.name for arg in args[:i])
                    for prefix in prefixes:
                        texts.append(f"{prefix}({argText})")

                texts.append(fullName)
                if isCtor:
                    texts.append(f"{parentName}({fullArgStr})")
                texts.reverse()

        if self.isStatic:
            staticTexts = [f"static {text}" for text in texts]
            return staticTexts if self.staticClashes else [*texts, *staticTexts]
        return texts


class IterableMember(Construct):
    """WebIDL `iterable`, `legacyiterable`, or `async_iterable` interface member."""

    __slots__ = ("_arguments", "isAsync", "keyType", "keywordTok", "type", "valueType")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        keywordTok: int,
        isAsync: bool = False,
        singleType: IdlType | None = None,
        keyType: IdlType | None = None,
        valueType: IdlType | None = None,
        arguments: ArgumentList | None = None,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent, extendedAttributes=extendedAttributes)
        self.keywordTok = keywordTok
        self.isAsync = isAsync
        self.type = singleType
        self.keyType = keyType
        self.valueType = valueType
        self._arguments = arguments

    @property
    def idlType(self) -> IdlConstructType:
        return "async-iterable" if self.isAsync else "iterable"

    @property
    def name(self) -> str:
        return "__async_iterable__" if self.isAsync else "__iterable__"

    @property
    def arguments(self) -> ArgumentList | None:
        return self._arguments


class MaplikeMember(Construct):
    """WebIDL `[readonly] maplike<K, V>` interface member."""

    __slots__ = ("keyType", "keywordTok", "readonly", "valueType")

    _IDL_TYPE = "maplike"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        keywordTok: int,
        keyType: IdlType,
        valueType: IdlType,
        readonly: bool = False,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent, extendedAttributes=extendedAttributes)
        self.keywordTok = keywordTok
        self.keyType = keyType
        self.valueType = valueType
        self.readonly = readonly

    @property
    def name(self) -> str:
        return "__maplike__"


class SetlikeMember(Construct):
    """WebIDL `[readonly] setlike<T>` interface member."""

    __slots__ = ("keywordTok", "readonly", "type")

    _IDL_TYPE = "setlike"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        keywordTok: int,
        elemType: IdlType,
        readonly: bool = False,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent, extendedAttributes=extendedAttributes)
        self.keywordTok = keywordTok
        self.type = elemType
        self.readonly = readonly

    @property
    def name(self) -> str:
        return "__setlike__"


class DictionaryMember(_NamedConstruct):
    """WebIDL dictionary member (`[ExtAttrs] [required] TypeWithExtAttrs Name [Default] ;`)."""

    __slots__ = ("default", "required", "type")

    _IDL_TYPE = "dict-member"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        memberType: IdlType,
        nameTok: int,
        name: str,
        required: bool = False,
        default: DefaultValue | None = None,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = memberType
        self.required = required
        self.default = default

    def targetInfoFields(self) -> TargetInfoFields:
        """Return `TargetInfoFields` for `dict-member-info` spans."""
        defaultText = self.default.valueText if self.default is not None else None
        return TargetInfoFields(
            type=self.type.unattributedNonNullText.strip(),
            nullable=self.type.nullable,
            readonly=False,
            default=defaultText,
        )


class _ContainerConstruct(_NamedConstruct):
    """Shared member-query helpers for Interface, Namespace, and Dictionary."""

    __slots__ = ("members",)

    members: list[Construct]

    def __len__(self) -> int:
        return len(self.members)

    def __iter__(self) -> t.Iterator[Construct]:
        return iter(self.members)

    def __reversed__(self) -> t.Iterator[Construct]:
        return reversed(self.members)

    def findMember(self, name: str) -> Construct | None:
        for member in reversed(self.members):
            if member.name == name:
                return member
        return None

    def findMembers(self, name: str) -> list[Construct]:
        return [member for member in self.members if member.name == name]

    def findMethod(self, name: str, argumentNames: t.Sequence[str] | None = None) -> Construct | None:
        for member in reversed(self.members):
            if (
                member.idlType == "method"
                and member.name == name
                and (argumentNames is None or member.matchesArgumentNames(argumentNames))
            ):
                return member
        return None

    def findMethods(self, name: str, argumentNames: t.Sequence[str] | None = None) -> list[Construct]:
        return [
            member
            for member in self.members
            if member.idlType == "method"
            and member.name == name
            and (argumentNames is None or member.matchesArgumentNames(argumentNames))
        ]

    def findArgument(self, name: str, searchMembers: bool = True) -> Argument | None:
        if searchMembers:
            for member in reversed(self.members):
                arg = member.findArgument(name)
                if arg is not None:
                    return arg
        return None

    def findArguments(self, name: str, searchMembers: bool = True) -> list[Argument]:
        if not searchMembers:
            return []
        result: list[Argument] = []
        for member in self.members:
            result.extend(member.findArguments(name))
        return result


class Interface(_ContainerConstruct):
    """WebIDL `interface` or `interface mixin` construct."""

    __slots__ = (
        "inheritance",
        "isMixin",
        "partial",
    )

    _IDL_TYPE = "interface"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        members: list[Construct],
        partial: bool = False,
        isMixin: bool = False,
        inheritance: Inheritance | None = None,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.partial = partial
        self.isMixin = isMixin
        self.inheritance = inheritance
        self.members = [*self.constructors, *members]


class Namespace(_ContainerConstruct):
    """WebIDL `namespace` construct."""

    __slots__ = ("partial",)

    _IDL_TYPE = "namespace"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        members: list[Construct],
        partial: bool = False,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.partial = partial
        self.members = members


class Dictionary(_ContainerConstruct):
    """WebIDL `dictionary` construct."""

    __slots__ = ("inheritance", "partial", "partials")

    _IDL_TYPE = "dictionary"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        members: list[Construct],
        partial: bool = False,
        inheritance: Inheritance | None = None,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.partial = partial
        self.inheritance = inheritance
        self.members = members
        self.partials: list[Dictionary] = []

    def hasRequiredMembers(
        self,
        symbolTable: t.Mapping[str, Construct],
        _seen: set[str] | None = None,
        *,
        unknownIsRequired: bool = False,
    ) -> bool:
        """
        Return True if this dictionary (including any linked partial dictionaries) or any
        ancestor dictionary has a `required` member.

        When `unknownIsRequired=True`, also returns True if the base definition is missing
        (a `partial`-only dictionary or an external inherited base not in `symbolTable`),
        avoiding false-positive "must be marked optional" errors.
        """
        if self.partial:
            canonical = symbolTable.get(self._name)
            if isinstance(canonical, Dictionary) and canonical is not self:
                return canonical.hasRequiredMembers(symbolTable, _seen, unknownIsRequired=unknownIsRequired)
        for member in self.members:
            if isinstance(member, DictionaryMember) and member.required:
                return True
        for partialDict in self.partials:
            for member in partialDict.members:
                if isinstance(member, DictionaryMember) and member.required:
                    return True
        if self.partial:
            return unknownIsRequired
        if self.inheritance is None:
            return False
        seen = _seen if _seen is not None else {self._name}
        baseName = self.inheritance.base
        if baseName in seen:
            return False
        base = symbolTable.get(baseName)
        if isinstance(base, Dictionary):
            seen.add(baseName)
            return base.hasRequiredMembers(symbolTable, seen, unknownIsRequired=unknownIsRequired)
        return unknownIsRequired


class Enum(_NamedConstruct):
    """WebIDL `enum` construct."""

    __slots__ = ("valueToks",)

    _IDL_TYPE = "enum"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        valueToks: list[int],
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.valueToks = valueToks


class Typedef(_NamedConstruct):
    """WebIDL `typedef` construct."""

    __slots__ = ("type",)

    _IDL_TYPE = "typedef"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        targetType: IdlType,
        nameTok: int,
        name: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = targetType


class Callback(_NamedConstruct):
    """WebIDL `callback` function or `callback interface` construct."""

    __slots__ = ("_arguments", "interface", "returnType")

    _IDL_TYPE = "callback"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        returnType: IdlType | None = None,
        arguments: ArgumentList | None = None,
        interface: Interface | None = None,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.returnType = returnType
        self._arguments = arguments
        self.interface = interface

    @property
    def arguments(self) -> ArgumentList | None:
        return self._arguments

    def __len__(self) -> int:
        return len(self.interface.members) if self.interface is not None else 0

    def __iter__(self) -> t.Iterator[Construct]:
        if self.interface is not None:
            return iter(self.interface.members)
        return iter(())

    def __reversed__(self) -> t.Iterator[Construct]:
        if self.interface is not None:
            return reversed(self.interface.members)
        return iter(())

    def findMember(self, name: str) -> Construct | None:
        return self.interface.findMember(name) if self.interface is not None else None

    def findMembers(self, name: str) -> list[Construct]:
        return self.interface.findMembers(name) if self.interface is not None else []

    def findMethod(self, name: str, argumentNames: t.Sequence[str] | None = None) -> Construct | None:
        return self.interface.findMethod(name, argumentNames) if self.interface is not None else None

    def findMethods(self, name: str, argumentNames: t.Sequence[str] | None = None) -> list[Construct]:
        return self.interface.findMethods(name, argumentNames) if self.interface is not None else []

    def findArgument(self, name: str, searchMembers: bool = True) -> Argument | None:
        arg = super().findArgument(name, False)
        if arg is not None:
            return arg
        if self.interface is not None and searchMembers:
            return self.interface.findArgument(name, True)
        return None

    def findArguments(self, name: str, searchMembers: bool = True) -> list[Argument]:
        result = super().findArguments(name, False)
        if self.interface is not None and searchMembers:
            result.extend(self.interface.findArguments(name, True))
        return result


class ImplementsStatement(_NamedConstruct):
    """Legacy WebIDL `A implements B;` statement."""

    __slots__ = ("implements", "implementsTok")

    _IDL_TYPE = "implements"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        implementsTok: int,
        implements: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.implementsTok = implementsTok
        self.implements = implements


class IncludesStatement(_NamedConstruct):
    """WebIDL `A includes B;` statement."""

    __slots__ = ("includes", "includesTok")

    _IDL_TYPE = "includes"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        includesTok: int,
        includes: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            name=name,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.includesTok = includesTok
        self.includes = includes


class SyntaxErrorConstruct(Construct):
    """Captures unrecognized tokens skipped during WebIDL error recovery."""

    __slots__ = ()

    _IDL_TYPE = "unknown"
