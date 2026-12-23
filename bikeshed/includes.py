from __future__ import annotations

import hashlib
import itertools
import re
import tarfile

from . import datablocks, h, t
from . import messages as m

if t.TYPE_CHECKING:
    from .InputSource import InputContent


class _IncludedSource(t.NamedTuple):
    path: str
    inputContent: InputContent


class LineRange(t.NamedTuple):
    start: int | None
    end: int | None


def _readIncludedSource(el: t.ElementT, doc: t.SpecT, blockKind: str) -> _IncludedSource | None:
    path = el.get("bs-path")
    if not path:
        m.die(
            f"Whoops, an {blockKind} block didn't get parsed correctly, so I can't include anything.",
            el=el,
        )
        el.remove()
        return None
    includedInputSource = doc.inputSource.relative(path)
    if includedInputSource is None:
        m.die(f"Tried to include a file at '{path}', but the current input type can't resolve relative paths.", el=el)
        el.remove()
        return None
    doc.recordDependencies(includedInputSource)
    try:
        inputContent = includedInputSource.read()
    except FileNotFoundError:
        m.die(f"Couldn't find {blockKind} file '{path}'.", el=el)
        el.remove()
        return None
    except (OSError, UnicodeDecodeError, tarfile.TarError) as err:
        m.die(f"Couldn't find {blockKind} file '{path}'. Error was:\n{err}", el=el)
        el.remove()
        return None
    return _IncludedSource(path, inputContent)


def processInclusions(doc: t.SpecT) -> None:
    iters = 0
    while True:
        # Loop because an include can contain more includes.
        iters += 1
        if iters > 1000:
            m.die("Looked for include-blocks more than 1000 times, something is wrong.")
            return
        els = [el for el in h.findByClass(doc, "include") if el.tag == "pre"]
        if not els:
            break
        for el in els:
            handleBikeshedInclude(el, doc)
    for el in h.findByClass(doc, "include-code"):
        if el.tag == "pre":
            handleCodeInclude(el, doc)
    for el in h.findByClass(doc, "include-raw"):
        if el.tag == "pre":
            handleRawInclude(el, doc)


def handleBikeshedInclude(el: t.ElementT, doc: t.SpecT) -> None:
    macros = {}
    for i in itertools.count(0):
        macroLine = el.get("bs-macro-" + str(i))
        if macroLine is None:
            break
        k, _, v = macroLine.partition(" ")
        macros[k.upper()] = v
    included = _readIncludedSource(el, doc, "include")
    if included is None:
        return
    path = included.path
    content = included.inputContent.content
    # hash the content + path together for identity
    # can't use just path, because they're relative; including "foo/bar.txt" might use "foo/bar.txt" further nested
    # can't use just content, because then you can't do the same thing twice.
    # combined does a good job unless you purposely pervert it
    hash = hashlib.md5((path + content).encode("utf-8")).hexdigest()
    if hashAttr := el.get("bs-hash"):
        # This came from another included file, check if it's a loop-include
        if hash in hashAttr:
            # WHOOPS
            m.die(f"Include loop detected - “{path}” is included in itself.", el=el)
            el.remove()
            return
        hash += " " + hashAttr
    depth = int(el.get("bs-depth") or "0")
    if depth > 100:
        # Just in case you slip past the nesting restriction
        m.die("Nesting depth > 100, literally wtf are you doing.", el=el)
        el.remove()
        return
    parseConfig = h.ParseConfig.fromSpec(
        doc,
        context=f"file '{path}' (included by a block on {h.approximateLineNumber(el)})",
    )
    macroAttr, _ = el.closestAttr("bs-no-macros", "bs-macros")
    if macroAttr == "bs-no-macros":
        parseConfig.inNoMacros = True
    if macros:
        parseConfig.macros = {**parseConfig.macros, **macros}
        if parseConfig.nodeMacros:
            parseConfig.nodeMacros = {k: v for k, v in parseConfig.nodeMacros.items() if k not in macros}
    nodes = h.nodesFromHtml(content, parseConfig, context=el, blockMarkdown=True)
    subtree = h.buildFragment(nodes)
    datablocks.transformDataBlocks(doc, subtree)
    for childInclude in subtree.iterElements("pre"):
        if childInclude.hasClass("include"):
            childInclude.set("bs-hash", hash)
            childInclude.set("bs-depth", str(depth + 1))
            if macroAttr is not None and childInclude.closestAttr("bs-no-macros", "bs-macros")[0] is None:
                childInclude.set(macroAttr, "")
    el.replaceWith(*subtree.clearChildren())


def handleCodeInclude(el: t.ElementT, doc: t.SpecT) -> None:
    included = _readIncludedSource(el, doc, "include-code")
    if included is None:
        return
    lines = included.inputContent.lines
    if codeShow := el.get("bs-code-show"):
        showLines = parseRangeString(codeShow, el=el)
        if len(showLines) == 0:
            pass
        elif len(showLines) >= 2:
            m.die(f"Can only have one include-code 'show' segment, got '{codeShow}'.", el=el)
            return
        else:
            start, end = showLines[0]
            if end:
                lines = lines[:end]
            if start:
                lines = lines[start - 1 :]
                if not el.get("bs-line-start"):
                    # If manually overridden, leave it alone,
                    # but otherwise DWIM.
                    el.set("bs-line-start", str(start))
    el.appendChild(*lines, allowEmpty=True)


def handleRawInclude(el: t.ElementT, doc: t.SpecT) -> None:
    included = _readIncludedSource(el, doc, "include-raw")
    if included is None:
        return
    path = included.path
    content = included.inputContent.content
    elLine = h.approximateLineNumber(el)
    rawContext = f"file '{path}' (included by an include-raw block on line {elLine})" if elLine else f"file '{path}'"
    subtree = h.parseRawHTML(content, context=rawContext)
    el.replaceWith(*subtree)


def parseRangeString(rangeStr: str, el: t.ElementT | None = None) -> list[LineRange]:
    rangeStr = re.sub(r"\s*", "", rangeStr)
    return [_f for _f in (parseSingleRange(x, el=el) for x in rangeStr.split(",")) if _f is not None]


def parseSingleRange(item: str, el: t.ElementT | None = None) -> LineRange | None:
    if "-" in item:
        # Range, format of DDD-DDD
        low: int | None
        high: int | None
        lowStr, _, highStr = item.partition("-")
        if lowStr == "*":
            low = None
        else:
            try:
                low = int(lowStr)
            except ValueError:
                m.die(f"Error parsing include-code 'show' range '{item}' - must be `int-int`.", el=el)
                return None
        if highStr == "*":
            high = None
        else:
            try:
                high = int(highStr)
            except ValueError:
                m.die(f"Error parsing include-code 'show' range '{item}' - must be `int-int`.", el=el)
                return None
        if low is not None and high is not None and low >= high:
            m.die(f"include-code 'show' ranges must be well-formed lo-hi - got '{item}'.", el=el)
            return None
        return LineRange(low, high)
    if item == "*":
        return None
    try:
        val = int(item)
        return LineRange(val, val)
    except ValueError:
        m.die(f"Error parsing include-code 'show' value '{item}' - must be an int or *.", el=el)
        return None
