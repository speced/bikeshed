from __future__ import annotations

import re

from .. import config, h, idl, t
from .. import messages as m


def processDfns(doc: t.SpecT) -> None:
    dfns = h.findDfns(doc)
    classifyDfns(doc, dfns)
    h.fixupIDs(doc, dfns)
    doc.refs.addLocalDfns(dfn for dfn in dfns if dfn.get("id") is not None)


def determineDfnType(dfn: t.ElementT, inferCSS: bool = False) -> str:
    # 1. Look at data-dfn-type
    if explicitType := dfn.get("data-dfn-type"):
        return explicitType
    # 2. Look for a prefix on the id
    if dfnId := dfn.get("id"):
        for prefix, type in config.dfnClassToType.items():
            if dfnId.startswith(prefix):
                return type
    # 3. Look for a class or data-dfn-type on the ancestors
    for ancestor in dfn.iterAncestors():
        if ancType := ancestor.get("data-dfn-type"):
            return ancType
        if ancestor.classes:
            ancClasses = ancestor.classes
            for cls, type in config.dfnClassToType.items():
                if cls in ancClasses:
                    return type
            if "idl" in ancClasses and "extract" not in ancClasses:
                return "interface"
    # 4. Introspect on the text
    if inferCSS:
        text = dfn.textContent()
        if text[0:1] == "@":
            return "at-rule"
        if (onlyChild := dfn.hasOnlyChild()) is not None and onlyChild.get("data-link-type") == "maybe":
            return "value"
        if text[0:1] == "<" and text[-1:] == ">":
            if "[" in text and "]" in text:
                # has a range, *must* be a value
                return "value"
            if "@" in text:
                # Trying to dfn an at-rule production
                m.die(
                    "CSS at-rules must be defined in prose, with <dfn>@foo</dfn>. Remove the dfn from this grammar term.",
                    el=dfn,
                )
            elif "(" in text and ")" in text:
                # Trying to define a function production
                m.die(
                    "CSS functions must be defined in prose, with <dfn>foo(args)</dfn>. Remove the dfn from this grammar term.",
                    el=dfn,
                )
            elif "''" in text:
                m.die(
                    "CSS values must be defined in prose, with <dfn value>foo</dfn>. Remove the dfn from this grammar term.",
                    el=dfn,
                )
            elif "'" in text:
                m.die(
                    "CSS properties must be defined in prose, with a <pre class=propdef> table or <dfn property>foo</dfn>. Remove the dfn from this grammar term.",
                    el=dfn,
                )
            # Regardless of errors above, return "type""
            return "type"
        if text[0:1] == ":":
            return "selector"
        if re.match(r"^[\w-]+\(.*\)$", text) and not (dfn.get("id") or "").startswith("dom-"):
            return "function"
    # 5. Assume it's a "dfn"
    return "dfn"


_DFN_TYPE_TO_PREFIX: dict[str, str] = {v: k for k, v in config.dfnClassToType.items()}
_IDL_FUNCTIONISH_TYPES: frozenset[str] = config.functionishTypes & config.idlTypes
_IDL_TYPES_USING_FOR: frozenset[str] = config.idlTypes & config.typesUsingFor
_CONSTRUCTOR_NEW_RE = re.compile(r"^new\s+([\w\[\]-]+\s*\(.*\))$")
_CONSTRUCTOR_NAME_RE = re.compile(r"^([\w-]+)\s*\(.*\)$")
_METHOD_LT_RE = re.compile(r"^[\w\[\]-]+\s*\(.*\)$", re.DOTALL)
_STATIC_METHOD_LT_RE = re.compile(r"^(?:static\s+)?[\w\[\]-]+\s*\(.*\)$", re.DOTALL)


def _inferConstructorFor(doc: t.SpecT, primaryDfnText: str) -> str | None:
    match = _CONSTRUCTOR_NAME_RE.match(primaryDfnText)
    if not match:
        return None
    ctorName = match.group(1)
    if ctorName == "constructor":
        return None
    if doc.hasWidl and ctorName not in doc.widl.symbolTable:
        # Handle [LegacyFactoryFunction=Alias(...)] / [NamedConstructor=Alias(...)]
        # where the constructor name differs from its owning interface name.
        owners = {
            construct.name
            for construct in doc.widl.constructs
            if construct.name and any(ea.name == ctorName for ea in construct.constructors)
        }
        if len(owners) == 1:
            return next(iter(owners))
    return ctorName


