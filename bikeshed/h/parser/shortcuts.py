"""Bikeshed attribute-shortcut canonicalization and datablock class classification."""

from __future__ import annotations

from ... import config
from ... import messages as m
from .nodes import StartTag
from .stream import Stream

_DATABLOCK_CLASSES = frozenset(
    (
        "simpledef",
        "propdef",
        "descdef",
        "elementdef",
        "argumentdef",
        "railroad",
        "dom-tree",
        "biblio",
        "anchors",
        "link-defaults",
        "ignored-specs",
        "info",
        "highlight-grammar",
        "include",
        "include-code",
        "include-raw",
    ),
)

ATTR_SHORTCUTS = {
    "export": "data-export",
    "noexport": "data-noexport",
    "link-spec": "bs-link-spec",
    "data-link-spec": "bs-link-spec",
    "spec": "bs-link-spec",
    "link-status": "bs-link-status",
    "data-link-status": "bs-link-status",
    "status": "bs-link-status",
    "dfn-for": "data-dfn-for",
    "link-for": "bs-link-for",
    "data-link-for": "bs-link-for",
    "link-for-hint": "bs-link-for-hint",
    "data-link-for-hint": "bs-link-for-hint",
    "dfn-type": "data-dfn-type",
    "dfn-force": "bs-dfn-force",
    "data-dfn-force": "bs-dfn-force",
    "force": "bs-dfn-force",
    "section": "bs-section",
    "data-section": "bs-section",
    "data-section-display": "bs-section-display",
    "attribute-info": "bs-attribute-info",
    "data-attribute-info": "bs-attribute-info",
    "dict-member-info": "bs-dict-member-info",
    "data-dict-member-info": "bs-dict-member-info",
    "local-lt": "data-local-lt",
    "algorithm": "data-algorithm",
    "ignore": "bs-ignore",
    "data-var-ignore": "bs-ignore",
    "highlight": "bs-highlight",
    "nohighlight": "bs-nohighlight",
    "line-numbers": "bs-line-numbers",
    "no-line-numbers": "bs-no-line-numbers",
    "line-start": "bs-line-start",
    "line-highlight": "bs-line-highlight",
    "nocrossorigin": "bs-nocrossorigin",
    "data-opaque": "bs-opaque",
    "caniuse": "bs-caniuse",
    "no-autosize": "bs-no-autosize",
    "include-if": "bs-include-if",
    "exclude-if": "bs-exclude-if",
    "tracking-vector": "bs-tracking-vector",
    "heading": "bs-heading",
    "oldids": "bs-oldids",
    "assert": "bs-assert",
    "skip-existence-check": "bs-skip-existence-check",
    "pathprefix": "bs-pathprefix",
    "data-remote-issue-id": "bs-remote-issue-id",
    "data-no-self-link": "bs-no-self-link",
    "data-silently-dedup": "bs-silently-dedup",
    "data-okay-to-fail": "bs-okay-to-fail",
    "data-biblio-type": "bs-biblio-type",
    "data-biblio-status": "bs-biblio-status",
    "data-biblio-display": "bs-biblio-display",
    "data-biblio-obsolete": "bs-biblio-obsolete",
    "boilerplate": "bs-boilerplate",
    "data-no-idl": "bs-no-idl",
    "unmatched-idl-dfn": "bs-unmatched-idl-dfn",
    "data-no-cddl": "bs-no-cddl",
    "data-no-macros": "bs-no-macros",
    "data-deco": "bs-deco",
}

# Attributes that belong directly to `<index>` and must not be rewritten into dfn/link shortcuts.
_INDEX_OWN_ATTRS = frozenset(("export", "noexport", "spec", "status"))

# Common HTML attributes that can never be Bikeshed shortcuts, allowing single-attr tags to skip
# `canonicalizeShortcuts()`. Invariant: every entry must stay disjoint from `ATTR_SHORTCUTS`,
# `config.dfnTypes`, `config.linkTypes`, and contextual attrs (`for`, `lt`, `data-lt`, `link-type`,
# `data-link-type`, `type`).
_NON_SHORTCUT_ATTRS = frozenset(
    (
        "class",
        "id",
        "href",
        "src",
        "style",
        "rel",
        "alt",
        "colspan",
        "rowspan",
        "role",
        "aria-label",
        "lang",
        "dir",
        "tabindex",
    ),
)


