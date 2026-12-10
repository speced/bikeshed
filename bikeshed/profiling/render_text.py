# Terminal summary report and interactive SVG flamegraph rendering.

from __future__ import annotations

import dataclasses
import html

from .. import messages as m
from .analysis import CallTreeNode, FunctionCategory, FunctionStat, ProfileAnalysis


@dataclasses.dataclass(slots=True)
class FlamegraphFrame:
    """Flattened SVG flamegraph frame with normalized horizontal bounds and stack depth."""

    node: CallTreeNode
    depth: int
    xFrac: float
    wFrac: float


_BIKESHED_COLORS = ("#e67e22", "#d35400", "#e74c3c", "#f39c12", "#c0392b")
_DEPENDENCY_COLORS = ("#8e44ad", "#9b59b6", "#5c6bc0", "#3f51b5", "#673ab7")
_STDLIB_COLORS = ("#0097a7", "#00838f", "#0288d1", "#0277bd", "#00695c")
_BUILTIN_COLORS = ("#78909c", "#607d8b", "#90a4ae", "#546e7a", "#b0bec5")


def _pickFlamegraphColor(category: FunctionCategory, name: str) -> str:
    """Pick a deterministic fill color for a flamegraph frame by category and name."""
    hVal = abs(hash(name)) % 5
    match category:
        case FunctionCategory.BIKESHED:
            return _BIKESHED_COLORS[hVal]
        case FunctionCategory.DEPENDENCY:
            return _DEPENDENCY_COLORS[hVal]
        case FunctionCategory.STDLIB:
            return _STDLIB_COLORS[hVal]
        case FunctionCategory.BUILTIN:
            return _BUILTIN_COLORS[hVal]


def formatDuration(seconds: float) -> str:
    """Format a duration in seconds as a fixed-width string in s, ms, or µs."""
    if seconds >= 1.0:
        return f"{seconds:6.2f}s"
    if seconds >= 0.001:
        return f"{seconds * 1000:6.1f}ms"
    return f"{seconds * 1000000:6.0f}µs"


def formatBar(fraction: float, width: int = 12, asciiOnly: bool = False) -> str:
    """Render a proportional horizontal progress bar using Unicode blocks or ASCII."""
    clamped = max(0.0, min(1.0, fraction))
    if asciiOnly:
        barLen = round(clamped * width)
        return "[" + "=" * barLen + " " * (width - barLen) + "]"
    blocks = [" ", "▏", "▎", "▍", "▌", "▋", "▊", "▉", "█"]
    totalEighths = round(clamped * width * 8)
    fullBlocks = totalEighths // 8
    remainder = totalEighths % 8
    res = "█" * fullBlocks
    if fullBlocks < width and remainder > 0:
        res += blocks[remainder]
        fullBlocks += 1
    res += " " * (width - fullBlocks)
    return res


