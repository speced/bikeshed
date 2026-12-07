from __future__ import annotations

from ... import t
from .blocks import parseBlockStream
from .indents import IndentChecker
from .nodes import (
    EndTag,
    ParserNode,
    RawElement,
    RawText,
    SafeElement,
    SafeText,
    SelfClosedTag,
    StartTag,
    Text,
)
from .parser import closeOpenElements, nodesFromStream
from .stream import MetadataSpansT, ParseConfig, Stream


def nodesFromHtml(
    data: str,
    config: ParseConfig,
    startLine: int = 1,
    closeElements: bool = False,
    context: str | StartTag | t.ElementT | None = None,
    *,
    blockMarkdown: bool = False,
) -> t.Generator[ParserNode, None, None]:
    """Parse `data` into a stream of `ParserNode`s, optionally running block Markdown and closing open elements."""
    s = Stream(data, startLine=startLine, config=config, blockParser=parseBlockStream)
    if blockMarkdown and config.markdownBlock:
        yield from parseBlockStream(s)
    else:
        yield from nodesFromStream(s, 0)
    if closeElements:
        yield from closeOpenElements(s, context=context)
    if blockMarkdown and config.markdownBlock and data.endswith("\n"):
        # parseBlockStream joins blocks with "\n" without a trailing newline; preserve one if the input ended with one.
        yield RawText(text="\n")


def initialDocumentParse(
    text: str,
    config: ParseConfig,
    startLine: int = 1,
    indentChecker: IndentChecker | None = None,
    metadataSpans: MetadataSpansT | None = None,
) -> list[ParserNode]:
    """Run the full single-pass document parse, expanding block/inline syntax, checking indentation, and closing tags."""
    # Adds `bs-line-number` / `bs-parse-context` via the emitted StartTags,
    # converts block Markdown (when enabled) and inline Bikeshed-isms into HTML,
    # records mixed-indentation lints when `indentChecker` is provided,
    # auto-skips pre-extracted metadata block spans (flagging any late metadata blocks as fatal errors),
    # and logs errors for any elements left open at EOF.

    s = Stream(
        text,
        startLine=startLine,
        config=config,
        blockParser=parseBlockStream,
        metadataSpans=metadataSpans,
    )
    if config.markdownBlock:
        nodes = parseBlockStream(s, indentChecker=indentChecker)
        nodes.extend(closeOpenElements(s))
        # parseBlockStream omits the final "\n"; restore it only if the source ended with one.
        if text.endswith("\n"):
            nodes.append(RawText(text="\n"))
    else:
        nodes = list(nodesFromStream(s, 0))
        if indentChecker is not None:
            indentChecker.checkNodes(nodes)
        nodes.extend(closeOpenElements(s))
    return nodes


def strFromNodes(nodes: t.Iterable[ParserNode]) -> str:
    """Serialize an iterable of `ParserNode`s back into an HTML string."""
    return "".join(str(node) for node in nodes)


def debugNode(node: ParserNode | list[ParserNode]) -> str:
    """Return a compact human-readable string representation of a `ParserNode` (or list of nodes) for debugging."""
    if isinstance(node, list):
        return "".join(debugNode(x) for x in node)
    if isinstance(node, StartTag):
        return f"<{node.tag} {node.loc}>"
    if isinstance(node, EndTag):
        return f"</{node.tag} {node.loc}>"
    if isinstance(node, (RawText, SafeText)):
        return f"<{type(node).__name__} {node.loc} {node.text!r}>"
    if isinstance(node, (RawElement, SafeElement)):
        return f"<{node.tag} {node.loc}>[omitted raw content]</>"
    if isinstance(node, SelfClosedTag):
        return f"<{node.tag} {node.loc} />"
    return repr(node)


def debugNodes(nodes: t.Iterable[ParserNode]) -> list[ParserNode]:
    """Print a debug representation of each node and return the materialized list."""
    nodes = list(nodes)
    print("=" * 50)  # noqa: T201
    for node in nodes:
        print(debugNode(node))  # noqa: T201
    return nodes


def parseText(
    text: str,
    config: ParseConfig,
    context: str | StartTag | t.ElementT | None,
    startLine: int = 1,
    closeElements: bool = False,
) -> str:
    """Parse `text` through the inline HTML/Bikeshed parser and return the serialized HTML string."""
    return strFromNodes(
        nodesFromHtml(text, config, startLine=startLine, closeElements=closeElements, context=context),
    )


def parseTitleNodes(
    text: str,
    config: ParseConfig,
    context: str | StartTag | t.ElementT | None = None,
    startLine: int = 1,
) -> list[ParserNode]:
    """Parse `text` for a `<title>` element, stripping all tag nodes so only `Text` nodes remain."""
    return [n for n in nodesFromHtml(text, config, startLine=startLine, context=context) if isinstance(n, Text)]


def parseTitle(
    text: str,
    config: ParseConfig,
    context: str | StartTag | t.ElementT | None = None,
    startLine: int = 1,
) -> str:
    """Parse `text` for a `<title>` element, stripping all tag nodes so only text remains."""
    return strFromNodes(parseTitleNodes(text, config, context=context, startLine=startLine))
