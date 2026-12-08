# Performance profiling and reporting for Bikeshed (`bikeshed profile`).
# Runs spec builds, synthetic benchmark specs, test runs, or arbitrary CLI
# commands under cProfile and PhaseTimer, then analyzes call stacks and
# caller/callee relationships to produce terminal bottleneck reports, JSON
# exports, interactive SVG flamegraphs, standalone HTML dashboards, and raw
# pstats files.

from __future__ import annotations

from .analysis import (
    CalleeInfo,
    CallerInfo,
    CallTreeNode,
    FunctionCategory,
    FunctionKey,
    FunctionStat,
    ProfileAnalysis,
    analyzeProfile,
    buildCallTree,
    categorizeFunction,
    exportJson,
    getBikeshedRoot,
)
from .collector import (
    handleProfileCli,
    profileCommand,
    profileSpec,
    profileSynthetic,
    profileTest,
)
from .render_html import generateHtmlReport
from .render_text import FlamegraphFrame, formatBar, formatDuration, generateSvgFlamegraph, printTerminalReport

__all__ = [
    "CallTreeNode",
    "CalleeInfo",
    "CallerInfo",
    "FlamegraphFrame",
    "FunctionCategory",
    "FunctionKey",
    "FunctionStat",
    "ProfileAnalysis",
    "analyzeProfile",
    "buildCallTree",
    "categorizeFunction",
    "exportJson",
    "formatBar",
    "formatDuration",
    "generateHtmlReport",
    "generateSvgFlamegraph",
    "getBikeshedRoot",
    "handleProfileCli",
    "printTerminalReport",
    "profileCommand",
    "profileSpec",
    "profileSynthetic",
    "profileTest",
]
