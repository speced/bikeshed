from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os

from .. import t
from . import utils

if t.TYPE_CHECKING:
    import kdl

    # Compact positional list encodings stored in `doctypes.json` (version 1):
    # Status: [name, longName, requires, groupTypes]
    SerializedStatus: t.TypeAlias = tuple[str, str, list[str], list[str]] | list[t.Any]
    # Group: [name, privSec, requires, type]
    SerializedGroup: t.TypeAlias = tuple[str, bool, list[str], str] | list[t.Any]
    # Org: [name, groups, statuses]
    SerializedOrg: t.TypeAlias = tuple[str, list[SerializedGroup], list[SerializedStatus]] | list[t.Any]

    class DoctypesCacheDict(t.TypedDict):
        version: int
        genericStatuses: list[list[t.Any]]
        orgs: list[list[t.Any]]
        sourceHash: t.NotRequired[str]


DOCTYPES_CACHE_VERSION = 1


@dataclasses.dataclass
class Doctype:
    org: Org
    group: Group
    status: Status

    def __str__(self) -> str:
        return f"Doctype<org={self.org.name}, group={self.group.fullName()}, status={self.status.fullName()}>"


@dataclasses.dataclass
class DoctypeManager:
    genericStatuses: dict[str, Status] = dataclasses.field(default_factory=dict)
    orgs: dict[str, Org] = dataclasses.field(default_factory=dict)

    @staticmethod
    def fromKdlStr(data: str) -> DoctypeManager:
        # Lazy-loaded so specs hitting the `doctypes.json` cache never pay `kdl` import cost.
        import kdl as kdlMod

        self = DoctypeManager()
        # Default `version="auto"` tries KDL 2 first and falls back to KDL 1 so older
        # live/remote `doctypes.kdl` files from `bikeshed-boilerplate` continue parsing.
        kdlDoc = kdlMod.parse(data)

        for node in kdlDoc.getAll("status"):
            status = Status.fromKdlNode(node)
            self.genericStatuses[status.name] = status

        for node in kdlDoc.getAll("org"):
            org = Org.fromKdlNode(node)
            self.orgs[org.name] = org

        return self

    def toJsonDict(self, *, sourceHash: str | None = None) -> DoctypesCacheDict:
        # Encoded as compact positional lists (not per-object dicts) to keep `doctypes.json` small
        # and fast to parse; bump `DOCTYPES_CACHE_VERSION` if the field order ever changes.
        data: DoctypesCacheDict = {
            "version": DOCTYPES_CACHE_VERSION,
            "genericStatuses": [[s.name, s.longName, s.requires, s.groupTypes] for s in self.genericStatuses.values()],
            "orgs": [
                [
                    o.name,
                    [[g.name, g.privSec, g.requires, g.type] for g in o.groups.values()],
                    [[s.name, s.longName, s.requires, s.groupTypes] for s in o.statuses.values()],
                ]
                for o in self.orgs.values()
            ],
        }
        if sourceHash is not None:
            data["sourceHash"] = sourceHash
        return data

    @staticmethod
    def fromJsonDict(data: t.Mapping[str, t.Any]) -> DoctypeManager:
        if data.get("version") != DOCTYPES_CACHE_VERSION:
            msg = f"Unsupported doctypes cache version: {data.get('version')!r}"
            raise ValueError(msg)
        self = DoctypeManager()
        for name, longName, requires, groupTypes in data["genericStatuses"]:
            status = Status(name, longName, NIL_ORG, list(requires), list(groupTypes))
            self.genericStatuses[name] = status
        for orgName, groupsRaw, statusesRaw in data["orgs"]:
            org = Org(orgName)
            for gName, privSec, requires, groupType in groupsRaw:
                org.groups[gName] = Group(gName, privSec, org, list(requires), groupType)
            for sName, longName, requires, groupTypes in statusesRaw:
                org.statuses[sName] = Status(sName, longName, org, list(requires), list(groupTypes))
            self.orgs[orgName] = org
        return self

    @staticmethod
    def fromKdlFile(kdlPath: str, cachePath: str | None = None) -> DoctypeManager:
        """
        Load doctypes from `kdlPath`, using and automatically maintaining a companion
        JSON cache at `cachePath` keyed by the SHA-256 hash of `kdlPath`.
        """
        with open(kdlPath, "rb") as fh:
            kdlBytes = fh.read()
        sourceHash = hashlib.sha256(kdlBytes).hexdigest()

        if cachePath is not None and os.path.isfile(cachePath):
            try:
                with open(cachePath, encoding="utf-8") as fh:
                    cached = json.loads(fh.read())
                if (
                    isinstance(cached, dict)
                    and cached.get("version") == DOCTYPES_CACHE_VERSION
                    and cached.get("sourceHash") == sourceHash
                ):
                    return DoctypeManager.fromJsonDict(cached)
            except (ValueError, KeyError, TypeError, OSError):
                pass

        mgr = DoctypeManager.fromKdlStr(kdlBytes.decode("utf-8"))
        if cachePath is not None:
            _writeDoctypesCache(cachePath, mgr.toJsonDict(sourceHash=sourceHash))
        return mgr

    def getStatuses(self, name: str) -> list[Status]:
        statuses = []
        if name in self.genericStatuses:
            statuses.append(self.genericStatuses[name])
        for org in self.orgs.values():
            if name in org.statuses:
                statuses.append(org.statuses[name])
        return statuses

    def getStatus(self, orgName: str | None, statusName: str, allowGeneric: bool = False) -> Status | None:
        # Note that a None orgName does *not* indicate we don't care,
        # it's specifically statuses *not* restricted to an org.
        if orgName is None:
            return self.genericStatuses.get(statusName)
        elif orgName in self.orgs:
            statusInOrg = self.orgs[orgName].statuses.get(statusName)
            if statusInOrg:
                return statusInOrg
            elif allowGeneric:
                return self.genericStatuses.get(statusName)
            else:
                return None
        else:
            return None

    def getGroups(self, orgName: str | None, groupName: str) -> list[Group]:
        # Unlike Status, if org is None we'll just grab whatever group matches.
        groups = []
        for org in self.orgs.values():
            if orgName is not None and org.name != orgName:
                continue
            if groupName in org.groups:
                groups.append(org.groups[groupName])
        return groups

    def getGroup(self, orgName: str | None, groupName: str) -> Group | None:
        # If Org is None, and there are multiple groups with that name, fail to find.
        groups = self.getGroups(orgName, groupName)
        if len(groups) == 1:
            return groups[0]
        else:
            return None

    def getOrg(self, orgName: str) -> Org | None:
        return self.orgs.get(orgName)

    def getDoctype(self, orgName: str | None, groupName: str | None, statusName: str | None) -> Doctype:
        org, group, status = utils.canonicalize(self, orgName, groupName, statusName)
        return Doctype(org if org else NIL_ORG, group if group else NIL_GROUP, status if status else NIL_STATUS)