def _normalizeFunctionishDfn(
    doc: t.SpecT,
    el: t.ElementT,
    dfnType: str,
    primaryDfnText: str,
) -> str | None:
    if not re.search(r"\(.*\)$", primaryDfnText):
        m.die(
            f"Function/methods must end with a () arglist in their linking text. Got '{primaryDfnText}'.",
            el=el,
        )
        return None
    nameRe = r"^(?:static\s+)?[\w\[\]-]+\s*\(" if dfnType == "method" else r"^[\w\[\]-]+\s*\("
    if not re.match(nameRe, primaryDfnText):
        m.die(
            f"Function/method names can only contain alphanums, underscores, dashes, or []. Got '{primaryDfnText}'.",
            el=el,
        )
        return None
    rawLt = el.get("data-lt")
    if dfnType == "function":
        if rawLt is not None:
            return primaryDfnText
        match = re.match(r"^([\w\[\]-]+)\(.*\)$", primaryDfnText)
        if match:
            # CSS function, define it with no args in the text
            primaryDfnText = match.group(1) + "()"
            el.set("data-lt", primaryDfnText)
            return primaryDfnText
    elif dfnType in config.idlTypes:
        if rawLt == "" or el.hasAttr("bs-idl-type"):
            return primaryDfnText
        # IDL methodish construct, ask the WebIDL parser what it should have.
        # If the method isn't in any IDL, this tries its best to normalize it anyway.
        rawLts = [part for x in rawLt.split("|") if (part := x.strip())] if rawLt is not None else [primaryDfnText]
        forVals = config.splitForValues(el.get("data-dfn-for")) or None
        ui = idl.IDLUI.fromEl(el)
        names: list[str] = []
        seen: set[str] = set()
        ltRe = _STATIC_METHOD_LT_RE if dfnType == "method" else _METHOD_LT_RE
        for part in rawLts:
            if part in seen:
                continue
            if ltRe.match(part):
                expanded = doc.widl.normalizedMethodNames(part, forVals, ui=ui, dfnType=dfnType)
            else:
                expanded = [part]
            for name in expanded:
                if name not in seen:
                    seen.add(name)
                    names.append(name)
        if not names:
            return primaryDfnText
        el.set("data-lt", "|".join(names))
        if dfnType == "constructor":
            # Keep `dom-foo-constructor` IDs stable when the author already wrote a valid `constructor(...)` signature.
            normalizedPrimary = idl.normalizeIdlWhitespace(rawLts[0])
            if normalizedPrimary.startswith("constructor(") and normalizedPrimary in names:
                return next(name for name in names if name.startswith("constructor("))
        return names[0]
    elif rawLt is not None:
        return primaryDfnText
    m.die(
        f"BIKESHED ERROR: Unhandled functionish type '{dfnType}' in classifyDfns. Please report this to Bikeshed's maintainer.",
        el=el,
    )
    return primaryDfnText


def _inheritsArgumentdefFor(el: t.ElementT) -> bool:
    """Return True if `el` inherits `data-dfn-for` from an already-resolved `table.argumentdef`."""
    if el.get("data-dfn-for") is not None:
        return False
    for anc in el.iterAncestors():
        if anc.get("data-dfn-for") is not None:
            return anc.tag == "table" and anc.hasClass("argumentdef")
    return False


def _normalizeArgumentDfnFor(doc: t.SpecT, el: t.ElementT, dfnFor: str) -> str:
    """Expand each `for` entry of a standalone `<dfn argument>` to canonical IDL method signatures."""
    if not doc.hasWidl or el.hasAttr("bs-idl-for") or _inheritsArgumentdefFor(el):
        return dfnFor
    rawFors = config.splitForValues(dfnFor)
    if not rawFors:
        return dfnFor
    expanded: list[str] = []
    seen: set[str] = set()
    for singleFor in rawFors:
        if singleFor in seen:
            continue
        resolved = idl.resolveArgumentMethod(doc, singleFor, el=el)
        if resolved is not None and resolved[1]:
            for forVal in resolved[1]:
                if forVal not in seen:
                    seen.add(forVal)
                    expanded.append(forVal)
        else:
            seen.add(singleFor)
            expanded.append(singleFor)
    return ", ".join(expanded) if expanded != rawFors else dfnFor


