from __future__ import annotations

import re

from .. import h, t
from .. import messages as m

_KEYWORDS_RE = re.compile(r"\b(may|must|should|shall|optional|recommended|required)\b")


def accidental2119(doc: t.SpecT) -> None:
    """
    Looks for usage of 2119 keywords in non-normative sections.
    You can override this, allowing the keyword,
    by putting an "allow-2119" class on the text's containing element specifically
    (not an ancestor, to avoid accidentally over-silencing).
    """
    if not doc.md.complainAbout["accidental-2119"]:
        return

    # Query only elements carrying an informative class via `DocumentIndex.byClass` instead of
    # walking the entire DOM; `isTopLevelNonNormInBody` filters out nested informative blocks
    # (already covered by their ancestor's walk) and anything outside `<body>`.
    informativeClasses = doc.informativeClassSet
    nonNormRoots = h.findByClass(doc, *informativeClasses)
    if not nonNormRoots:
        return

    body = doc.body
    keywordsSearch = _KEYWORDS_RE.search

    def isTopLevelNonNormInBody(el: t.ElementT) -> bool:
        if el is body:
            return True
        cur = el.parent
        while cur is not None:
            if cur.classes and not cur.classes.isdisjoint(informativeClasses):
                return False
            if cur is body:
                return True
            cur = cur.parent
        return False

    def searchFor2119(el: t.ElementT) -> None:
        if h.isNormative(doc, el):
            # 2119 is fine, just look at children
            pass
        elif el.classes is not None and "allow-2119" in el.classes:
            # Override 2119 detection on this element's text specifically,
            # so you can use the keywords in examples *describing* the keywords.
            pass
        else:
            for child in el.children:
                if isinstance(child, str) and keywordsSearch(child):
                    m.lint(
                        f"RFC2119 keyword in non-normative section (use: might, can, has to, or override with <span class=allow-2119>): {child}",
                        el=el,
                    )
        for childEl in el.iterChildElements():
            searchFor2119(childEl)

    for root in nonNormRoots:
        if isTopLevelNonNormInBody(root):
            searchFor2119(root)
