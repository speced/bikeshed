from __future__ import annotations

from .. import messages as m
from .. import t


def missingExposed(doc: t.SpecT) -> None:
    """
    Checks that every IDL interface or namespace that exposes a JS object has an [Exposed] attribute.
    Specifically:
    * Any non-partial namespace
    * Any non-partial, non-mixin interface without [NoInterfaceObject] / [LegacyNoInterfaceObject]
    * Any non-partial callback interface that has constants in it.
    """
    if not doc.md.complainAbout["missing-exposed"]:
        return
    if not doc.hasWidl:
        return

    from ..idl import ast as idlAst

    for construct in doc.widl.constructs:
        extendedAttrs: list[str]
        if construct.extendedAttributes is None:
            extendedAttrs = []
        else:
            extendedAttrs = [x.name for x in construct.extendedAttributes if x.name is not None]
        if isinstance(construct, idlAst.Namespace):
            if not construct.partial and "Exposed" not in extendedAttrs:
                m.lint(
                    f"The '{construct.name}' namespace is missing an [Exposed] extended attribute. Does it need [Exposed=Window], or something more?",
                    lineNum=construct.nameLineNum,
                )
        elif isinstance(construct, idlAst.Interface):
            if (
                not construct.partial
                and not construct.isMixin
                and "Exposed" not in extendedAttrs
                and "NoInterfaceObject" not in extendedAttrs
                and "LegacyNoInterfaceObject" not in extendedAttrs
            ):
                m.lint(
                    f"The '{construct.name}' interface is missing an [Exposed] extended attribute. Does it need [Exposed=Window], or something more?",
                    lineNum=construct.nameLineNum,
                )
        elif isinstance(construct, idlAst.Callback):
            if (
                construct.interface is not None
                and not construct.interface.partial
                and any(member.idlType == "const" for member in construct.interface.members)
                and "Exposed" not in extendedAttrs
            ):
                m.lint(
                    f"The '{construct.name}' callback interface has constants, so it needs an [Exposed] extended attribute. Does it need [Exposed=Window], or something more?",
                    lineNum=construct.nameLineNum,
                )