def isDatablock(tag: StartTag, loc: str) -> str | None:
    """Return the single Bikeshed datablock class on `tag`, or `None` (logging an error if multiple match)."""
    classes = tag.getClasses()
    if not classes:
        return None
    types = [x for x in classes if isDatablockClass(x)]
    if len(types) == 0:
        return None
    elif len(types) == 1:
        return types[0]
    else:
        m.die(
            "Found {} classes on the <{}>, so can't tell which to process the block as. Please use only one.".format(
                config.englishFromList((f"'{x}'" for x in types), "and"),
                tag.tag,
            ),
            lineNum=loc,
        )
        return None


def isDatablockClass(text: str) -> bool:
    """Return True if `text` is a recognized Bikeshed datablock class name."""
    return text in _DATABLOCK_CLASSES


def canonicalizeShortcuts(tag: str, attrs: dict[str, str], s: Stream, start: int) -> None:
    """Rewrite Bikeshed shorthand attributes (like `export`, `for`, `lt`, and boolean dfn/link types) to canonical `bs-*`/`data-*` names in place."""
    if not attrs:
        return
    if len(attrs) == 1 and next(iter(attrs)) in _NON_SHORTCUT_ATTRS:
        return
    # NOTE: Ordering matters below — `ATTR_SHORTCUTS` renames (`ignore` -> `bs-ignore`,
    # `attribute-info` -> `bs-attribute-info`, etc.) and `dfnTypes` expansion (`data-dfn-type`)
    # must run before the contextual `for` checks at the bottom.
    toRename: list[tuple[str, str]] | None = None
    for oldAttr in attrs:
        if (newAttr := ATTR_SHORTCUTS.get(oldAttr)) is not None:
            if tag == "index" and oldAttr in _INDEX_OWN_ATTRS:
                continue
            if toRename is None:
                toRename = [(oldAttr, newAttr)]
            else:
                toRename.append((oldAttr, newAttr))
    if toRename is not None:
        for oldAttr, newAttr in toRename:
            attrs[newAttr] = attrs.pop(oldAttr)

    # Some of these attrs conflict with existing real attributes on some elements.
    # Instead, limit the search/transforms to the relevant elements.
    if tag in config.dfnElements:
        for dfnType, val in attrs.items():
            if dfnType in config.dfnTypes:
                if val == "":
                    del attrs[dfnType]
                    attrs["data-dfn-type"] = dfnType
                    break
                elif dfnType == "type" and val in config.dfnTypes:
                    m.die(
                        f"You used type={val}, which isn't valid. Instead use just {val} as a boolean attribute, or dfn-type={val}.",
                        lineNum=s.loc(start),
                    )
                    del attrs["type"]
                    break

    if tag in ("a", "l"):
        for linkType in attrs:
            if linkType in config.linkTypes:
                del attrs[linkType]
                attrs["data-link-type"] = linkType
                break

    if tag in ("a", "l", "bs-link"):
        if "link-type" in attrs:
            attrs["data-link-type"] = attrs.pop("link-type")
    else:
        if "link-type" in attrs:
            attrs["bs-link-type"] = attrs.pop("link-type")
        if "data-link-type" in attrs:
            attrs["bs-link-type"] = attrs.pop("data-link-type")

    if tag in config.dfnElements:
        if "lt" in attrs:
            attrs["data-lt"] = attrs.pop("lt")
    else:
        if "lt" in attrs:
            attrs["bs-lt"] = attrs.pop("lt")
        if "data-lt" in attrs:
            attrs["bs-lt"] = attrs.pop("data-lt")

    if tag in ("a", "l") and "for" in attrs:
        attrs["bs-link-for"] = attrs.pop("for")

    if (
        (tag == "dfn" and "bs-ignore" not in attrs)
        or (tag in ("h2", "h3", "h4", "h5", "h6") and "data-dfn-type" in attrs)
    ) and "for" in attrs:
        attrs["data-dfn-for"] = attrs.pop("for")

    if tag == "span" and ("bs-attribute-info" in attrs or "bs-dict-member-info" in attrs) and "for" in attrs:
        attrs["bs-for"] = attrs.pop("for")
