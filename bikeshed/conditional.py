from __future__ import annotations

import dataclasses
import re

from . import h, t
from . import messages as m

if t.TYPE_CHECKING:
    from typing import Literal

    ConditionTypeT: t.TypeAlias = Literal["status", "text macro", "boilerplate"]

# Any element can have an include-if or exclude-if attribute,
# containing a comma-separated list of conditions (described below).
# If an element has include-if, it must match at least one condition,
# or else it's removed from the document.
# If an element has exclude-if, if it matches at least one condition,
# it's removed from the document.
# (An element can have both; both of the above conditions apply.)
#
# A condition is either a Status value, or a `!Foo: bar` custom metadata declaration,
# which is compared literally after trimming.
#
# The <if-wrapper> element is a special wrapper element
# that exists *solely* to support conditional inclusion,
# and which never appears in the output document.
# It must have a conditional attribute on it,
# and if it passes the checks,
# it's still removed from the document,
# but its children are left in its place.


def processConditionals(doc: t.SpecT, container: t.ElementT | None = None) -> None:
    if container is None:
        idx = doc.document.index
        assert idx is not None
        candidates: dict[t.ElementT, None] = {}
        if b := idx.byBs.get("bs-include-if"):
            candidates.update(b)
        if b := idx.byBs.get("bs-exclude-if"):
            candidates.update(b)
        if b := idx.byTag.get("if-wrapper"):
            candidates.update(b)
        els = idx.sortInDocumentOrder(candidates)
    else:
        els = [
            el
            for el in container.iterElements()
            if el.tag == "if-wrapper"
            or (el.rareBs is not None and ("bs-include-if" in el.rareBs or "bs-exclude-if" in el.rareBs))
        ]
    for el in els:
        if el.tag == "if-wrapper" and not el.hasAnyAttr("bs-include-if", "bs-exclude-if"):
            m.die(
                "<if-wrapper> elements must have an include-if and/or exclude-if attribute.",
                el=el,
            )
            el.remove()
            continue

        removeEl = False
        if (inCond := el.get("bs-include-if")) is not None:
            if not any(evalConditions(doc, el, inCond)):
                removeEl = True
        if not removeEl and (exCond := el.get("bs-exclude-if")) is not None:
            if any(evalConditions(doc, el, exCond)):
                removeEl = True

        if removeEl:
            el.remove()
            continue

        if el.tag == "if-wrapper":
            # Passed the tests, so just remove the wrapper
            el.replaceWith(*el.childNodes(clear=True))
            continue

        # Remove so repeated processConditionals() passes don't re-evaluate this element.
        el.removeAttr("bs-include-if", "bs-exclude-if")


def evalConditions(doc: t.SpecT, el: t.ElementT, conditionString: str) -> t.Generator[bool, None, None]:
    for cond in parseConditions(conditionString, el):
        if cond.type == "status":
            yield doc.doctype.status.looselyMatch(cond.value)
        elif cond.type == "text macro":
            for k in doc.macros:
                if k.upper() == cond.value:
                    yield True
                    break
            else:
                yield False
        elif cond.type == "boilerplate":
            yield h.hasByBsValue(doc, "bs-boilerplate", cond.value)
        else:
            m.die(
                f"Program error, some type of include/exclude-if condition wasn't handled: '{cond!r}'. Please report!",
                el,
            )
            yield False


@dataclasses.dataclass(slots=True)
class Condition:
    type: ConditionTypeT
    value: str


def parseConditions(s: str, el: t.ElementT | None = None) -> t.Generator[Condition, None, None]:
    for sub in s.split(","):
        sub = sub.strip()
        if sub == "":
            continue
        if re.match(r"([\w-]+/)?[\w-]+$", sub):
            yield Condition(type="status", value=sub)
            continue
        match = re.match(r"text macro:\s*(.+)$", sub, re.I)
        if match:
            yield Condition(type="text macro", value=match.group(1).strip())
            continue
        match = re.match(r"boilerplate:\s*(.+)$", sub, re.I)
        if match:
            yield Condition(type="boilerplate", value=match.group(1).strip())
            continue
        m.die(f"Unknown include/exclude-if condition '{sub}'", el=el)
        continue
