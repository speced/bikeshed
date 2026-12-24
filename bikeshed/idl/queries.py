from __future__ import annotations

import itertools
import re

from .. import config, t
from . import ast
from .parser import parseArgumentListText, parseConstructs
from .tokenizer import stripLeadingUnderscore

if t.TYPE_CHECKING:
    from .tokenizer import IDLUIProtocol

_STRIP_PARENS_RE = re.compile(r"(.*)\(.*\)(.*)")
_METHOD_SIG_RE = re.compile(r"(.*)\((.*)\)(.*)", re.DOTALL)
_FIND_METHOD_RE = re.compile(r"(?:([^./(]+)[./])?([^./(]+)(?:\((.*)\))?$", re.DOTALL)


def _candidateMethodNames(name: str) -> tuple[str, ...]:
    # Try the exact name first so synthetic names like `__getter__` stay intact,
    # then fall back to stripping a single WebIDL escape underscore (e.g. `_or` -> `or`).
    if name.startswith("_") and len(name) > 1:
        return (name, stripLeadingUnderscore(name))
    return (name,)


def _findContainerConstructors(
    container: ast.Construct,
    argumentNames: t.Sequence[str] | None = None,
) -> list[ast.Construct]:
    return [
        member
        for member in container.findMethods("constructor", argumentNames)
        if isinstance(member, ast.Operation) and member.isConstructor
    ]