def _findAttributeLinkingTexts(doc: t.SpecT, query: str, forVals: list[str]) -> list[str]:
    prefix = "static " if query.startswith("static ") else ""
    bare = query[len(prefix) :]
    altQuery = f"{prefix}{bare[1:]}" if bare.startswith("_") and len(bare) > 1 else None
    matched: list[str] = []
    for iface in forVals:
        attrs = doc.widl.findTypedMembers("attribute", query, iface)
        if not attrs and altQuery is not None:
            attrs = doc.widl.findTypedMembers("attribute", altQuery, iface)
        for attr in attrs:
            matched.extend(attr.linkingTexts)
    return matched


def _normalizeStaticAttributeDfn(
    doc: t.SpecT,
    el: t.ElementT,
    primaryDfnText: str,
    dfnFor: str | None,
) -> str:
    """
    Expand a prose `<dfn attribute>` to canonical IDL linking texts when it uses a `static ` prefix,
    or when a bare name unambiguously matches a clashing static attribute (e.g. clashed only with a method).
    """
    forVals = config.splitForValues(dfnFor) if dfnFor else []
    if not forVals:
        return primaryDfnText
    rawLt = el.get("data-lt")
    rawLts = [" ".join(x.split()) for x in rawLt.split("|") if x.strip()] if rawLt is not None else [primaryDfnText]
    names: list[str] = []
    changed = False
    for part in rawLts:
        matched = _findAttributeLinkingTexts(doc, part, forVals)
        if matched and (part.startswith("static ") or all(lt.startswith("static ") for lt in matched)):
            names.extend(matched)
            changed = True
        else:
            names.append(part)
    if not changed:
        return primaryDfnText
    uniqueNames = config.uniqueList(names)
    el.set("data-lt", "|".join(uniqueNames))
    return uniqueNames[0]


def _assignDfnId(
    doc: t.SpecT,
    el: t.ElementT,
    dfnType: str,
    primaryDfnText: str,
    dfnFor: str | None,
) -> None:
    singleFor: str | None = config.splitForValues(dfnFor)[0] if dfnFor else None
    if (
        (dfnType in ("method", "attribute") and primaryDfnText.startswith("static "))
        or (dfnType == "argument" and singleFor is not None and "static " in singleFor)
    ) and (staticIds := idl.staticIdlDfnIds(dfnType, primaryDfnText, singleFor)) is not None:
        rawId, altId = staticIds
        if altId is not None:
            el.set("bs-alternate-id", altId)
        el.set("id", h.safeID(doc, rawId))
        return
    if dfnType in _IDL_FUNCTIONISH_TYPES:
        match = re.match(r"[^(]*", primaryDfnText)
        parenlessID = match.group(0) if match else primaryDfnText
        id = config.simplifyText(f"{singleFor}-{parenlessID}()")
        el.set("bs-alternate-id", config.simplifyText(f"dom-{singleFor}-{primaryDfnText}"))
        if primaryDfnText.startswith("[["):
            # Slots get their identifying [] stripped from their ID,
            # so gotta dedup them some other way.
            id += "-slot"
            el.set("bs-alternate-id", f"{el.get('bs-alternate-id')}-slot")
    elif dfnFor:
        id = config.simplifyText(f"{singleFor}-{primaryDfnText}")
    else:
        id = config.simplifyText(primaryDfnText)

    if dfnType in ("dfn", "interface"):
        pass
    elif dfnType == "event":
        # Special case 'event' because it needs a different format from IDL types
        id = config.simplifyText(f"{_DFN_TYPE_TO_PREFIX[dfnType]}-{id}")
    elif dfnType == "attribute" and primaryDfnText.startswith("[["):
        # Slots get their identifying [] stripped from their ID, so gotta dedup them some other way.
        id = config.simplifyText(f"dom-{id}-slot")
    elif dfnType in _IDL_TYPES_USING_FOR:
        id = config.simplifyText(f"dom-{id}")
    else:
        id = f"{_DFN_TYPE_TO_PREFIX[dfnType]}-{id}"
    el.set("id", h.safeID(doc, id))


