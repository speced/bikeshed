# Profile analysis data structures, cProfile stats aggregation, call-tree
# construction, and JSON serialization.

from __future__ import annotations

import cProfile
import dataclasses
import enum
import os
import pstats
import re

from .. import t

if t.TYPE_CHECKING:
    from ..Spec import PhaseRecord


class FunctionCategory(enum.StrEnum):
    """Source origin category for a profiled function."""

    BIKESHED = "bikeshed"
    DEPENDENCY = "dependency"
    STDLIB = "stdlib"
    BUILTIN = "built-in"


class FunctionKey(t.NamedTuple):
    """Unique identifier for a profiled function (file path, line number, and function name)."""

    filename: str
    line: int
    funcName: str


@dataclasses.dataclass
class CallerInfo:
    """Aggregated call statistics for a single caller invoking a profiled function."""

    key: FunctionKey
    name: str
    location: str
    category: FunctionCategory
    ncalls: int
    cumtime: float
    percentOfCallee: float


@dataclasses.dataclass
class CalleeInfo:
    """Aggregated call statistics for a single callee invoked by a profiled function."""

    key: FunctionKey
    name: str
    location: str
    category: FunctionCategory
    ncalls: int
    cumtime: float
    percentOfCaller: float


@dataclasses.dataclass
class FunctionStat:
    """Timing metrics, call counts, classification, and call-graph edges for a profiled function."""

    key: FunctionKey
    name: str
    filename: str
    line: int
    location: str
    category: FunctionCategory
    ncalls: int
    pcalls: int  # primitive calls
    tottime: float
    cumtime: float
    tottimePercent: float
    cumtimePercent: float
    percallTot: float
    percallCum: float
    callers: list[CallerInfo] = dataclasses.field(default_factory=list)
    callees: list[CalleeInfo] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class CallTreeNode:
    """Node in a hierarchical call tree used for flamegraphs and JSON export."""

    name: str
    location: str
    category: FunctionCategory
    cumtime: float
    tottime: float
    ncalls: int
    percent: float
    children: list[CallTreeNode] = dataclasses.field(default_factory=list)

    def toDict(self) -> dict[str, t.Any]:
        """Serialize this call tree node and its descendants into a JSON-compatible dictionary."""
        return {
            "name": self.name,
            "location": self.location,
            "category": self.category,
            "cumtime": self.cumtime,
            "tottime": self.tottime,
            "ncalls": self.ncalls,
            "percent": self.percent,
            "children": [c.toDict() for c in self.children],
        }


@dataclasses.dataclass
class ProfileAnalysis:
    """Complete analyzed results of a profiling run, including phases, function stats, and call tree."""

    targetName: str
    totalWallTime: float
    totalCpuTime: float
    totalCalls: int
    primitiveCalls: int
    phases: list[PhaseRecord]
    functions: dict[FunctionKey, FunctionStat]
    bikeshedFunctions: list[FunctionStat]
    topOverallFunctions: list[FunctionStat]
    stats: pstats.Stats
    callTree: CallTreeNode | None = None


