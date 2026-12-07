from __future__ import annotations

import itertools

from .. import t
from .tokenizer import TokenStream

# IdlType kind constants
TYPE_PRIMITIVE = 0
TYPE_STRING = 1
TYPE_BUFFER = 2
TYPE_OBJECT = 3
TYPE_ANY = 4
TYPE_NAMED = 5
TYPE_SEQUENCE = 6
TYPE_PROMISE = 7
TYPE_RECORD = 8
TYPE_UNION = 9

# ExtendedAttribute kind constants
EXT_NO_ARGS = 0
EXT_ARG_LIST = 1
EXT_IDENT = 2
EXT_IDENT_LIST = 3
EXT_NAMED_ARG_LIST = 4
EXT_TYPE_PAIR = 5
EXT_STRING = 6
EXT_INT = 7
EXT_DECIMAL = 8
EXT_INT_LIST = 9
EXT_UNKNOWN = 10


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
        kind: int,
        startTok: int,
        *,
        innerStartTok: int,
        baseEndTok: int,
        endTok: int,
        extAttrs: ExtendedAttributeList | None = None,
        name: str | None = None,
        keyTok: int = -1,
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

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


class DefaultValue:
    """Default value production (`= ConstValue | = String | = [] | = {}`)."""

    __slots__ = ("endTok", "isKeyword", "startTok", "stream", "valueTok")

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        valueTok: int = -1,
        isKeyword: bool = False,
    ) -> None:
        self.stream = stream
        self.startTok = startTok
        self.endTok = endTok
        self.valueTok = valueTok
        self.isKeyword = isKeyword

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
        closeParenTok: int = -1,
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

    idlType: str = "unknown"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int = -1,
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
    def name(self) -> str | None:
        return None

    @property
    def methodName(self) -> str | None:
        return None

    @property
    def methodNames(self) -> list[str]:
        return []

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
        return self.stream.formatLineAt(self.nameTok if self.nameTok >= 0 else self.startTok)

    def __str__(self) -> str:
        return self.stream.slice(self.startTok, self.endTok)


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
        kind: int,
        *,
        parent: Construct | None = None,
        attrTok: int = -1,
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
    def idlType(self) -> str:  # type: ignore[override]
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


class Argument(Construct):
    """WebIDL operation / callback / extended-attribute argument."""

    __slots__ = ("_name", "default", "optional", "optionalTok", "type", "variadic", "variadicTok")

    idlType = "argument"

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
        optionalTok: int = -1,
        variadic: bool = False,
        variadicTok: int = -1,
        default: DefaultValue | None = None,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.type = argType
        self._name = name
        self.optional = optional
        self.optionalTok = optionalTok
        self.variadic = variadic
        self.variadicTok = variadicTok
        self.default = default

    @property
    def name(self) -> str:
        return self._name

    @property
    def required(self) -> bool:
        return not self.optional and not self.variadic


class Const(Construct):
    """WebIDL `const` construct (interface/mixin/namespace member or legacy top-level)."""

    __slots__ = ("_name", "constTok", "type", "valueIsKeyword", "valueTok")

    idlType = "const"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        constTok: int,
        constType: IdlType,
        nameTok: int,
        name: str,
        valueTok: int,
        valueIsKeyword: bool = False,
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
        self.constTok = constTok
        self.type = constType
        self._name = name
        self.valueTok = valueTok
        self.valueIsKeyword = valueIsKeyword

    @property
    def name(self) -> str:
        return self._name