def classifyDfns(doc: t.SpecT, dfns: list[t.ElementT]) -> None:
    for el in dfns:
        dfnType = determineDfnType(el, inferCSS=doc.md.inferCSSDfns)
        if dfnType not in config.dfnTypes:
            m.die(f"Unknown dfn type '{dfnType}'.", el=el)
            continue
        dfnFor = el.treeAttr("data-dfn-for")
        primaryDfnText = h.firstLinkTextFromElement(el)
        if primaryDfnText is None:
            m.die("Dfn has no linking text.", el=el)
            continue
        if len(primaryDfnText) > 300:
            # Almost certainly accidentally missed the end tag
            m.warn(
                "Dfn has extremely long text - did you forget the </dfn> tag?",
                el=el,
            )
        # Check for invalid fors, as it's usually some misnesting.
        if dfnFor and dfnType in config.typesNotUsingFor:
            m.die(
                f"'{dfnType}' definitions don't use a 'for' attribute, but this one claims it's for '{dfnFor}' (perhaps inherited from an ancestor). This is probably a markup error.",
                el=el,
            )
        # Push the dfn type down to the <dfn> itself.
        if el.get("data-dfn-type") is None:
            el.set("data-dfn-type", dfnType)
        # Support WebIDL's `new Foo(args)` constructor syntax:
        # strip a leading `new ` from implicit linking text, and infer `for` from the constructor name.
        if dfnType == "constructor":
            if el.get("data-lt") is None and (newMatch := _CONSTRUCTOR_NEW_RE.match(primaryDfnText)):
                primaryDfnText = newMatch.group(1)
            if not dfnFor:
                dfnFor = _inferConstructorFor(doc, primaryDfnText)
        elif dfnType == "argument" and dfnFor:
            dfnFor = _normalizeArgumentDfnFor(doc, el, dfnFor)
        # Push the for value too.
        if dfnFor:
            el.set("data-dfn-for", dfnFor)
        elif dfnType in config.typesUsingFor:
            m.die(
                f"'{dfnType}' definitions need to specify what they're for.\nAdd a 'for' attribute to the <dfn>, or add 'dfn-for' to an ancestor.",
                el=el,
            )
            continue
        # Validate and normalize functionish linking texts
        if dfnType in config.functionishTypes:
            normalized = _normalizeFunctionishDfn(doc, el, dfnType, primaryDfnText)
            if normalized is None:
                continue
            primaryDfnText = normalized
        elif (
            dfnType == "attribute"
            and doc.hasWidl
            and not el.hasAttr("bs-idl-type")
            and (primaryDfnText.startswith("static ") or doc.widl.hasStaticClashes)
        ):
            primaryDfnText = _normalizeStaticAttributeDfn(doc, el, primaryDfnText, dfnFor)
        # Automatically fill in id if necessary.
        if el.get("id") is None:
            _assignDfnId(doc, el, dfnType, primaryDfnText, dfnFor)
        # Set lt if it's not set,
        # and doing so won't mess with anything else.
        if el.get("data-lt") is None and "|" not in primaryDfnText:
            el.set("data-lt", primaryDfnText)
        # Push export/noexport down to the definition
        if el.get("data-export") is None and el.get("data-noexport") is None:
            attr, _ = el.closestAttr("data-export", "data-noexport")
            if attr is not None:
                el.set(attr, "")
            elif dfnType == "dfn" or dfnType in config.cddlTypes:
                el.set("data-noexport", "by-default")
            else:
                el.set("data-export", "by-default")
        # If it's a code-ish type such as IDL,
        # and doesn't already have a sole <code> child,
        # wrap the contents in a <code>.
        if config.linkTypeIn(dfnType, "codelike"):
            child = el.hasOnlyChild()
            if child is not None and child.tag == "code":
                continue
            if el.tag in h.HEADING_ELEMENTS:
                # Don't wrap headings, it looks bad.
                continue
            el.wrapContents(h.E.code({"bs-nohighlight": ""}))
