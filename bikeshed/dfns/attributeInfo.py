from __future__ import annotations

import dataclasses
import re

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
            el.rareBs is not None and ("bs-attribute-info" in el.rareBs or "bs-dict-member-info" in el.rareBs)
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
        dfn.removeTrailingWhitespaceSibling()
        dfn.insertAfterText(", ", h.E.span({attrName: "", "bs-for": spanFor}))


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

    for el in spans:
        if not el.isEmpty():
            # Manually filled, skip
            continue

        info = getTargetInfo(doc, el)
        if info is None:
            continue

        el.appendChild(*htmlFromInfo(info))


_SIMPLE_GENERIC_RE = re.compile(r"(\w+)<(\w+(?:\s*,\s*\w+)*)>")


@dataclasses.dataclass
class TargetInfo:
    type: str
    nullable: bool = False
    readonly: bool = False
    default: str | None = None


def getTargetInfo(
    doc: t.SpecT,
    el: t.ElementT,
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
        interface, referencedAttribute = referencedAttribute.split("/", 1)
        containerName: str | None = interface
    else:
        containerName = None

    targets = doc.widl.findTypedMembers(refType, referencedAttribute, containerName) if doc.hasWidl else []

    if len(targets) == 0:
        m.die(f"Couldn't find target {referencedAttribute} '{refType}':\n{h.outerHTML(el)}", el=el)
        return None
    elif len(targets) > 1:
        m.die(f"Multiple potential target {referencedAttribute}s '{refType}':\n{h.outerHTML(el)}", el=el)
        return None

    fields = targets[0].targetInfoFields()
    return TargetInfo(
        type=fields.type,
        nullable=fields.nullable,
        readonly=fields.readonly,
        default=fields.default,
    )


def htmlFromInfo(info: TargetInfo) -> list[t.NodeT]:
    deco: list[t.NodeT] = []
    if match := _SIMPLE_GENERIC_RE.match(info.type):
        # Simple higher-kinded types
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