def getBikeshedRoot() -> str:
    """Return the absolute path to the Bikeshed package directory."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def categorizeFunction(filename: str, bikeshedRoot: str) -> tuple[FunctionCategory, str]:
    """Classify a source filename into (category, displayLocation)."""
    if filename.startswith("<") or filename == "~":
        return FunctionCategory.BUILTIN, filename

    normPath = os.path.normpath(filename)
    if normPath.startswith(bikeshedRoot):
        rel = os.path.relpath(normPath, bikeshedRoot)
        return FunctionCategory.BIKESHED, rel

    if "site-packages" in normPath or "dist-packages" in normPath:
        parts = normPath.replace("\\", "/").split("/")
        if "site-packages" in parts:
            idx = parts.index("site-packages")
            rel = "/".join(parts[idx + 1 :])
            return FunctionCategory.DEPENDENCY, rel
        if "dist-packages" in parts:
            idx = parts.index("dist-packages")
            rel = "/".join(parts[idx + 1 :])
            return FunctionCategory.DEPENDENCY, rel
        return FunctionCategory.DEPENDENCY, os.path.basename(normPath)

    # Standard library or local python
    if "/lib/python" in normPath or "\\lib\\python" in normPath:
        parts = re.split(r"[/\\]lib[/\\]python\d+\.\d+[/\\]?", normPath)
        if len(parts) > 1:
            return FunctionCategory.STDLIB, parts[-1]
        return FunctionCategory.STDLIB, os.path.basename(normPath)

    return FunctionCategory.STDLIB, os.path.basename(normPath)


def analyzeProfile(
    pr: cProfile.Profile,
    wallTime: float,
    phases: list[PhaseRecord],
    targetName: str,
    *,
    rootFilter: str | None = None,
    leafFilter: str | None = None,
) -> ProfileAnalysis:
    """Convert raw cProfile stats and phase timings into a structured ProfileAnalysis."""
    ps = pstats.Stats(pr)
    psAny = t.cast("t.Any", ps)
    bikeshedRoot = getBikeshedRoot()

    totalCpuTime = float(psAny.total_tt)
    totalCalls = int(psAny.total_calls)
    primitiveCalls = int(psAny.prim_calls)

    effectiveTotalTime = max(wallTime, totalCpuTime, 0.000001)

    rawStats = dict(psAny.stats)

    # First pass: categorize and build initial FunctionStat objects
    fnStats: dict[FunctionKey, FunctionStat] = {}
    for rawKey, (cc, nc, tt, ct, _) in rawStats.items():
        key = FunctionKey(*rawKey)
        category, loc = categorizeFunction(key.filename, bikeshedRoot)
        displayLoc = f"{loc}:{key.line}" if key.line > 0 else loc
        totPct = (tt / effectiveTotalTime) * 100.0
        cumPct = (ct / effectiveTotalTime) * 100.0
        percallTot = tt / max(1, nc)
        percallCum = ct / max(1, nc)
        fnStats[key] = FunctionStat(
            key=key,
            name=key.funcName,
            filename=key.filename,
            line=key.line,
            location=displayLoc,
            category=category,
            ncalls=cc,
            pcalls=nc,
            tottime=tt,
            cumtime=ct,
            tottimePercent=totPct,
            cumtimePercent=cumPct,
            percallTot=percallTot,
            percallCum=percallCum,
        )

    # Second pass: compute callers and callees
    for rawCalleeKey, (_, _, _, calleeCt, callersDict) in rawStats.items():
        calleeKey = FunctionKey(*rawCalleeKey)
        calleeStat = fnStats[calleeKey]
        for rawCallerKey, callerInfo in callersDict.items():
            callerKey = FunctionKey(*rawCallerKey)
            if callerKey not in fnStats:
                continue
            callerStat = fnStats[callerKey]
            callerCc, _, _, callerCumtime = callerInfo
            pctOfCallee = (callerCumtime / max(calleeCt, 0.000001)) * 100.0
            pctOfCaller = (callerCumtime / max(callerStat.cumtime, 0.000001)) * 100.0

            calleeStat.callers.append(
                CallerInfo(
                    key=callerKey,
                    name=callerStat.name,
                    location=callerStat.location,
                    category=callerStat.category,
                    ncalls=callerCc,
                    cumtime=callerCumtime,
                    percentOfCallee=pctOfCallee,
                ),
            )

            callerStat.callees.append(
                CalleeInfo(
                    key=calleeKey,
                    name=calleeStat.name,
                    location=calleeStat.location,
                    category=calleeStat.category,
                    ncalls=callerCc,
                    cumtime=callerCumtime,
                    percentOfCaller=pctOfCaller,
                ),
            )

    # Sort callers and callees by cumtime descending
    for stat in fnStats.values():
        stat.callers.sort(key=lambda c: c.cumtime, reverse=True)
        stat.callees.sort(key=lambda c: c.cumtime, reverse=True)

    # Build sorted lists
    bikeshedList = [s for s in fnStats.values() if s.category == FunctionCategory.BIKESHED]
    bikeshedList.sort(key=lambda s: s.cumtime, reverse=True)

    allList = list(fnStats.values())
    allList.sort(key=lambda s: s.cumtime, reverse=True)

    # Build Call Tree
    callTree = buildCallTree(
        fnStats=fnStats,
        totalTime=effectiveTotalTime,
        rootFilter=rootFilter,
        leafFilter=leafFilter,
    )

    return ProfileAnalysis(
        targetName=targetName,
        totalWallTime=wallTime,
        totalCpuTime=totalCpuTime,
        totalCalls=totalCalls,
        primitiveCalls=primitiveCalls,
        phases=phases,
        functions=fnStats,
        bikeshedFunctions=bikeshedList,
        topOverallFunctions=allList,
        stats=ps,
        callTree=callTree,
    )


def buildCallTree(
    fnStats: dict[FunctionKey, FunctionStat],
    totalTime: float,
    rootFilter: str | None = None,
    leafFilter: str | None = None,
) -> CallTreeNode:
    """Build a pruned hierarchical call tree from function statistics, optionally filtered by root or leaf."""
    minTimeThreshold = totalTime * 0.002  # ignore branches < 0.2% of total

    # Find root candidates
    roots: list[FunctionKey] = []
    if rootFilter:
        for k, stat in fnStats.items():
            if rootFilter in stat.name or rootFilter in stat.location:
                roots.append(k)
    else:
        # Candidate roots: functions with no callers or no callers in fnStats
        for k, stat in fnStats.items():
            if not stat.callers and stat.cumtime >= minTimeThreshold:
                roots.append(k)

    if not roots:
        # Fallback to the top function by cumtime
        top = max(fnStats.values(), key=lambda s: s.cumtime)
        roots = [top.key]

    def expandNode(
        key: FunctionKey,
        currentCumtime: float,
        ancestors: frozenset[FunctionKey],
        depth: int,
    ) -> CallTreeNode:
        """Recursively expand a function node and its significant callees while guarding against cycles."""
        stat = fnStats[key]
        pct = (currentCumtime / max(totalTime, 0.000001)) * 100.0
        node = CallTreeNode(
            name=stat.name,
            location=stat.location,
            category=stat.category,
            cumtime=currentCumtime,
            tottime=stat.tottime,
            ncalls=stat.ncalls,
            percent=pct,
        )

        if depth > 35:
            return node

        newAncestors = ancestors | {key}
        for callee in stat.callees:
            if callee.cumtime < minTimeThreshold:
                continue
            if callee.key in ancestors:
                # Cycle / recursion detected
                calleeStat = fnStats.get(callee.key)
                if calleeStat:
                    node.children.append(
                        CallTreeNode(
                            name=f"{calleeStat.name} (recursive)",
                            location=calleeStat.location,
                            category=calleeStat.category,
                            cumtime=callee.cumtime,
                            tottime=calleeStat.tottime,
                            ncalls=callee.ncalls,
                            percent=(callee.cumtime / max(totalTime, 0.000001)) * 100.0,
                        ),
                    )
            else:
                childNode = expandNode(callee.key, callee.cumtime, newAncestors, depth + 1)
                node.children.append(childNode)

        return node

    rootChildren: list[CallTreeNode] = []
    for r in roots:
        stat = fnStats[r]
        rootChildren.append(expandNode(r, stat.cumtime, frozenset(), 0))

    # Apply leaf filter if requested
    if leafFilter:

        def pruneLeaves(n: CallTreeNode) -> CallTreeNode | None:
            """Keep only call tree branches leading to nodes matching leafFilter."""
            matches = leafFilter in n.name or leafFilter in n.location
            newChildren = []
            for c in n.children:
                pruned = pruneLeaves(c)
                if pruned:
                    newChildren.append(pruned)
            if matches or newChildren:
                n.children = newChildren
                return n
            return None

        filteredChildren = []
        for rc in rootChildren:
            pruned = pruneLeaves(rc)
            if pruned:
                filteredChildren.append(pruned)
        rootChildren = filteredChildren

    topNode = CallTreeNode(
        name="total",
        location="bikeshed",
        category=FunctionCategory.BIKESHED,
        cumtime=totalTime,
        tottime=0.0,
        ncalls=1,
        percent=100.0,
        children=rootChildren,
    )
    return topNode


def exportJson(analysis: ProfileAnalysis) -> dict[str, t.Any]:
    """Convert a ProfileAnalysis into a JSON-serializable dictionary of phases, bottlenecks, and call tree."""
    totalTime = max(analysis.totalWallTime, 0.000001)

    phasesData = [
        {
            "name": p.name,
            "group": p.group,
            "duration": p.elapsed,
            "percent": round((p.elapsed / totalTime) * 100.0, 2),
        }
        for p in analysis.phases
    ]

    def serializeFn(s: FunctionStat) -> dict[str, t.Any]:
        """Serialize a FunctionStat and its top callers and callees into a dictionary."""
        return {
            "name": s.name,
            "location": s.location,
            "filename": s.filename,
            "line": s.line,
            "category": s.category,
            "calls": s.ncalls,
            "primitive_calls": s.pcalls,
            "tottime": round(s.tottime, 6),
            "cumtime": round(s.cumtime, 6),
            "tottime_percent": round(s.tottimePercent, 2),
            "cumtime_percent": round(s.cumtimePercent, 2),
            "percall_tot": round(s.percallTot, 6),
            "percall_cum": round(s.percallCum, 6),
            "callers": [
                {
                    "name": c.name,
                    "location": c.location,
                    "category": c.category,
                    "calls": c.ncalls,
                    "cumtime": round(c.cumtime, 6),
                    "percent_of_callee": round(c.percentOfCallee, 1),
                }
                for c in s.callers[:10]
            ],
            "callees": [
                {
                    "name": c.name,
                    "location": c.location,
                    "category": c.category,
                    "calls": c.ncalls,
                    "cumtime": round(c.cumtime, 6),
                    "percent_of_caller": round(c.percentOfCaller, 1),
                }
                for c in s.callees[:10]
            ],
        }

    return {
        "target": analysis.targetName,
        "total_wall_time": round(analysis.totalWallTime, 6),
        "total_cpu_time": round(analysis.totalCpuTime, 6),
        "total_calls": analysis.totalCalls,
        "primitive_calls": analysis.primitiveCalls,
        "phases": phasesData,
        "bikeshed_bottlenecks": [serializeFn(s) for s in analysis.bikeshedFunctions[:50]],
        "top_overall": [serializeFn(s) for s in analysis.topOverallFunctions[:50]],
        "call_tree": analysis.callTree.toDict() if analysis.callTree else None,
    }