def printTerminalReport(
    analysis: ProfileAnalysis,
    *,
    sortBy: str = "cumtime",
    limit: int = 20,
    showAll: bool = False,
    callersFunc: str | None = None,
    calleesFunc: str | None = None,
) -> None:
    """Print a formatted terminal summary of pipeline phases, bottleneck functions, and caller/callee details."""
    asciiOnly = m.getState().asciiOnly
    dividerChar = "=" if asciiOnly else "━"
    subDivider = "-" if asciiOnly else "─"

    m.say(dividerChar * 80)
    m.say(f"  BIKESHED PERFORMANCE PROFILE: {analysis.targetName}")
    durInfo = (
        f"  Total Wall Time: {formatDuration(analysis.totalWallTime)}  |  "
        + f"CPU Time: {formatDuration(analysis.totalCpuTime)}  |  "
        + f"Total Calls: {analysis.totalCalls:,}"
    )
    m.say(durInfo)
    m.say(dividerChar * 80)

    # 1. Pipeline Phases
    if analysis.phases:
        m.say("")
        m.say(
            f"── Pipeline Phases ({len(analysis.phases)} recorded) "
            + (subDivider * (54 - len(str(len(analysis.phases))))),
        )
        header = f"  {'Phase':<42} {'Duration':>10} {'% Total':>9}  {'Proportion':<12}"
        m.say(header)
        m.say("  " + (subDivider * 76))

        totalTime = max(analysis.totalWallTime, sum(p.elapsed for p in analysis.phases), 0.000001)
        # Filter phases that took at least 0.5ms or 0.2%
        visiblePhases = [p for p in analysis.phases if p.elapsed >= 0.0005 or (p.elapsed / totalTime) >= 0.002]
        # Sort by duration descending
        visiblePhases.sort(key=lambda p: p.elapsed, reverse=True)

        for p in visiblePhases:
            pct = (p.elapsed / totalTime) * 100.0
            pBar = formatBar(p.elapsed / totalTime, width=12, asciiOnly=asciiOnly)
            durStr = formatDuration(p.elapsed)
            nameStr = p.name if len(p.name) <= 42 else (p.name[:39] + "...")
            m.say(f"  {nameStr:<42} {durStr:>10} {pct:>8.1f}%  {pBar}")

    # 2. Top Functions
    fnList = analysis.topOverallFunctions if showAll else analysis.bikeshedFunctions
    titleKind = "All Functions" if showAll else "Bikeshed Code"

    if sortBy == "tottime":
        sortedFns = sorted(fnList, key=lambda s: s.tottime, reverse=True)
    elif sortBy == "calls":
        sortedFns = sorted(fnList, key=lambda s: s.ncalls, reverse=True)
    elif sortBy == "name":
        sortedFns = sorted(fnList, key=lambda s: s.name.lower())
    else:  # cumtime
        sortedFns = sorted(fnList, key=lambda s: s.cumtime, reverse=True)

    m.say("")
    m.say(
        f"── Top {titleKind} Bottlenecks (Sorted by {sortBy}) " + (subDivider * (45 - len(titleKind) - len(sortBy))),
    )
    header = f"  {'Function':<28} {'Location':<24} {'Calls':>7} {'Self':>9} {'%Tot':>6} {'Cumul':>9} {'%Cum':>6} {'PerCall':>8}"
    m.say(header)
    m.say("  " + (subDivider * 98))

    for s in sortedFns[:limit]:
        fname = s.name if len(s.name) <= 28 else (s.name[:25] + "...")
        floc = s.location if len(s.location) <= 24 else ("..." + s.location[-21:])
        callsStr = f"{s.ncalls:,}" if s.ncalls < 1000000 else f"{s.ncalls/1000000:.1f}M"
        totStr = formatDuration(s.tottime)
        cumStr = formatDuration(s.cumtime)
        perCallStr = formatDuration(s.percallCum)
        row = (
            f"  {fname:<28} {floc:<24} {callsStr:>7} {totStr:>9} {s.tottimePercent:>5.1f}% "
            + f"{cumStr:>9} {s.cumtimePercent:>5.1f}% {perCallStr:>8}"
        )
        m.say(row)

    # 3. If Bikeshed functions were shown, also show top overall non-bikeshed bottlenecks if any
    if not showAll:
        nonBikeshed = [
            s for s in analysis.topOverallFunctions if s.category != FunctionCategory.BIKESHED and s.cumtime >= 0.005
        ]
        if nonBikeshed:
            m.say("")
            m.say("── Top External & Runtime Bottlenecks " + (subDivider * 42))
            m.say(f"  {'Function':<28} {'Category':<12} {'Location':<20} {'Calls':>7} {'Cumul':>9} {'%Cum':>6}")
            m.say("  " + (subDivider * 86))
            for s in nonBikeshed[:8]:
                fname = s.name if len(s.name) <= 28 else (s.name[:25] + "...")
                floc = s.location if len(s.location) <= 20 else ("..." + s.location[-17:])
                callsStr = f"{s.ncalls:,}" if s.ncalls < 1000000 else f"{s.ncalls/1000000:.1f}M"
                cumStr = formatDuration(s.cumtime)
                m.say(
                    f"  {fname:<28} {s.category:<12} {floc:<20} {callsStr:>7} {cumStr:>9} {s.cumtimePercent:>5.1f}%",
                )

    # 4. Caller details for top bottlenecks or requested function
    targetsForCallers: list[FunctionStat] = []
    if callersFunc is not None:
        if callersFunc == "":
            targetsForCallers = sortedFns[:5]
        else:
            targetsForCallers = [
                s
                for s in analysis.functions.values()
                if callersFunc.lower() in s.name.lower() or callersFunc in s.location
            ][:5]
    else:
        # Default: show callers for the top 3 slowest functions with callers
        targetsForCallers = [s for s in sortedFns if s.callers][:3]

    if targetsForCallers:
        m.say("")
        m.say("── Callers of Key Bottlenecks " + (subDivider * 50))
        for stat in targetsForCallers:
            cumStr = formatDuration(stat.cumtime)
            m.say(f"  • {stat.location} ({stat.name}) [cumtime: {cumStr}, calls: {stat.ncalls:,}]")
            for caller in stat.callers[:4]:
                callerCum = formatDuration(caller.cumtime)
                pct = caller.percentOfCallee
                m.say(
                    f"      ↳ {caller.ncalls:,} calls ({callerCum}, {pct:4.1f}%) from {caller.location} ({caller.name})",
                )

    # 5. Callees details if requested
    if calleesFunc is not None:
        targetsForCallees = (
            sortedFns[:3]
            if calleesFunc == ""
            else [
                s
                for s in analysis.functions.values()
                if calleesFunc.lower() in s.name.lower() or calleesFunc in s.location
            ][:5]
        )
        if targetsForCallees:
            m.say("")
            m.say("── Callees of Functions " + (subDivider * 55))
            for stat in targetsForCallees:
                cumStr = formatDuration(stat.cumtime)
                m.say(f"  • {stat.location} ({stat.name}) [cumtime: {cumStr}] calls:")
                for callee in stat.callees[:6]:
                    calleeCum = formatDuration(callee.cumtime)
                    pct = callee.percentOfCaller
                    m.say(
                        f"      ⮡ {callee.ncalls:,} calls ({calleeCum}, {pct:4.1f}%) to {callee.location} ({callee.name})",
                    )

    # Footer tips
    m.say("")
    m.say("Profile hints:")
    m.say("  • Generate interactive HTML dashboard: bikeshed profile <spec> --html report.html")
    m.say("  • Generate interactive SVG flamegraph: bikeshed profile <spec> --svg flame.svg")
    m.say("  • Export machine-readable JSON:        bikeshed profile <spec> --json [report.json]")
    m.say("  • Inspect function callers/callees:   bikeshed profile <spec> --callers [func] / --callees [func]")
    m.say("  • Profile a synthetic benchmark spec:  bikeshed profile --synthetic [size] [--save-synthetic [out.bs]]")


