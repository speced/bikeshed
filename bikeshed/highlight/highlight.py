from __future__ import annotations

import dataclasses
import re

from .. import h, t
from .. import messages as m
from .grammarmanager import HighlightGrammarManager


def addSyntaxHighlighting(doc: t.SpecT) -> None:
    if doc.md.slimBuildArtifact:
        return
    normalizeHighlightMarkers(doc)

    usedGrammarLangs: set[str] = set()
    warnedLegacyLangs: set[str] = set()

    for gName, gPath in doc.md.highlightGrammars.items():
        doc.highlightGrammars.addGrammarPath(gName, gPath)

    # Note: `h.collectSyntaxHighlightables()` intentionally skips auto-generated `<code>` inside
    # `.idl` `<pre>`/`<xmp>` blocks (already handled by the enclosing block's WebIDL highlight).
    for el in h.collectSyntaxHighlightables(doc.body):
        # Find whether to highlight, and what the lang is
        lang = determineHighlightLang(doc, el)
        if lang == "none":
            el.set("data-language", "none")
        elif lang:
            if doc.highlightGrammars.hasGrammar(lang):
                usedGrammarLangs.add(lang)
                el.set("data-language", lang)
                el.addClass("highlight")
            else:
                if lang not in doc.md.legacyHighlights and lang not in warnedLegacyLangs:
                    warnedLegacyLangs.add(lang)
                    m.warn(
                        f"Highlighting '{lang}' uses the legacy slow highlighter. Recommend finding a TextMate grammar and using it with 'Highlight Grammar', or filing an issue on Bikeshed; see https://speced.github.io/bikeshed/#missing-languages.",
                        el=el,
                    )
                from . import legacy

                legacy.highlightEl(el, lang)
                doc.extraJC.addLegacySyntaxHighlighting()

        # Find whether to add line numbers
        ln = determineLineNumbers(doc, el)
        if ln.addNumbers or ln.highlights:
            addLineWrappers(el, ln)
            if ln.addNumbers:
                doc.extraJC.addLineNumbers()
            if ln.highlights:
                doc.extraJC.addLineHighlighting()

    if usedGrammarLangs:
        neededGrammars = doc.highlightGrammars.getGrammarsForLanguages(usedGrammarLangs, doc=doc)
        theme = doc.md.highlightTheme
        doc.extraJC.addSyntaxHighlighting(theme=theme, grammars=neededGrammars)


_HIGHLIGHTABLE_TAGS = frozenset(("pre", "xmp", "code"))


def determineHighlightLang(doc: t.SpecT, el: t.ElementT) -> str | None:
    # Either returns a normalized highlight lang,
    # "none" indicating highlighting was explicitly suppressed,
    # or None indicating the element shouldn't be highlighted.
    #
    # Once a highlightable (`<pre>`, `<xmp>`, `<code>`) activates highlighting (from any source),
    # none of its descendants can override it; they remain bound to that ancestor's language.
    # Conversely, a non-highlighting state (explicit, inherited, or default) can be overridden
    # by descendants to opt into highlighting.
    attr: str | None = None
    lang: str | None = None
    cur: t.ElementT | None = el
    while cur is not None:
        if cur is not el and cur.tag in _HIGHLIGHTABLE_TAGS:
            ancLang = determineHighlightLang(doc, cur)
            if ancLang and ancLang != "none":
                return None
        if attr is None:
            if cur.bsNohighlight:
                attr, lang = "bs-nohighlight", ""
            elif cur.rareBs is not None and "bs-highlight" in cur.rareBs:
                attr, lang = "bs-highlight", cur.rareBs["bs-highlight"]
        cur = cur.parent
    if attr == "bs-nohighlight":
        if wouldOtherwiseHighlight(doc, el):
            return "none"
        return None
    if attr == "bs-highlight":
        return normalizeLanguageName(lang)
    # Highlight-by-default, if applicable.
    if el.tag in ("pre", "xmp"):
        if el.hasClass("idl"):
            return "webidl"
        if el.hasClass("cddl"):
            return "cddl"
    return normalizeLanguageName(doc.md.defaultHighlight)


def wouldOtherwiseHighlight(doc: t.SpecT, el: t.ElementT) -> bool:
    if el.treeAttr("bs-highlight"):
        return True
    if el.tag in ("pre", "xmp") and (el.hasClass("idl") or el.hasClass("cddl")):
        return True
    if doc.md.defaultHighlight:
        return True
    return False


@dataclasses.dataclass
class LineNumberOptions:
    # Whether to add line numbers
    addNumbers: bool
    # What line number the snippet starts at
    startingLine: int
    # Which lines, if any, to specially highlight
    # (relative to the starting line)
    highlights: set[int]