def _findContainerMethods(
    container: ast.Construct,
    name: str,
    argumentNames: t.Sequence[str] | None,
    *,
    dfnType: str | None = None,
) -> list[ast.Construct]:
    if dfnType == "constructor":
        methods: list[ast.Construct] = []
        if name in ("constructor", container.name):
            methods.extend(_findContainerConstructors(container, argumentNames))
        methods.extend(
            ea
            for ea in container.constructors
            if ea.kind == ast.EXT_NAMED_ARG_LIST
            and ea.name == name
            and (argumentNames is None or ea.matchesArgumentNames(argumentNames))
        )
        return methods
    if dfnType == "method":
        return [
            member
            for member in container.findMethods(name, argumentNames)
            if not (isinstance(member, ast.Operation) and member.isConstructor)
        ]
    if dfnType == "stringifier":
        return [
            member
            for member in container
            if member.idlType == "stringifier"
            and member.name == name
            and (argumentNames is None or member.matchesArgumentNames(argumentNames))
        ]
    methods = container.findMethods(name, argumentNames)
    if name == container.name and name != "constructor":
        methods.extend(_findContainerConstructors(container, argumentNames))
    return methods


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

    def parse(self, text: str, ui: IDLUIProtocol | None = None) -> list[ast.Construct]:
        """Parse `text`, append constructs and register top-level symbols, and return the new constructs."""
        activeUi = ui if ui is not None else self.ui
        newConstructs = parseConstructs(text, ui=activeUi)
        constructsByName = self._constructsByName
        for construct in newConstructs:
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
        return newConstructs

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
        """
        Find all methods matching a WebIDL method specifier with IDL-autolink flexibility.

        Supports `Foo/bar(a, b)`, omitted optional/variadic args, typed args, argless `Foo/bar()`,
        parenless `Foo/bar`, constructor aliases (`Foo/Foo(...)`, `Foo/Foo`, and unqualified
        `Foo(...)`), leading `_` escapes, overloads across `partial` blocks, and unqualified names.
        """
        match = _FIND_METHOD_RE.match(methodText.strip())
        if not match:
            return []
        rawInterface, rawName, argText = match.groups()
        interfaceName = rawInterface.strip() if rawInterface is not None else None
        name = rawName.strip()
        if not name or interfaceName == "":
            return []

        emptyArgs = False
        argumentNames: list[str] | None
        if argText is not None:
            if not argText.strip():
                argumentNames = []
                emptyArgs = True
            else:
                parsedArgs = parseArgumentListText(argText, ui=ui if ui is not None else self.ui)
                if parsedArgs is not None:
                    argText = parsedArgs.argumentNames[0]
                argumentNames = [arg.strip() for arg in argText.split(",") if arg.strip() != ""]
        else:
            argumentNames = None

        for candName in _candidateMethodNames(name):
            if interfaceName is not None:
                methods = self._findMethodsOnInterface(interfaceName, candName, argumentNames, emptyArgs=emptyArgs)
            else:
                methods = self._findUnqualifiedMethods(candName, argumentNames, emptyArgs=emptyArgs)
            if methods:
                return methods
        return []

    def _findMethodsOnInterface(
        self,
        interfaceName: str,
        name: str,
        argumentNames: list[str] | None,
        *,
        emptyArgs: bool,
    ) -> list[ast.Construct]:
        containers = self._constructsByName.get(interfaceName, ())
        if not containers:
            return []
        methods: list[ast.Construct] = []
        for container in containers:
            methods.extend(_findContainerMethods(container, name, argumentNames))
        if not methods and emptyArgs:
            for container in containers:
                methods.extend(_findContainerMethods(container, name, None))
        methods.reverse()
        return methods

    def _findUnqualifiedMethods(
        self,
        name: str,
        argumentNames: list[str] | None,
        *,
        emptyArgs: bool,
    ) -> list[ast.Construct]:
        candidates = list(self._getMethodsByName().get(name, ()))
        # Match `Foo()` / `Foo(a)` to `Foo`'s constructor, but not bare `Foo`
        # (which refers to the interface itself in autolinks).
        if argumentNames is not None and name != "constructor":
            for container in self._constructsByName.get(name, ()):
                candidates.extend(_findContainerConstructors(container))
        if not candidates:
            return []
        if argumentNames is None:
            result = candidates
        else:
            result = [member for member in candidates if member.matchesArgumentNames(argumentNames)]
            if not result and emptyArgs:
                result = candidates
        result.reverse()
        return result

    def normalizedMethodNames(
        self,
        methodText: str,
        interfaceName: str | t.Sequence[str] | None = None,
        ui: IDLUIProtocol | None = None,
        *,
        dfnType: str | None = None,
    ) -> list[str]:
        """
        Return all canonical linking names for a WebIDL method, constructor, or stringifier signature.

        Matches across `partial` blocks, maps `Foo(...)` to constructors (when `dfnType` allows it),
        strips a leading `_` escape on fallback, and expands an empty `()` arglist when no 0-arg or
        all-optional overload matches and only one argful overload signature exists.
        """
        activeUi = ui if ui is not None else self.ui
        stripped = methodText.strip()
        emptyArgs = False
        typedFallback: list[str] | None = None
        argumentNames: list[str] | None
        match = _METHOD_SIG_RE.match(stripped)
        if match:
            prefix = match.group(1).strip()
            rawArgs = match.group(2)
            name = prefix + match.group(3).strip()
            if not rawArgs.strip():
                argumentNames = []
                emptyArgs = True
            else:
                parsedArgs = parseArgumentListText(rawArgs, ui=activeUi)
                if parsedArgs is not None:
                    typedFallback = [f"{prefix}({argName})" for argName in parsedArgs.argumentNames]
                    rawArgs = parsedArgs.argumentNames[0]
                argumentNames = [arg.strip() for arg in rawArgs.split(",") if arg.strip() != ""]
        else:
            name = stripped
            argumentNames = None

        fallback = typedFallback if typedFallback is not None else [f"{name}({', '.join(argumentNames or [])})"]
        namesToTry = _candidateMethodNames(name)

        if interfaceName:
            ifaceNames = (interfaceName,) if isinstance(interfaceName, str) else interfaceName
            containers = [c for iface in ifaceNames for c in self._constructsByName.get(iface, ())]
            if not containers:
                return fallback
            ownerLabel = ", ".join(ifaceNames)
            for candName in namesToTry:
                resolved = _normalizeOnContainers(
                    containers,
                    candName,
                    argumentNames,
                    emptyArgs=emptyArgs,
                    dfnType=dfnType,
                    fallback=fallback,
                    methodText=stripped,
                    ownerLabel=ownerLabel,
                    ui=activeUi,
                )
                if resolved is not None:
                    return resolved
            return fallback

        for candName in namesToTry:
            resolved = self._normalizeUnqualified(candName, argumentNames, emptyArgs=emptyArgs, dfnType=dfnType)
            if resolved is not None:
                return resolved
        return fallback

    def _normalizeUnqualified(
        self,
        name: str,
        argumentNames: list[str] | None,
        *,
        emptyArgs: bool,
        dfnType: str | None,
    ) -> list[str] | None:
        candidates: list[ast.Construct]
        if dfnType == "stringifier":
            candidates = [
                member
                for construct in self.constructs
                for member in construct
                if member.idlType == "stringifier" and member.name == name
            ]
        else:
            raw = self._getMethodsByName().get(name, ())
            if dfnType == "constructor":
                candidates = [meth for meth in raw if isinstance(meth, ast.Operation) and meth.isConstructor]
            elif dfnType == "method":
                candidates = [meth for meth in raw if not (isinstance(meth, ast.Operation) and meth.isConstructor)]
            else:
                candidates = list(raw)
            if argumentNames is not None and name != "constructor" and dfnType in (None, "constructor"):
                for container in self._constructsByName.get(name, ()):
                    candidates.extend(_findContainerConstructors(container))
        if not candidates:
            return None
        # Relies on `_getMethodsByName()` keeping each container's methods contiguous so
        # we return all overloads from the first matching container object.
        if argumentNames is None:
            firstParent = candidates[0].parent
            matched = [meth for meth in candidates if meth.parent is firstParent]
            return config.uniqueList(itertools.chain.from_iterable(meth.linkingTexts for meth in matched))
        matchedParent: ast.Construct | None = None
        matched = []
        for cand in candidates:
            if matchedParent is not None and cand.parent is not matchedParent:
                break
            if cand.matchesArgumentNames(argumentNames):
                matchedParent = cand.parent
                matched.append(cand)
        if matched:
            return config.uniqueList(itertools.chain.from_iterable(meth.linkingTexts for meth in matched))
        if emptyArgs:
            uniqueOverloads = config.uniqueList(tuple(meth.linkingTexts) for meth in candidates if meth.linkingTexts)
            if len(uniqueOverloads) == 1:
                return list(uniqueOverloads[0])
        return None


