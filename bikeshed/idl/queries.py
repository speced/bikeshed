from __future__ import annotations

import itertools
import re

from .. import t
from . import ast
from .parser import parseArgumentListText, parseConstructs

if t.TYPE_CHECKING:
    from .tokenizer import IDLUIProtocol

_STRIP_PARENS_RE = re.compile(r"(.*)\(.*\)(.*)")
_METHOD_SIG_RE = re.compile(r"(.*)\((.*)\)(.*)")
_FIND_METHOD_RE = re.compile(r"(?:([^./(]+)[./])?([^./(]+)(?:\((.*)\))?")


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