def determineLineNumbers(doc: t.SpecT, el: t.ElementT) -> LineNumberOptions:
    if el.tag == "code":
        addLineNumbers = False
    else:
        lAttr, _ = el.closestAttr("bs-no-line-numbers", "bs-line-numbers")
        if lAttr == "bs-no-line-numbers":
            addLineNumbers = False
        elif lAttr == "bs-line-numbers":
            addLineNumbers = True
        else:
            addLineNumbers = doc.md.lineNumbers

    if (ls := el.get("bs-line-start")) is None:
        lineStart = 1
    else:
        try:
            lineStart = int(ls)
        except ValueError:
            m.die(f"line-start attribute must have an integer value. Got '{ls}'.", el=el)
            lineStart = 1

    lineHighlights = set()
    if (lh := el.get("bs-line-highlight")) is not None:
        lh = re.sub(r"\s*", "", lh)
        for item in lh.split(","):
            if "-" in item:
                # Range, format of DDD-DDD
                low, _, high = item.partition("-")
                try:
                    lowVal = int(low)
                    highVal = int(high)
                except ValueError:
                    m.die(f"Error parsing line-highlight range '{item}' - must be `int-int`.", el=el)
                    continue
                if lowVal >= highVal:
                    m.die(f"line-highlight ranges must be well-formed lo-hi - got '{item}'.", el=el)
                    continue
                lineHighlights.update(list(range(lowVal, highVal + 1)))
            else:
                try:
                    itemVal = int(item)
                except ValueError:
                    m.die(f"Error parsing line-highlight value '{item}' - must be integers.", el=el)
                    continue
                lineHighlights.add(itemVal)

    return LineNumberOptions(addLineNumbers, lineStart, lineHighlights)


def normalizeLanguageName(lang: str | None) -> str | None:
    return HighlightGrammarManager.normalizeLanguage(lang)


def normalizeHighlightMarkers(doc: t.SpecT) -> None:
    # Translate Prism-style highlighting into Pygment-style
    for el in h.findByLangClass(doc):
        if el.hasAttr("bs-highlight"):
            continue
        match = re.search(r"(?:lang|language)-(\w+)", el.get("class") or "")
        if match:
            el.set("bs-highlight", match.group(1))


def addLineWrappers(el: t.ElementT, options: LineNumberOptions) -> t.ElementT:
    # Wrap everything between each top-level newline with a line tag.
    # Add an attr for the line number, and if needed, the end line.
    linePairs: list[tuple[t.ElementT, t.ElementT]] = []
    for nodes in splitNodesByLinebreaks(el.childNodes(clear=True)):
        lineNoEl = h.E.span({"class": "line-no"})
        lineEl = h.E.span({"class": "line"}, *nodes)
        el.appendChild(lineNoEl, lineEl)
        linePairs.append((lineNoEl, lineEl))
    # Number the lines
    lineNumber = options.startingLine
    for lineNo, node in linePairs:
        if options.addNumbers or lineNumber in options.highlights:
            lineNo.set("data-line", str(lineNumber))
        if lineNumber in options.highlights:
            node.addClass("highlight-line")
            lineNo.addClass("highlight-line")
        internalNewlines = countInternalNewlines(node)
        if internalNewlines:
            for i in range(1, internalNewlines + 1):
                if (lineNumber + i) in options.highlights:
                    lineNo.addClass("highlight-line")
                    node.addClass("highlight-line")
                    lineNo.set("data-line", str(lineNumber))
            lineNumber += internalNewlines
            if options.addNumbers:
                lineNo.set("data-line-end", str(lineNumber))
        lineNumber += 1
    el.addClass("line-numbered")
    return el


def splitNodesByLinebreaks(nodes: t.NodeListT) -> t.Iterator[list[t.NodeT]]:
    line: list[t.NodeT] = []
    for node in nodes:
        if isinstance(node, str):
            while True:
                if "\n" in node:
                    pre, _, post = node.partition("\n")
                    line.append(pre)
                    yield line
                    line = []
                    node = post
                else:
                    line.append(node)
                    break
        else:
            line.append(node)
    if line:
        if len(line) == 1 and line[0] == "":
            # If the file ended with a newline,
            # the line array will just be a single empty string at this point;
            # don't emit that.
            return
        yield line


def countInternalNewlines(el: t.ElementT) -> int:
    count = 0
    for node in el.childNodes():
        if h.isElement(node):
            count += countInternalNewlines(node)
        else:
            assert isinstance(node, str)
            count += node.count("\n")
    return count
