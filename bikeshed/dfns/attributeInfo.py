from __future__ import annotations

import dataclasses
import re

from .. import config, h, t
from .. import messages as m
from ..translate import _t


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
        if dfnFor := dfn.get("data-dfn-for"):
            forVals = config.splitForValues(dfnFor)
            if forVals:
                spanFor = ", ".join(f"{forVal}/{spanFor}" for forVal in forVals)
        # If there's whitespace after the dfn, clear it out
        dfn.removeTrailingWhitespaceSibling()
        dfn.insertAfterText(", ", h.E.span({attrName: "", "bs-for": spanFor}))


def fillAttributeInfoSpans(doc: t.SpecT) -> None:
    spans = [el for el in h.findByBs(doc, "bs-attribute-info", "bs-dict-member-info") if el.tag == "span"]
    if not spans:
        return

    for el in spans:
        if not el.isEmpty():
            # Manually filled, skip
            continue

        infos = getTargetInfos(doc, el)
        if not infos:
            continue

        el.appendChild(*htmlFromInfos(infos))


_SIMPLE_GENERIC_RE = re.compile(r"(\w+)<(\w+(?:\s*,\s*\w+)*)>")


@dataclasses.dataclass(frozen=True)
class TargetInfo:
    type: str
    nullable: bool = False
    readonly: bool = False
    default: str | None = None
    container: str | None = None

    def signature(self) -> tuple[str, bool, bool, str | None]:
        return (self.type, self.nullable, self.readonly, self.default)


def _parseForTargets(rawFor: str) -> list[tuple[str | None, str]]:
    """Parse `bs-for` into unique `(containerName, memberName)` pairs in order."""
    targets: list[tuple[str | None, str]] = []
    for entry in config.splitForValues(rawFor):
        if "/" in entry:
            container, member = entry.split("/", 1)
            targets.append((container.strip() or None, member.strip()))
        else:
            targets.append((None, entry))
    return config.uniqueList(targets)


def getTargetInfos(
    doc: t.SpecT,
    el: t.ElementT,
) -> list[TargetInfo] | None:
    if el.get("bs-attribute-info") is not None:
        refType = "attribute"
    else:
        refType = "dict-member"

    referencedAttribute = el.get("bs-for")
    if not referencedAttribute:
        m.die("Missing for='' reference in attribute info span.", el=el)
        return None

    targetSpecs = _parseForTargets(referencedAttribute)
    if not targetSpecs:
        m.die("Missing for='' reference in attribute info span.", el=el)
        return None

    resolved: list[TargetInfo] = []
    hadError = False
    for containerName, memberName in targetSpecs:
        if not memberName:
            m.die("Missing for='' reference in attribute info span.", el=el)
            hadError = True
            continue
        targets = doc.widl.findTypedMembers(refType, memberName, containerName) if doc.hasWidl else []
        targetLabel = f"{containerName}/{memberName}" if containerName else memberName
        if len(targets) == 0:
            m.die(f"Couldn't find target {targetLabel} '{refType}'.", el=el)
            hadError = True
            continue
        if len(targets) > 1:
            m.die(f"Multiple potential target {targetLabel}s '{refType}'.", el=el)
            hadError = True
            continue
        fields = targets[0].targetInfoFields()
        resolved.append(
            TargetInfo(
                type=fields.type,
                nullable=fields.nullable,
                readonly=fields.readonly,
                default=fields.default,
                container=containerName,
            ),
        )

    if hadError or not resolved:
        return None
    return resolved


def htmlFromInfos(infos: list[TargetInfo]) -> list[t.NodeT]:
    grouped: dict[tuple[str, bool, bool, str | None], list[TargetInfo]] = {}
    for info in infos:
        grouped.setdefault(info.signature(), []).append(info)

    if len(grouped) == 1:
        return htmlFromInfo(infos[0])

    deco: list[t.NodeT] = []
    for idx, group in enumerate(grouped.values()):
        if idx > 0:
            deco.append(";")
        deco.extend(htmlFromInfo(group[0]))
        containers = config.uniqueList(info.container for info in group if info.container is not None)
        if containers:
            links = [h.E.a({"data-link-type": "idl-name"}, name) for name in containers]
            deco.extend([_t(" (for "), *config.intersperse(links, ", "), ")"])
    return deco


def htmlFromInfo(info: TargetInfo) -> list[t.NodeT]:
    deco: list[t.NodeT] = []
    if match := _SIMPLE_GENERIC_RE.match(info.type):
        # Simple higher-kinded types
        types = [h.E.a({"data-link-type": "idl-name"}, x.strip()) for x in match.group(2).split(",")]
        deco.extend([_t(" of type "), match[1], "<", *config.intersperse(types, ", "), ">"])
    elif "<" in info.type or "(" in info.type:
        # Unions or more-complex higher-kinded types
        # Currently just bail, but I need to address this at some point.
        deco.extend(
            [
                _t(" of type "),
                h.E.code({"class": "idl-code"}, info.type),
            ],
        )
    else:
        # Everything else
        deco.extend(
            [
                _t(" of type "),
                h.E.a({"data-link-type": "idl-name"}, info.type),
            ],
        )

    if info.readonly:
        deco.append(_t(", readonly"))
    if info.nullable:
        deco.append(_t(", nullable"))
    if info.default is not None:
        deco.append(_t(", defaulting to "))
        deco.append(h.E.code(info.default))

    return deco