class Attribute(Construct):
    """WebIDL attribute member (regular, mixin, readonly, inherit, static, or stringifier)."""

    __slots__ = (
        "_name",
        "attrKeywordTok",
        "inheritTok",
        "readonly",
        "readonlyTok",
        "staticTok",
        "stringifierTok",
        "type",
    )

    idlType = "attribute"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        attrKeywordTok: int,
        attrType: IdlType,
        nameTok: int,
        name: str,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
        readonlyTok: int = -1,
        inheritTok: int = -1,
        staticTok: int = -1,
        stringifierTok: int = -1,
    ) -> None:
        super().__init__(
            stream,
            startTok,
            endTok,
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.attrKeywordTok = attrKeywordTok
        self.type = attrType
        self._name = name
        self.readonlyTok = readonlyTok
        self.readonly = readonlyTok >= 0
        self.inheritTok = inheritTok
        self.staticTok = staticTok
        self.stringifierTok = stringifierTok

    @property
    def name(self) -> str:
        return self._name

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
        "returnType",
        "specialToks",
        "staticTok",
        "stringifierTok",
    )

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        idlType: str = "method",
        name: str | None = None,
        nameTok: int = -1,
        returnType: IdlType | None = None,
        arguments: ArgumentList | None = None,
        specialToks: list[int] | None = None,
        staticTok: int = -1,
        stringifierTok: int = -1,
        isConstructor: bool = False,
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
        self.staticTok = staticTok
        self.stringifierTok = stringifierTok
        self.isConstructor = isConstructor

    @property
    def idlType(self) -> str:  # type: ignore[override]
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
    def idlType(self) -> str:  # type: ignore[override]
        return "async-iterable" if self.isAsync else "iterable"

    @property
    def name(self) -> str:
        return "__async_iterable__" if self.isAsync else "__iterable__"

    @property
    def arguments(self) -> ArgumentList | None:
        return self._arguments


class MaplikeMember(Construct):
    """WebIDL `[readonly] maplike<K, V>` interface member."""

    __slots__ = ("keyType", "keywordTok", "readonly", "readonlyTok", "valueType")

    idlType = "maplike"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        keywordTok: int,
        keyType: IdlType,
        valueType: IdlType,
        readonlyTok: int = -1,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent, extendedAttributes=extendedAttributes)
        self.keywordTok = keywordTok
        self.keyType = keyType
        self.valueType = valueType
        self.readonlyTok = readonlyTok
        self.readonly = readonlyTok >= 0

    @property
    def name(self) -> str:
        return "__maplike__"


class SetlikeMember(Construct):
    """WebIDL `[readonly] setlike<T>` interface member."""

    __slots__ = ("keywordTok", "readonly", "readonlyTok", "type")

    idlType = "setlike"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        keywordTok: int,
        elemType: IdlType,
        readonlyTok: int = -1,
        parent: Construct | None = None,
        extendedAttributes: ExtendedAttributeList | None = None,
    ) -> None:
        super().__init__(stream, startTok, endTok, parent=parent, extendedAttributes=extendedAttributes)
        self.keywordTok = keywordTok
        self.type = elemType
        self.readonlyTok = readonlyTok
        self.readonly = readonlyTok >= 0

    @property
    def name(self) -> str:
        return "__setlike__"


class DictionaryMember(Construct):
    """WebIDL dictionary member (`[ExtAttrs] [required] TypeWithExtAttrs Name [Default] ;`)."""

    __slots__ = ("_name", "default", "required", "requiredTok", "type")

    idlType = "dict-member"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        memberType: IdlType,
        nameTok: int,
        name: str,
        requiredTok: int = -1,
        default: DefaultValue | None = None,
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
        self.type = memberType
        self._name = name
        self.requiredTok = requiredTok
        self.required = requiredTok >= 0
        self.default = default

    @property
    def name(self) -> str:
        return self._name

    def targetInfoFields(self) -> TargetInfoFields:
        """Return `TargetInfoFields` for `dict-member-info` spans."""
        defaultText = self.default.valueText if self.default is not None else None
        return TargetInfoFields(
            type=self.type.unattributedNonNullText.strip(),
            nullable=self.type.nullable,
            readonly=False,
            default=defaultText,
        )