def generateSvgFlamegraph(
    analysis: ProfileAnalysis,
    width: int = 1200,
    rowHeight: int = 20,
) -> str:
    """Generate a self-contained, interactive SVG flamegraph from the analysis call tree."""
    tree = analysis.callTree
    if not tree or not tree.children:
        # Generate minimal SVG indicating no data
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="100"><text x="20" y="50" font-family="sans-serif">No profiling frames recorded.</text></svg>'

    # Layout flamegraph frames
    # Frames grow upwards from bottom
    # Colors:
    #   bikeshed: warm sunset hues (#e67e22, #d35400, #e74c3c, #f39c12)
    #   dependency: purple / blue (#8e44ad, #2980b9, #5c6bc0)
    #   stdlib: slate / cyan (#0097a7, #0288d1, #455a64)
    #   built-in: neutral gray (#78909c)

    # Flatten nodes with coordinates (depth, xFrac, wFrac)
    frames: list[FlamegraphFrame] = []
    maxDepth = 0

    def layoutNode(node: CallTreeNode, depth: int, xFrac: float, wFrac: float) -> None:
        """Compute normalized layout coordinates for a call tree node and its descendants."""
        nonlocal maxDepth
        maxDepth = max(maxDepth, depth)

        frames.append(FlamegraphFrame(node=node, depth=depth, xFrac=xFrac, wFrac=wFrac))

        currX = xFrac
        sumChildTime = sum(c.cumtime for c in node.children)
        for child in node.children:
            # allocate child width proportionally
            childW = (child.cumtime / max(node.cumtime, sumChildTime, 0.000001)) * wFrac
            if childW < 0.0005:  # skip subpixel frames
                continue
            layoutNode(child, depth + 1, currX, childW)
            currX += childW

    layoutNode(tree, 0, 0.0, 1.0)

    headerHeight = 60
    chartHeight = (maxDepth + 2) * rowHeight
    totalHeight = headerHeight + chartHeight

    elements: list[str] = []
    # Build frames
    for frame in frames:
        node = frame.node
        depth = frame.depth
        xFrac = frame.xFrac
        wFrac = frame.wFrac

        y = totalHeight - ((depth + 1) * rowHeight) - 10
        fill = _pickFlamegraphColor(node.category, node.name)
        durStr = formatDuration(node.cumtime)
        tip = f"{node.name} | {node.location} | {durStr} ({node.percent:.1f}%) | {node.ncalls:,} calls"
        safeName = html.escape(node.name)
        safeTip = html.escape(tip)

        txt = safeName if (wFrac * width) >= 40 else ""
        elem = (
            f'<g class="frame" data-name="{safeName}" data-tip="{safeTip}" '
            + f'data-xf="{xFrac:.6f}" data-wf="{wFrac:.6f}" data-depth="{depth}">'
            + f'<rect x="{xFrac * width:.2f}" y="{y}" width="{max(0.5, wFrac * width):.2f}" '
            + f'height="{rowHeight - 1}" fill="{fill}" rx="2" ry="2"/>'
            + f'<text x="{xFrac * width + 4:.2f}" y="{y + rowHeight - 6}" font-size="11" '
            + 'font-family="monospace" fill="#ffffff" clip-path="url(#cp)">'
            + f"{txt}</text></g>"
        )
        elements.append(elem)

    framesXml = "\n".join(elements)

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {totalHeight}" width="100%" height="100%" style="background:#1e1e1e; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
  <style>
    .frame {{ cursor: pointer; transition: opacity 0.15s ease; }}
    .frame:hover rect {{ filter: brightness(1.25); stroke: #ffffff; stroke-width: 1; }}
    .frame.highlight rect {{ fill: #ffeb3b !important; stroke: #ff9800; stroke-width: 2; }}
    text {{ pointer-events: none; text-shadow: 0 1px 2px rgba(0,0,0,0.8); user-select: none; }}
    #tooltip {{ position: absolute; pointer-events: none; background: rgba(15,15,15,0.92); color: #fff; padding: 6px 12px; border-radius: 4px; font-size: 12px; font-family: monospace; border: 1px solid #444; z-index: 1000; display: none; }}
    .btn {{ cursor: pointer; fill: #333; rx: 4; ry: 4; }}
    .btn:hover {{ fill: #444; }}
    .btn-text {{ fill: #eee; font-size: 12px; user-select: none; }}
  </style>

  <rect width="{width}" height="{totalHeight}" fill="#181824"/>

  <!-- Header -->
  <text x="20" y="30" font-size="16" font-weight="bold" fill="#ffffff">Bikeshed Flamegraph: {html.escape(analysis.targetName)}</text>
  <text x="20" y="48" font-size="12" fill="#aaaaaa">Total: {formatDuration(analysis.totalWallTime)} | CPU: {formatDuration(analysis.totalCpuTime)} | Calls: {analysis.totalCalls:,} (Click frame to zoom, click top to reset)</text>

  <!-- Legend -->
  <g transform="translate({width - 420}, 20)">
    <rect x="0" y="0" width="12" height="12" fill="#e67e22" rx="2"/>
    <text x="18" y="10" font-size="11" fill="#ddd">Bikeshed</text>
    <rect x="90" y="0" width="12" height="12" fill="#8e44ad" rx="2"/>
    <text x="108" y="10" font-size="11" fill="#ddd">Dependency</text>
    <rect x="200" y="0" width="12" height="12" fill="#0097a7" rx="2"/>
    <text x="218" y="10" font-size="11" fill="#ddd">Stdlib</text>
    <rect x="270" y="0" width="12" height="12" fill="#78909c" rx="2"/>
    <text x="288" y="10" font-size="11" fill="#ddd">Built-in</text>
  </g>

  <!-- Reset Button -->
  <g id="reset-btn" transform="translate({width - 80}, 20)">
    <rect width="60" height="22" class="btn"/>
    <text x="12" y="15" class="btn-text">Reset</text>
  </g>

  <!-- Frames -->
  <g id="frames-group">
    {framesXml}
  </g>

  <!-- Status / Info text bar -->
  <text id="status-bar" x="20" y="{totalHeight - 4}" font-size="11" fill="#888888">Hover over a box for details; click to zoom in; click Reset to zoom out.</text>

  <script><![CDATA[
    (function() {{
      const svg = document.querySelector('svg');
      const width = {width};
      const totalHeight = {totalHeight};
      const rowHeight = {rowHeight};
      const frames = Array.from(document.querySelectorAll('.frame'));
      const statusBar = document.getElementById('status-bar');
      const resetBtn = document.getElementById('reset-btn');

      let zoomX = 0.0;
      let zoomW = 1.0;

      function updateZoom(newX, newW) {{
        zoomX = newX;
        zoomW = newW;
        frames.forEach(g => {{
          const xf = parseFloat(g.getAttribute('data-xf'));
          const wf = parseFloat(g.getAttribute('data-wf'));
          const depth = parseInt(g.getAttribute('data-depth'));
          const name = g.getAttribute('data-name');
          const rect = g.querySelector('rect');
          const text = g.querySelector('text');

          const newXf = (xf - zoomX) / zoomW;
          const newWf = wf / zoomW;

          if (newXf + newWf < -0.001 || newXf > 1.001) {{
            g.style.display = 'none';
          }} else {{
            g.style.display = '';
            const px = Math.max(0, newXf * width);
            const pw = Math.max(0.5, newWf * width);
            rect.setAttribute('x', px.toFixed(2));
            rect.setAttribute('width', pw.toFixed(2));
            text.setAttribute('x', (px + 4).toFixed(2));
            text.textContent = pw >= 40 ? name : '';
          }}
        }});
      }}

      frames.forEach(g => {{
        g.addEventListener('click', e => {{
          e.stopPropagation();
          const xf = parseFloat(g.getAttribute('data-xf'));
          const wf = parseFloat(g.getAttribute('data-wf'));
          updateZoom(xf, wf);
          statusBar.textContent = 'Zoomed into: ' + g.getAttribute('data-tip');
        }});
        g.addEventListener('mouseenter', () => {{
          statusBar.textContent = g.getAttribute('data-tip');
        }});
        g.addEventListener('mouseleave', () => {{
          statusBar.textContent = 'Hover over a box for details; click to zoom in; click Reset to zoom out.';
        }});
      }});

      if (resetBtn) {{
        resetBtn.addEventListener('click', () => {{
          updateZoom(0.0, 1.0);
          statusBar.textContent = 'Zoom reset to full view.';
        }});
      }}
    }})();
  ]]></script>
</svg>"""
    return svg