@dataclasses.dataclass
class Org:
    name: str
    groups: dict[str, Group] = dataclasses.field(default_factory=dict)
    statuses: dict[str, Status] = dataclasses.field(default_factory=dict)

    @staticmethod
    def fromKdlNode(node: kdl.Node) -> Org:
        name = t.cast(str, node(0)).upper()
        self = Org(name)
        for child in node.getAll("group"):
            g = Group.fromKdlNode(child, org=self)
            self.groups[g.name] = g
        for child in node.getAll("status"):
            s = Status.fromKdlNode(child, org=self)
            self.statuses[s.name] = s
        return self

    def __bool__(self) -> bool:
        return self != NIL_ORG


NIL_ORG = Org("(not provided)")


@dataclasses.dataclass
class Group:
    name: str
    privSec: bool
    org: Org
    requires: list[str] = dataclasses.field(default_factory=list)
    type: str | None = None

    def fullName(self) -> str:
        if self.org:
            return self.org.name + "/" + self.name
        else:
            return self.name

    @staticmethod
    def fromKdlNode(node: kdl.Node, org: Org) -> Group:
        name = t.cast(str, node(0)).upper()
        privSec = t.cast(bool, node.getEntry("priv-sec", False))
        rawType = node.getEntry("type", None)
        groupType = str(rawType).lower() if rawType is not None else None
        self = Group(name, privSec, org, type=groupType)
        for n in node.getAll("requires"):
            self.requires.extend(t.cast("list[str]", n.getArgs((..., str))))
        return self

    def __bool__(self) -> bool:
        return self != NIL_GROUP


NIL_GROUP = Group("(not provided)", privSec=False, org=NIL_ORG)


@dataclasses.dataclass
class Status:
    name: str
    longName: str
    org: Org
    requires: list[str] = dataclasses.field(default_factory=list)
    groupTypes: list[str] = dataclasses.field(default_factory=list)

    def fullName(self) -> str:
        if self.org:
            return self.org.name + "/" + self.name
        else:
            return self.name

    def looselyMatch(self, rawStatus: str) -> bool:
        orgName, statusName = utils.splitOrg(rawStatus)
        if statusName and self.name.upper() != statusName.upper():
            return False
        if orgName and self.org.name != orgName.upper():
            return False
        return True

    @staticmethod
    def fromKdlNode(node: kdl.Node, org: Org | None = None) -> Status:
        if org is None:
            org = NIL_ORG
        name = t.cast(str, node(0)).upper()
        longName = t.cast(str, node(1))
        self = Status(name, longName, org)
        for n in node.getAll("requires"):
            self.requires.extend(t.cast("list[str]", n.getArgs((..., str))))
        for n in node.getAll("group-types"):
            self.groupTypes.extend(str(x).lower() for x in n.getArgs((..., str)))
        return self

    def __bool__(self) -> bool:
        return self != NIL_STATUS


NIL_STATUS = Status("(not provided)", "", org=NIL_ORG)


def _writeDoctypesCache(cachePath: str, payload: DoctypesCacheDict) -> None:
    """Atomically write the JSON cache; silently skip on read-only installs (`OSError`)."""
    tmpPath = f"{cachePath}.{os.getpid()}.{id(payload)}.tmp"
    try:
        with open(tmpPath, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
        os.replace(tmpPath, cachePath)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmpPath)