class _ContainerConstruct(Construct):
    """Shared member-query helpers for Interface, Mixin, and Namespace."""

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
        "_name",
        "inheritance",
        "interfaceTok",
        "isMixin",
        "mixinTok",
        "partial",
        "partialTok",
    )

    idlType = "interface"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        interfaceTok: int,
        nameTok: int,
        name: str,
        members: list[Construct],
        partialTok: int = -1,
        mixinTok: int = -1,
        inheritance: Inheritance | None = None,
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
        self.interfaceTok = interfaceTok
        self._name = name
        self.partialTok = partialTok
        self.partial = partialTok >= 0
        self.mixinTok = mixinTok
        self.isMixin = mixinTok >= 0
        self.inheritance = inheritance
        self.members = [*self.constructors, *members]

    @property
    def name(self) -> str:
        return self._name


class Namespace(_ContainerConstruct):
    """WebIDL `namespace` construct."""

    __slots__ = ("_name", "namespaceTok", "partial", "partialTok")

    idlType = "namespace"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        namespaceTok: int,
        nameTok: int,
        name: str,
        members: list[Construct],
        partialTok: int = -1,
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
        self.namespaceTok = namespaceTok
        self._name = name
        self.partialTok = partialTok
        self.partial = partialTok >= 0
        self.members = members

    @property
    def name(self) -> str:
        return self._name


class Dictionary(Construct):
    """WebIDL `dictionary` construct."""

    __slots__ = ("_name", "dictionaryTok", "inheritance", "members", "partial", "partialTok", "partials")

    idlType = "dictionary"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        dictionaryTok: int,
        nameTok: int,
        name: str,
        members: list[Construct],
        partialTok: int = -1,
        inheritance: Inheritance | None = None,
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
        self.dictionaryTok = dictionaryTok
        self._name = name
        self.partialTok = partialTok
        self.partial = partialTok >= 0
        self.inheritance = inheritance
        self.members = members
        self.partials: list[Dictionary] = []

    @property
    def name(self) -> str:
        return self._name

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


class Enum(Construct):
    """WebIDL `enum` construct."""

    __slots__ = ("_name", "enumTok", "valueToks")

    idlType = "enum"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        enumTok: int,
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
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.enumTok = enumTok
        self._name = name
        self.valueToks = valueToks

    @property
    def name(self) -> str:
        return self._name


class Typedef(Construct):
    """WebIDL `typedef` construct."""

    __slots__ = ("_name", "type", "typedefTok")

    idlType = "typedef"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        typedefTok: int,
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
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.typedefTok = typedefTok
        self.type = targetType
        self._name = name

    @property
    def name(self) -> str:
        return self._name


class Callback(Construct):
    """WebIDL `callback` function or `callback interface` construct."""

    __slots__ = ("_arguments", "_name", "callbackTok", "interface", "returnType")

    idlType = "callback"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        callbackTok: int,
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
            nameTok=nameTok,
            parent=parent,
            extendedAttributes=extendedAttributes,
        )
        self.callbackTok = callbackTok
        self._name = name
        self.returnType = returnType
        self._arguments = arguments
        self.interface = interface

    @property
    def name(self) -> str:
        return self._name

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


class ImplementsStatement(Construct):
    """Legacy WebIDL `A implements B;` statement."""

    __slots__ = ("_name", "implements", "implementsTok", "keywordTok")

    idlType = "implements"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        keywordTok: int,
        implementsTok: int,
        implements: str,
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
        self.keywordTok = keywordTok
        self.implementsTok = implementsTok
        self.implements = implements

    @property
    def name(self) -> str:
        return self._name


class IncludesStatement(Construct):
    """WebIDL `A includes B;` statement."""

    __slots__ = ("_name", "includes", "includesTok", "keywordTok")

    idlType = "includes"

    def __init__(
        self,
        stream: TokenStream,
        startTok: int,
        endTok: int,
        *,
        nameTok: int,
        name: str,
        keywordTok: int,
        includesTok: int,
        includes: str,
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
        self.keywordTok = keywordTok
        self.includesTok = includesTok
        self.includes = includes

    @property
    def name(self) -> str:
        return self._name


class SyntaxErrorConstruct(Construct):
    """Captures unrecognized tokens skipped during WebIDL error recovery."""

    __slots__ = ()

    idlType = "unknown"
