# Standalone interactive HTML profiling dashboard rendering.

from __future__ import annotations

import html
import json

from .analysis import ProfileAnalysis, exportJson
from .render_text import formatDuration, generateSvgFlamegraph


def generateHtmlReport(
    analysis: ProfileAnalysis,
) -> str:
    """Generate a standalone interactive HTML dashboard with flamegraph, phases, and function explorer."""
    svgFlamegraph = generateSvgFlamegraph(analysis)
    # Escape `</` so profiled paths/names containing `</script>` cannot break out of `<script>`.
    jsonData = json.dumps(exportJson(analysis), ensure_ascii=False).replace("</", "<\\/")

    targetName = html.escape(analysis.targetName)
    wallTimeStr = formatDuration(analysis.totalWallTime)
    cpuTimeStr = formatDuration(analysis.totalCpuTime)
    callsStr = f"{analysis.totalCalls:,}"

    # Build phase items
    totalTime = max(analysis.totalWallTime, 0.000001)
    phasesHtml = []
    for p in analysis.phases:
        pct = (p.elapsed / totalTime) * 100.0
        durStr = formatDuration(p.elapsed)
        row = (
            f'<tr><td>{html.escape(p.name)}</td><td>{html.escape(p.group or "-")}</td>'
            + f'<td style="text-align:right;">{durStr}</td>'
            + f'<td style="text-align:right;">{pct:.1f}%</td>'
            + f'<td><div class="progress-bar"><div class="progress-fill" style="width:{pct:.1f}%;"></div></div></td></tr>'
        )
        phasesHtml.append(row)
    phasesRows = "\n".join(phasesHtml) if phasesHtml else "<tr><td colspan='5'>No phases recorded</td></tr>"

    htmlContent = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Bikeshed Profile: {targetName}</title>
  <style>
    :root {{
      --bg: #12121e;
      --card-bg: #1a1a2e;
      --card-border: #282846;
      --text: #e0e0ea;
      --text-muted: #8c8ca0;
      --primary: #4e8cff;
      --primary-hover: #6ea1ff;
      --accent-bikeshed: #e67e22;
      --accent-dep: #9b59b6;
      --accent-stdlib: #0097a7;
      --accent-builtin: #78909c;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      padding: 24px;
    }}
    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 24px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--card-border);
    }}
    h1 {{ font-size: 24px; font-weight: 700; color: #fff; }}
    .subtitle {{ color: var(--text-muted); font-size: 14px; margin-top: 4px; }}
    .stat-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }}
    .stat-card {{
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 8px;
      padding: 16px;
    }}
    .stat-title {{ font-size: 12px; color: var(--text-muted); text-transform: uppercase; font-weight: 600; letter-spacing: 0.5px; }}
    .stat-value {{ font-size: 26px; font-weight: 700; color: #fff; margin-top: 6px; }}
    .section {{
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 8px;
      padding: 20px;
      margin-bottom: 24px;
    }}
    .section-title {{
      font-size: 18px;
      font-weight: 600;
      color: #fff;
      margin-bottom: 16px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 10px 12px; text-align: left; border-bottom: 1px solid var(--card-border); }}
    th {{ color: var(--text-muted); font-weight: 600; text-transform: uppercase; font-size: 11px; cursor: pointer; user-select: none; }}
    th:hover {{ color: #fff; }}
    tr:hover td {{ background: rgba(255,255,255,0.02); }}
    .progress-bar {{ background: rgba(255,255,255,0.08); height: 8px; border-radius: 4px; overflow: hidden; width: 120px; }}
    .progress-fill {{ background: var(--primary); height: 100%; border-radius: 4px; }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
    }}
    .badge-bikeshed {{ background: rgba(230, 126, 34, 0.2); color: #f39c12; }}
    .badge-dependency {{ background: rgba(155, 89, 182, 0.2); color: #9b59b6; }}
    .badge-stdlib {{ background: rgba(0, 151, 167, 0.2); color: #00bcd4; }}
    .badge-builtin {{ background: rgba(120, 144, 156, 0.2); color: #90a4ae; }}
    .search-box {{
      padding: 8px 14px;
      border-radius: 6px;
      border: 1px solid var(--card-border);
      background: var(--bg);
      color: var(--text);
      font-size: 13px;
      width: 280px;
    }}
    .search-box:focus {{ outline: none; border-color: var(--primary); }}
    .tab-group {{ display: flex; gap: 8px; margin-bottom: 16px; }}
    .tab-btn {{
      background: var(--bg);
      border: 1px solid var(--card-border);
      color: var(--text-muted);
      padding: 6px 14px;
      border-radius: 6px;
      cursor: pointer;
      font-size: 12px;
      font-weight: 600;
    }}
    .tab-btn.active {{
      background: var(--primary);
      color: #fff;
      border-color: var(--primary);
    }}
    .tab-btn:hover:not(.active) {{ color: #fff; }}
    .flamegraph-container {{
      border: 1px solid var(--card-border);
      border-radius: 6px;
      overflow: hidden;
      margin-top: 12px;
    }}
    .drawer {{
      background: rgba(0,0,0,0.25);
      border-left: 3px solid var(--primary);
      padding: 12px 16px;
      margin: 8px 0;
      border-radius: 4px;
      font-size: 12px;
    }}
    .drawer h4 {{ color: #fff; margin-bottom: 6px; font-size: 13px; }}
    .drawer table {{ font-size: 12px; }}
    .jump-link {{ color: var(--primary); cursor: pointer; text-decoration: underline; }}
    .jump-link:hover {{ color: var(--primary-hover); }}
  </style>
</head>
<body>

  <header>
    <div>
      <h1>Bikeshed Performance Profile</h1>
      <div class="subtitle">Target: <strong>{targetName}</strong></div>
    </div>
    <div>
      <button class="tab-btn" onclick="downloadJSON()">Export JSON</button>
    </div>
  </header>

  <div class="stat-grid">
    <div class="stat-card">
      <div class="stat-title">Total Wall Time</div>
      <div class="stat-value">{wallTimeStr}</div>
    </div>
    <div class="stat-card">
      <div class="stat-title">Total CPU Time</div>
      <div class="stat-value">{cpuTimeStr}</div>
    </div>
    <div class="stat-card">
      <div class="stat-title">Function Calls</div>
      <div class="stat-value">{callsStr}</div>
    </div>
    <div class="stat-card">
      <div class="stat-title">Top Bikeshed Bottleneck</div>
      <div class="stat-value" style="font-size: 18px; color: #f39c12;">
        {html.escape(analysis.bikeshedFunctions[0].name if analysis.bikeshedFunctions else "N/A")}
      </div>
    </div>
  </div>

  <!-- Flamegraph Section -->
  <div class="section">
    <div class="section-title">
      <span>Interactive Flamegraph</span>
      <span style="font-size: 12px; color: var(--text-muted); font-weight: normal;">Click any rectangle to zoom into that call stack; click Reset in the SVG to zoom out.</span>
    </div>
    <div class="flamegraph-container">
      {svgFlamegraph}
    </div>
  </div>

  <!-- Pipeline Phases Section -->
  <div class="section">
    <div class="section-title">Pipeline Phases Breakdown</div>
    <table>
      <thead>
        <tr>
          <th>Phase</th>
          <th>Group</th>
          <th style="text-align:right;">Duration</th>
          <th style="text-align:right;">% Total</th>
          <th>Proportion</th>
        </tr>
      </thead>
      <tbody>
        {phasesRows}
      </tbody>
    </table>
  </div>

  <!-- Function Bottlenecks Explorer Section -->
  <div class="section">
    <div class="section-title">
      <span>Function Hotspots & Call Explorer</span>
      <input type="text" id="fn-search" class="search-box" placeholder="Filter functions or files..." oninput="filterTable()">
    </div>

    <div class="tab-group">
      <button class="tab-btn active" id="tab-bs" onclick="setCategory('bikeshed')">Bikeshed Code</button>
      <button class="tab-btn" id="tab-all" onclick="setCategory('all')">All Functions</button>
      <button class="tab-btn" id="tab-dep" onclick="setCategory('dependency')">Dependencies</button>
      <button class="tab-btn" id="tab-std" onclick="setCategory('stdlib')">Standard Library</button>
    </div>

    <table id="fn-table">
      <thead>
        <tr>
          <th onclick="sortTable('name')">Function</th>
          <th onclick="sortTable('category')">Category</th>
          <th onclick="sortTable('location')">Location</th>
          <th onclick="sortTable('calls')" style="text-align:right;">Calls</th>
          <th onclick="sortTable('tottime')" style="text-align:right;">Self Time</th>
          <th onclick="sortTable('tottime_percent')" style="text-align:right;">% Self</th>
          <th onclick="sortTable('cumtime')" style="text-align:right;">Cumul Time</th>
          <th onclick="sortTable('cumtime_percent')" style="text-align:right;">% Cumul</th>
          <th onclick="sortTable('percall_cum')" style="text-align:right;">Per Call</th>
        </tr>
      </thead>
      <tbody id="fn-tbody">
      </tbody>
    </table>
  </div>

  <script>
    const profileData = {jsonData};
    let currentCategory = 'bikeshed';
    let sortColumn = 'cumtime';
    let sortAsc = false;
    let selectedRowIndex = null;

    function escHtml(s) {{
      return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }}

    function formatDur(sec) {{
      if (sec >= 1.0) return sec.toFixed(2) + 's';
      if (sec >= 0.001) return (sec * 1000).toFixed(1) + 'ms';
      return (sec * 1000000).toFixed(0) + 'µs';
    }}

    function setCategory(cat) {{
      currentCategory = cat;
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      const activeBtn = document.getElementById('tab-' + (cat === 'bikeshed' ? 'bs' : cat === 'dependency' ? 'dep' : cat === 'stdlib' ? 'std' : 'all'));
      if (activeBtn) activeBtn.classList.add('active');
      renderTable();
    }}

    function sortTable(col) {{
      if (sortColumn === col) {{
        sortAsc = !sortAsc;
      }} else {{
        sortColumn = col;
        sortAsc = (col === 'name' || col === 'location' || col === 'category');
      }}
      renderTable();
    }}

    function filterTable() {{
      renderTable();
    }}

    function renderTable() {{
      const query = document.getElementById('fn-search').value.toLowerCase();
      let list = profileData.top_overall;
      if (currentCategory === 'bikeshed') {{
        list = profileData.bikeshed_bottlenecks;
      }} else if (currentCategory !== 'all') {{
        list = list.filter(fn => fn.category === currentCategory);
      }}

      if (query) {{
        list = list.filter(fn => fn.name.toLowerCase().includes(query) || fn.location.toLowerCase().includes(query));
      }}

      list.sort((a, b) => {{
        let v1 = a[sortColumn];
        let v2 = b[sortColumn];
        if (typeof v1 === 'string') return sortAsc ? v1.localeCompare(v2) : v2.localeCompare(v1);
        return sortAsc ? (v1 - v2) : (v2 - v1);
      }});

      const tbody = document.getElementById('fn-tbody');
      tbody.innerHTML = '';

      list.slice(0, 100).forEach((fn, idx) => {{
        const tr = document.createElement('tr');
        tr.style.cursor = 'pointer';
        tr.onclick = () => toggleDetails(idx, fn, tr);

        const badgeClass = 'badge-' + escHtml(fn.category || 'stdlib');
        tr.innerHTML = `
          <td><strong>${{escHtml(fn.name)}}</strong></td>
          <td><span class="badge ${{badgeClass}}">${{escHtml(fn.category)}}</span></td>
          <td style="color:var(--text-muted); font-family:monospace;">${{escHtml(fn.location)}}</td>
          <td style="text-align:right;">${{fn.calls.toLocaleString()}}</td>
          <td style="text-align:right;">${{formatDur(fn.tottime)}}</td>
          <td style="text-align:right;">${{fn.tottime_percent.toFixed(1)}}%</td>
          <td style="text-align:right; font-weight:600;">${{formatDur(fn.cumtime)}}</td>
          <td style="text-align:right; font-weight:600;">${{fn.cumtime_percent.toFixed(1)}}%</td>
          <td style="text-align:right; color:var(--text-muted);">${{formatDur(fn.percall_cum)}}</td>
        `;
        tbody.appendChild(tr);
      }});
    }}

    function toggleDetails(idx, fn, tr) {{
      const next = tr.nextElementSibling;
      if (next && next.classList.contains('details-row')) {{
        next.remove();
        return;
      }}
      document.querySelectorAll('.details-row').forEach(r => r.remove());

      const detailsTr = document.createElement('tr');
      detailsTr.className = 'details-row';
      const td = document.createElement('td');
      td.colSpan = 9;

      let callersHtml = '<em>No callers recorded</em>';
      if (fn.callers && fn.callers.length > 0) {{
        callersHtml = '<table><thead><tr><th>Caller</th><th>Calls</th><th>Cumul Time</th><th>% of Callee</th></tr></thead><tbody>';
        fn.callers.forEach(c => {{
          callersHtml += `<tr>
            <td><span class="jump-link" data-search="${{escHtml(c.name)}}" onclick="searchFor(this.dataset.search)">${{escHtml(c.name)}}</span> <span style="color:var(--text-muted); font-size:11px;">(${{escHtml(c.location)}})</span></td>
            <td>${{c.calls.toLocaleString()}}</td>
            <td>${{formatDur(c.cumtime)}}</td>
            <td>${{c.percent_of_callee.toFixed(1)}}%</td>
          </tr>`;
        }});
        callersHtml += '</tbody></table>';
      }}

      let calleesHtml = '<em>No callees recorded</em>';
      if (fn.callees && fn.callees.length > 0) {{
        calleesHtml = '<table><thead><tr><th>Callee</th><th>Calls</th><th>Cumul Time</th><th>% of Caller</th></tr></thead><tbody>';
        fn.callees.forEach(c => {{
          calleesHtml += `<tr>
            <td><span class="jump-link" data-search="${{escHtml(c.name)}}" onclick="searchFor(this.dataset.search)">${{escHtml(c.name)}}</span> <span style="color:var(--text-muted); font-size:11px;">(${{escHtml(c.location)}})</span></td>
            <td>${{c.calls.toLocaleString()}}</td>
            <td>${{formatDur(c.cumtime)}}</td>
            <td>${{c.percent_of_caller.toFixed(1)}}%</td>
          </tr>`;
        }});
        calleesHtml += '</tbody></table>';
      }}

      td.innerHTML = `
        <div class="drawer">
          <div style="display:grid; grid-template-columns: 1fr 1fr; gap: 20px;">
            <div>
              <h4>Called by (Callers):</h4>
              ${{callersHtml}}
            </div>
            <div>
              <h4>Calls (Callees):</h4>
              ${{calleesHtml}}
            </div>
          </div>
        </div>
      `;
      detailsTr.appendChild(td);
      tr.parentNode.insertBefore(detailsTr, tr.nextSibling);
    }}

    function searchFor(name) {{
      document.getElementById('fn-search').value = name;
      setCategory('all');
    }}

    function downloadJSON() {{
      const blob = new Blob([JSON.stringify(profileData, null, 2)], {{ type: 'application/json' }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'profile_' + (profileData.target.replace(/[^a-zA-Z0-9]/g, '_')) + '.json';
      a.click();
      URL.revokeObjectURL(url);
    }}

    // Initial render
    renderTable();
  </script>
</body>
</html>"""
    return htmlContent