def _normalizeOnContainers(
    containers: t.Sequence[ast.Construct],
    name: str,
    argumentNames: list[str] | None,
    *,
    emptyArgs: bool,
    dfnType: str | None,
    fallback: list[str],
    methodText: str,
    ownerLabel: str,
    ui: IDLUIProtocol | None,
) -> list[str] | None:
    matched: list[ast.Construct] = []
    for iface in containers:
        matched.extend(_findContainerMethods(iface, name, argumentNames, dfnType=dfnType))
    if matched:
        return config.uniqueList(itertools.chain.from_iterable(meth.linkingTexts for meth in matched))
    if emptyArgs:
        overloads: list[ast.Construct] = []
        for iface in containers:
            overloads.extend(_findContainerMethods(iface, name, None, dfnType=dfnType))
        uniqueOverloads = config.uniqueList(tuple(meth.linkingTexts) for meth in overloads if meth.linkingTexts)
        if len(uniqueOverloads) == 1:
            return list(uniqueOverloads[0])
        if len(uniqueOverloads) > 1:
            if ui is not None:
                options = "\n".join("  " + sigs[0] for sigs in uniqueOverloads)
                ui.error(
                    f"Multiple methods on '{ownerLabel}' match '{methodText}'. "
                    + f"Switch to one of the following to disambiguate:\n{options}",
                    lineNum=1,
                )
            return fallback
    return None
