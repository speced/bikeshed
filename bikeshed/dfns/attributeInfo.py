from __future__ import annotations

import dataclasses
import re
from collections import defaultdict

from .. import config, h, t
from .. import messages as m


def annotateDfns(doc: t.SpecT) -> None:
    addAttributeInfoSpans(doc)
    fillAttributeInfoSpans(doc)


def addAttributeInfoSpans(doc: t.SpecT) -> None:
    # <dt><dfn attribute> automatically gets a <span attribute-info> appended to it
    # (and same for <dfn dict-member> and <span dict-member-info>).
    for dt in h.findByTag(doc, "dt"):
        dfn = h.findFirstByTag(dt, "dfn")
        if dfn is None:
            continue
        if any(
            el.bs is not None and ("bs-attribute-info" in el.bs or "bs-dict-member-info" in el.bs)
            for el in dt.iterElements("span")
        ):
            # Already has a span, nothing to add
            continue
        dfnType = dfn.get("data-dfn-type")
        if dfnType == "attribute":
            attrName = "bs-attribute-info"
        elif dfnType == "dict-member":
            attrName = "bs-dict-member-info"
        else:
            continue
        spanFor = h.firstLinkTextFromElement(dfn)
        if spanFor is None:
            continue
        # Internal slots (denoted by [[foo]] naming scheme) don't have attribute info
        if spanFor.startswith("[["):
            continue
        if dfn.get("data-dfn-for"):
            spanFor = dfn.get("data-dfn-for", "") + "/" + spanFor
        # If there's whitespace after the dfn, clear it out
        parent = dfn.parent
        if parent is not None:
            idx = parent.children.index(dfn)
            if (
                idx + 1 < len(parent.children)
                and isinstance(parent.children[idx + 1], str)
                and parent.children[idx + 1].isspace()  # type: ignore[union-attr]
            ):
                del parent.children[idx + 1]
        h.insertAfter(dfn, ", ", h.E.span({attrName: "", "bs-for": spanFor}))


def fillAttributeInfoSpans(doc: t.SpecT) -> None:
    idx = doc.document.index
    assert idx is not None
    candidates: dict[t.ElementT, None] = {}
    if b := idx.byBs.get("bs-attribute-info"):
        candidates.update(b)
    if b := idx.byBs.get("bs-dict-member-info"):
        candidates.update(b)
    if not candidates:
        return
    spans = [el for el in idx.sortInDocumentOrder(candidates) if el.tag == "span"]
    if not spans:
        return

    # Pre-index candidate IDL target links once instead of scanning the document per span.
    byFull: defaultdict[tuple[str, str, str], list[t.ElementT]] = defaultdict(list)
    byNoFor: defaultdict[tuple[str, str], list[t.ElementT]] = defaultdict(list)
    for a in h.findByAttr(doc, "data-link-type", ordered=False):
        if a.tag != "a":
            continue
        linkType = a.get("data-link-type")
        if linkType not in ("attribute", "dict-member"):
            continue
        lt = a.get("bs-lt")
        if lt is None:
            continue
        byNoFor[(linkType, lt)].append(a)
        linkFor = a.get("bs-link-for")
        if linkFor is not None:
            byFull[(linkType, lt, linkFor)].append(a)

    for el in spans:
        if not h.isEmpty(el):
            # Manually filled, bail
            return

        info = getTargetInfo(doc, el, byFull=byFull, byNoFor=byNoFor)
        if info is None:
            continue

        h.appendChild(el, *htmlFromInfo(info))


@dataclasses.dataclass
class TargetInfo:
    type: str
    nullable: bool = False
    readonly: bool = False
    default: str | None = None


def getTargetInfo(
    doc: t.SpecT,
    el: t.ElementT,
    *,
    byFull: dict[tuple[str, str, str], list[t.ElementT]] | None = None,
    byNoFor: dict[tuple[str, str], list[t.ElementT]] | None = None,
) -> TargetInfo | None:
    if el.get("bs-attribute-info") is not None:
        refType = "attribute"
    else:
        refType = "dict-member"

    referencedAttribute = el.get("bs-for")
    if not referencedAttribute:
        m.die("Missing for='' reference in attribute info span.", el=el)
        return None
    if "/" in referencedAttribute:
        interface, referencedAttribute = referencedAttribute.split("/")
        if byFull is not None:
            targets = byFull.get((refType, referencedAttribute, interface), [])
        else:
            targets = [
                a
                for a in h.findByAttr(doc, "data-link-type")
                if a.tag == "a"
                and a.get("data-link-type") == refType
                and a.get("bs-lt") == referencedAttribute
                and a.get("bs-link-for") == interface
            ]
    else:
        if byNoFor is not None:
            targets = byNoFor.get((refType, referencedAttribute), [])
        else:
            targets = [
                a
                for a in h.findByAttr(doc, "data-link-type")
                if a.tag == "a" and a.get("data-link-type") == refType and a.get("bs-lt") == referencedAttribute
            ]

    if len(targets) == 0:
        m.die(f"Couldn't find target {referencedAttribute} '{refType}':\n{h.outerHTML(el)}", el=el)
        return None
    elif len(targets) > 1:
        m.die(f"Multiple potential target {referencedAttribute}s '{refType}':\n{h.outerHTML(el)}", el=el)
        return None

    target = targets[0]

    type = target.get("bs-type", "").strip()
    if type.endswith("?"):
        nullable = True
        type = type[:-1]
    else:
        nullable = False
    default = target.get("bs-default")
    readonly = target.get("bs-readonly") is not None
    return TargetInfo(type, nullable, readonly, default)


def htmlFromInfo(info: TargetInfo) -> list[t.NodeT]:
    deco: list[t.NodeT] = []
    if re.match(r"\w+<\w+(\s*,\s*\w+)*>", info.type):
        # Simple higher-kinded types
        match = re.match(r"(\w+)<(\w+(?:\s*,\s*\w+)*)>", info.type)
        assert match is not None
        types = [h.E.a({"data-link-type": "idl-name"}, x.strip()) for x in match.group(2).split(",")]
        deco.extend([" of type ", match[1], "<", *config.intersperse(types, ", "), ">"])
    elif "<" in info.type or "(" in info.type:
        # Unions or more-complex higher-kinded types
        # Currently just bail, but I need to address this at some point.
        deco.extend(
            [
                " of type ",
                h.E.code({"class": "idl-code"}, info.type),
            ],
        )
    else:
        # Everything else
        deco.extend(
            [
                " of type ",
                h.E.a({"data-link-type": "idl-name"}, info.type),
            ],
        )

    if info.readonly:
        deco.append(", readonly")
    if info.nullable:
        deco.append(", nullable")
    if info.default is not None:
        deco.append(", defaulting to ")
        deco.append(h.E.code(info.default))

    return deco
