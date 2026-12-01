from __future__ import annotations

from .. import config, h, t
from . import ast


def nodesFromType(idlType: ast.IdlType) -> t.ElementT:
    return h.E.code({"class": "idl"}, *_nodesFromType(idlType))


def _nodesFromExtAttr(ea: ast.ExtendedAttribute) -> list[t.NodeT]:
    if ea.kind == ast.EXT_NO_ARGS:
        return [h.E.a({"data-link-type": "extended-attribute"}, str(ea))]
    if ea.kind == ast.EXT_IDENT:
        assert ea.valueToks is not None
        return [
            h.E.a({"data-link-type": "extended-attribute"}, ea.stream.texts[ea.attrTok]),
            "=",
            ea.stream.texts[ea.valueToks[0]],
        ]
    if ea.kind == ast.EXT_IDENT_LIST:
        assert ea.valueToks is not None
        nodes: list[t.NodeT] = [
            h.E.a({"data-link-type": "extended-attribute"}, ea.stream.texts[ea.attrTok]),
            "=(",
        ]
        for idx, tokIdx in enumerate(ea.valueToks):
            if idx > 0:
                nodes.append(", ")
            nodes.append(h.E.a({"data-link-type": "idl-name"}, ea.stream.texts[tokIdx]))
        nodes.append(")")
        return nodes
    return [str(ea)]


def _nodesFromType(idlType: ast.IdlType) -> list[t.NodeT]:
    head: list[t.NodeT] = []
    if idlType.extAttrs is not None:
        head.append("[")
        head.extend(config.flatIntersperse([_nodesFromExtAttr(ea) for ea in idlType.extAttrs.attributes], [", "]))
        head.append("]")
        head.append(" ")

    suffix = idlType.suffixText
    tail: list[t.NodeT] = [suffix] if suffix else []
    kind = idlType.kind

    if kind == ast.TYPE_ANY:
        body: list[t.NodeT] = [h.E.a({"data-link-type": "idl-name"}, idlType.unattributedText)]
        return [*head, *body] if head else body

    if kind in (ast.TYPE_PRIMITIVE, ast.TYPE_STRING, ast.TYPE_BUFFER, ast.TYPE_OBJECT, ast.TYPE_NAMED):
        baseText = idlType.stream.slice(idlType.innerStartTok, idlType.baseEndTok)
        body = [h.E.a({"data-link-type": "idl-name"}, baseText)]
        return [*head, *body, *tail]

    if kind == ast.TYPE_SEQUENCE:
        assert idlType.innerType is not None
        seqName = idlType.name or "sequence"
        linkType = "interface" if seqName in ("FrozenArray", "ObservableArray") else "dfn"
        return [
            *head,
            h.E.a({"data-link-type": linkType}, seqName),
            "<",
            *_nodesFromType(idlType.innerType),
            ">",
            *tail,
        ]

    if kind == ast.TYPE_PROMISE:
        assert idlType.innerType is not None
        return [
            *head,
            h.E.a({"data-link-type": "interface"}, "Promise"),
            "<",
            *_nodesFromType(idlType.innerType),
            ">",
            *tail,
        ]

    if kind == ast.TYPE_RECORD:
        assert idlType.innerType is not None
        keyText = idlType.stream.texts[idlType.keyTok]
        return [
            *head,
            h.E.a({"data-link-type": "dfn", "bs-link-spec": "webidl"}, "record"),
            "<",
            h.E.a({"data-link-type": "idl-name"}, keyText),
            ", ",
            *_nodesFromType(idlType.innerType),
            ">",
            *tail,
        ]

    if kind == ast.TYPE_UNION:
        assert idlType.unionMembers is not None
        return [
            *head,
            "(",
            *config.flatIntersperse([_nodesFromType(m) for m in idlType.unionMembers], [" or "]),
            ")",
            *tail,
        ]

    return [*head, str(idlType)]
