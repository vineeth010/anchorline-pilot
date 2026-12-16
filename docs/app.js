/* Anchorline Capital Pilot — Three-View Static Dashboard (PRD §15) */
(function () {
  "use strict";

  const RAW_BASE = "https://raw.githubusercontent.com/vineeth010/anchorline-pilot/main";
  const TOTAL_UNITS = 10000;

  const state = {
    meta: {},
    pilot: {},
    rules: { versions: [] },
    nav: [],
    trades: [],
    newsSeen: [],
    sources: {},
    costs: [],
    emails: [],
    families: [],
    runs: [],
    showTestTrades: false,
    selectedFamily: "F01",
  };

  function esc(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtUsd(num, decimals = 2) {
    const n = Number(num || 0);
    const abs = Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    return (n < 0 ? "-$" : "$") + abs;
  }

  function fmtSignedUsd(num, decimals = 2) {
    const n = Number(num || 0);
    const abs = Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    return (n >= 0 ? "+$" : "-$") + abs;
  }

  function fmtSignedPct(num, decimals = 2) {
    const n = Number(num || 0);
    return (n >= 0 ? "+" : "") + n.toFixed(decimals) + "%";
  }

  function clsSign(num) {
    const n = Number(num || 0);
    if (n > 0.0001) return "pos";
    if (n < -0.0001) return "neg";
    return "";
  }

  function fmtIst(isoStr) {
    if (!isoStr) return "—";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return esc(isoStr);
    return (
      d.toLocaleString("en-IN", {
        timeZone: "Asia/Kolkata",
        day: "2-digit",
        month: "short",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: true,
      }) + " IST"
    );
  }

  async function fetchJsonWithFallback(dataName, isConfig = false) {
    const bust = Date.now();
    const localUrl = `./data/${dataName}?t=${bust}`;
    const rawFolder = isConfig ? "config" : "data";
    const remoteUrl = `${RAW_BASE}/${rawFolder}/${dataName}?t=${bust}`;

    // When hosted on github.io or vercel.app, try raw.githubusercontent first for freshest state, then local ./data/
    const onLiveHost =
      window.location.hostname.endsWith("github.io") ||
      window.location.hostname.endsWith("vercel.app");
    const order = onLiveHost ? [remoteUrl, localUrl] : [localUrl, remoteUrl];

    for (const u of order) {
      try {
        const res = await fetch(u, { cache: "no-store" });
        if (res.ok) {
          return await res.json();
        }
      } catch (_err) {
        // continue to fallback
      }
    }
    return null;
  }

  async function loadAllData() {
    const [
      meta,
      pilot,
      rules,
      nav,
      trades,
      newsSeen,
      sources,
      costs,
      emails,
      families,
      runs,
    ] = await Promise.all([
      fetchJsonWithFallback("meta.json"),
      fetchJsonWithFallback("pilot.json", true),
      fetchJsonWithFallback("rules.json", true),
      fetchJsonWithFallback("nav.json"),
      fetchJsonWithFallback("trades.json"),
      fetchJsonWithFallback("news_seen.json"),
      fetchJsonWithFallback("sources.json"),
      fetchJsonWithFallback("costs.json"),
      fetchJsonWithFallback("emails.json"),
      fetchJsonWithFallback("families.json"),
      fetchJsonWithFallback("runs.json"),
    ]);

    state.meta = meta || { starting_equity: 100000 };
    state.pilot = pilot || { start: "2026-12-17", end: "2026-12-23" };
    state.rules = rules || { versions: [] };
    state.nav = Array.isArray(nav) ? nav : [];
    state.trades = Array.isArray(trades) ? trades : [];
    state.newsSeen = Array.isArray(newsSeen) ? newsSeen : [];
    state.sources = sources && typeof sources === "object" ? sources : {};
    state.costs = Array.isArray(costs) ? costs : [];
    state.emails = Array.isArray(emails) ? emails : [];
    state.families = Array.isArray(families) ? families : [];
    state.runs = Array.isArray(runs) ? runs : [];
  }

  function getActiveRuleEntry() {
    const versions = state.rules.versions || [];
    if (!versions.length) return { version: 1, settings: {} };
    return versions.slice().sort((a, b) => Number(a.version) - Number(b.version))[versions.length - 1];
  }

  function getPilotTrades() {
    return state.trades.filter((t) => {
      if (t.dry_run) return false;
      if (!state.showTestTrades && t.test) return false;
      return true;
    });
  }

  function getStrictPilotTrades() {
    return state.trades.filter((t) => !t.test && !t.dry_run);
  }

  function renderHeader() {
    const p = state.pilot;
    document.getElementById("pilot-window-badge").textContent = `Pilot: ${p.start || "—"} → ${p.end || "—"}`;
    const activeRule = getActiveRuleEntry();
    document.getElementById("rule-version-badge").textContent = `Rules v${activeRule.version || 1}`;

    const lastRun = state.runs.length ? state.runs[state.runs.length - 1] : null;
    const lastNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const ts = (lastRun && lastRun.end_utc) || (lastNav && lastNav.timestamp_utc) || state.meta.last_setup_utc;
    document.getElementById("last-updated-ist").textContent = fmtIst(ts);
    document.getElementById("last-run-status").textContent = lastRun
      ? `Last job: ${lastRun.job} (${lastRun.status})`
      : "Account initialized ($100k paper)";
  }

  function renderEquityChart() {
    const wrap = document.getElementById("equity-chart-wrap");
    const points = state.nav.length
      ? state.nav
      : [
          {
            timestamp_utc: state.meta.created_utc || new Date().toISOString(),
            portfolio_index_100: 100,
            spy_index_100: 100,
          },
        ];

    const w = 880;
    const h = 210;
    const padL = 48;
    const padR = 20;
    const padT = 18;
    const padB = 30;

    const vals = [];
    points.forEach((p) => {
      vals.push(Number(p.portfolio_index_100 || 100));
      vals.push(Number(p.spy_index_100 || 100));
    });
    let minV = Math.min(...vals, 98.5);
    let maxV = Math.max(...vals, 101.5);
    if (maxV - minV < 1) {
      minV -= 1;
      maxV += 1;
    }

    const xAt = (i) =>
      points.length === 1
        ? padL + (w - padL - padR) / 2
        : padL + (i / (points.length - 1)) * (w - padL - padR);
    const yAt = (v) => padT + ((maxV - v) / (maxV - minV)) * (h - padT - padB);

    const portPath = points
      .map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(Number(p.portfolio_index_100 || 100)).toFixed(1)}`)
      .join(" ");
    const spyPath = points
      .map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(Number(p.spy_index_100 || 100)).toFixed(1)}`)
      .join(" ");

    const y100 = yAt(100).toFixed(1);
    const firstLbl = esc((points[0].timestamp_utc || "").slice(5, 16).replace("T", " "));
    const lastLbl = esc((points[points.length - 1].timestamp_utc || "").slice(5, 16).replace("T", " "));

    wrap.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" width="100%" height="210" role="img" aria-label="Equity curve versus SPY baseline">
        <line x1="${padL}" y1="${y100}" x2="${w - padR}" y2="${y100}" stroke="#cfd8e3" stroke-dasharray="4,4" />
        <text x="6" y="${Number(y100) + 4}" font-size="11" fill="#5b6b7c">100.0</text>
        <text x="6" y="${padT + 8}" font-size="11" fill="#5b6b7c">${maxV.toFixed(1)}</text>
        <text x="6" y="${h - padB}" font-size="11" fill="#5b6b7c">${minV.toFixed(1)}</text>
        <path d="${spyPath}" fill="none" stroke="#868e96" stroke-width="2" />
        <path d="${portPath}" fill="none" stroke="#1864ab" stroke-width="2.6" />
        ${
          points.length === 1
            ? `<circle cx="${xAt(0)}" cy="${yAt(Number(points[0].portfolio_index_100 || 100))}" r="4.5" fill="#1864ab" />`
            : ""
        }
        <text x="${padL}" y="${h - 8}" font-size="11" fill="#5b6b7c">${firstLbl} UTC</text>
        <text x="${w - padR}" y="${h - 8}" text-anchor="end" font-size="11" fill="#5b6b7c">${lastLbl} UTC</text>
      </svg>
    `;
  }

  function renderKarthikTab() {
    const startEq = Number(state.meta.starting_equity || 100000);
    const latestNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const equity = latestNav ? Number(latestNav.equity) : startEq;
    const cash = latestNav ? Number(latestNav.cash) : startEq;
    const cashPct = equity > 0 ? (cash / equity) * 100 : 100;
    const portRet = startEq > 0 ? ((equity - startEq) / startEq) * 100 : 0;
    const spyRet = latestNav ? Number(latestNav.spy_return_pct || 0) : 0;

    const activeRule = getActiveRuleEntry();
    const rs = activeRule.settings || {};
    const targetTrades = Number(rs.trade_target || 20);

    const strictTrades = getStrictPilotTrades();
    const openTrades = strictTrades.filter((t) => t.status === "open");
    const closedTrades = strictTrades.filter((t) => t.status === "closed");

    const totalActualCost = state.costs.reduce((acc, c) => acc + Number(c.gemini_cost_usd || 0), 0);
    const totalListCost = state.costs.reduce((acc, c) => acc + Number(c.list_price_equiv_usd || 0), 0);

    document.getElementById("karthik-kpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Portfolio Equity</div>
        <div class="kpi-val">${fmtUsd(equity)}</div>
        <div class="kpi-sub ${clsSign(portRet)}">${fmtSignedPct(portRet)} vs ${fmtUsd(startEq, 0)} start</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">S&amp;P 500 (SPY) Baseline</div>
        <div class="kpi-val ${clsSign(spyRet)}">${fmtSignedPct(spyRet)}</div>
        <div class="kpi-sub">SPY: ${latestNav && latestNav.spy_close ? fmtUsd(latestNav.spy_close) : "—"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Cash Reserve</div>
        <div class="kpi-val">${cashPct.toFixed(1)}%</div>
        <div class="kpi-sub">${fmtUsd(cash)} (floor ${rs.cash_floor_pct || 15}%)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Open Positions</div>
        <div class="kpi-val">${openTrades.length} / ${rs.max_open_positions || 10}</div>
        <div class="kpi-sub">Entry cap ${rs.entry_cap_pct || 8}% · Abs ${rs.abs_cap_pct || 10}%</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Completed Trades</div>
        <div class="kpi-val">${closedTrades.length} / ${targetTrades}</div>
        <div class="kpi-sub">Pilot target ≥ ${targetTrades}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Running Cost (Total)</div>
        <div class="kpi-val">${fmtUsd(totalActualCost, 4)}</div>
        <div class="kpi-sub">List equiv: ${fmtUsd(totalListCost, 4)}</div>
      </div>
    `;

    renderEquityChart();

    // Trades table
    const visibleTrades = getPilotTrades().slice().reverse();
    const tradesTbody = document.getElementById("trades-tbody");
    if (!visibleTrades.length) {
      tradesTbody.innerHTML = `<tr><td colspan="12" class="muted">No pilot trades executed yet. Pilot trading window starts ${esc(state.pilot.start)}.</td></tr>`;
    } else {
      tradesTbody.innerHTML = visibleTrades
        .map((t) => {
          const pillCls =
            t.status === "open"
              ? "pill-open"
              : t.status === "closed"
              ? "pill-closed"
              : t.status === "planned"
              ? "pill-planned"
              : "pill-rejected";
          const pnlHtml =
            t.status === "closed" && t.pnl_usd !== null
              ? `<span class="${clsSign(t.pnl_usd)}">${fmtSignedUsd(t.pnl_usd)}<br/>(${fmtSignedPct(t.pnl_pct)})</span>`
              : "—";
          const exitPx = t.exit_price ? fmtUsd(t.exit_price) : "—";
          const testBadge = t.test ? ` <span class="pill pill-planned">TEST</span>` : "";
          return `
            <tr>
              <td><strong>${esc((t.entry_time || "").slice(0, 10))}</strong><br/><span class="muted">${esc(t.id)}</span></td>
              <td><strong>${esc(t.symbol)}</strong>${testBadge}<br/><span class="muted">${esc(t.sector || "")}</span></td>
              <td><span class="pill ${pillCls}">${esc(t.status)}</span></td>
              <td>${Number(t.pct_of_equity_at_entry || 0).toFixed(1)}%<br/><span class="muted">${esc(t.qty)} sh</span></td>
              <td>In: ${fmtUsd(t.entry_price)}<br/>Out: ${exitPx}</td>
              <td>${pnlHtml}</td>
              <td>${t.days_held ?? 0}d</td>
              <td>${esc(t.exit_reason || (t.must_sell_by ? "by " + t.must_sell_by : "—"))}</td>
              <td><strong>${Number(t.signal_score || 0).toFixed(3)}</strong><br/><span class="muted">${esc(t.source)} (${esc(t.event_type)})</span></td>
              <td>
                <div>${esc(t.reason)}</div>
                ${t.news_quote ? `<div class="quote-box">“${esc(t.news_quote)}”</div>` : ""}
              </td>
              <td><a href="${esc(t.news_url)}" target="_blank" rel="noopener noreferrer">Open source ↗</a></td>
              <td>v${esc(t.rule_version || 1)}</td>
            </tr>
          `;
        })
        .join("");
    }

    // Sources trust table
    const srcEntries = Object.entries(state.sources);
    document.getElementById("sources-tbody").innerHTML = srcEntries.length
      ? srcEntries
          .map(([name, s]) => {
            const hist = Array.isArray(s.history) ? s.history : [];
            const lastH = hist.length
              ? hist
                  .slice(-3)
                  .map((h) => `${esc(h.date)}: ${Number(h.old).toFixed(2)}→${Number(h.new).toFixed(2)} (${esc(h.symbol)})`)
                  .join("<br/>")
              : "<span class='muted'>Initial seed trust</span>";
            return `
              <tr>
                <td><strong>${esc(name)}</strong></td>
                <td>${esc(s.tier || "wire")}</td>
                <td><strong>${Number(s.trust || 0.9).toFixed(2)}</strong></td>
                <td>${Number(s.wins || 0)}W / ${Number(s.losses || 0)}L</td>
                <td>${lastH}</td>
              </tr>
            `;
          })
          .join("")
      : `<tr><td colspan="5" class="muted">No sources configured.</td></tr>`;

    // Costs table
    const costsTbody = document.getElementById("costs-tbody");
    const costsTfoot = document.getElementById("costs-tfoot");
    if (!state.costs.length) {
      costsTbody.innerHTML = `<tr><td colspan="7" class="muted">No Gemini API calls recorded yet ($0.0000).</td></tr>`;
      costsTfoot.innerHTML = "";
    } else {
      let sumCalls = 0;
      let sumIn = 0;
      let sumOut = 0;
      costsTbody.innerHTML = state.costs
        .slice()
        .reverse()
        .map((c) => {
          sumCalls += Number(c.calls || 0);
          sumIn += Number(c.input_tokens || 0);
          sumOut += Number(c.output_tokens || 0);
          return `
            <tr>
              <td>${esc(c.date)}</td>
              <td><code>${esc(c.model)}</code></td>
              <td>${Number(c.calls || 0)}</td>
              <td>${Number(c.input_tokens || 0).toLocaleString()} / ${Number(c.output_tokens || 0).toLocaleString()}</td>
              <td>${fmtUsd(c.gemini_cost_usd || 0, 4)}</td>
              <td>${fmtUsd(c.list_price_equiv_usd || 0, 4)}</td>
              <td>$0.00 / $0.00</td>
            </tr>
          `;
        })
        .join("");
      costsTfoot.innerHTML = `
        <tr>
          <td colspan="2">Total to Date</td>
          <td>${sumCalls}</td>
          <td>${sumIn.toLocaleString()} / ${sumOut.toLocaleString()}</td>
          <td>${fmtUsd(totalActualCost, 4)}</td>
          <td>${fmtUsd(totalListCost, 4)}</td>
          <td>$0.00 / $0.00</td>
        </tr>
      `;
    }

    // Active rules grid + version history
    const keyItems = [
      ["Long-only", rs.long_only ? "Yes (no margin/short)" : "No"],
      ["Max hold", `${rs.max_hold_days || 3}d (exit Day +2)`],
      ["Position size", `${rs.size_min_pct || 4}% – ${rs.size_max_pct || 7}%`],
      ["Entry / Abs cap", `${rs.entry_cap_pct || 8}% / ${rs.abs_cap_pct || 10}%`],
      ["Stop / Target", `-${rs.stop_loss_pct || 4}% / +${rs.take_profit_pct || 7}%`],
      ["Cash floor", `${rs.cash_floor_pct || 15}%`],
      ["Sector cap", `${rs.sector_cap_pct || 25}%`],
      ["Loss stops", `-${rs.daily_loss_stop_pct || 2}% day / -${rs.pilot_loss_stop_pct || 5}% pilot`],
      ["Signal bar", `${rs.entry_threshold || 0.35} (floor ${rs.entry_threshold_floor || 0.28})`],
      ["Trading paused", rs.trading_paused ? "Paused" : "Active"],
    ];
    document.getElementById("rules-current-grid").innerHTML = keyItems
      .map(([k, v]) => `<div class="kv-item"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`)
      .join("");

    const versions = (state.rules.versions || []).slice().reverse();
    document.getElementById("rules-history-list").innerHTML = versions
      .map(
        (v) => `
        <div class="stack-item">
          <strong>Version ${esc(v.version)}</strong> · <span class="muted">${esc(v.effective_utc)}</span><br/>
          ${esc(v.summary || "")}
          ${v.changed_by_email_id ? `<div class="muted">Email ID: ${esc(v.changed_by_email_id)}</div>` : ""}
        </div>
      `
      )
      .join("");

    // Inbound emails log
    const emailsTbody = document.getElementById("emails-tbody");
    emailsTbody.innerHTML = state.emails.length
      ? state.emails
          .slice()
          .reverse()
          .map(
            (e) => `
          <tr>
            <td>${esc((e.created_utc || "").slice(0, 16).replace("T", " "))}</td>
            <td>${esc(e.from)}</td>
            <td>${esc(e.subject)}</td>
            <td><span class="pill ${e.classification === "rejected_sender" ? "pill-rejected" : "pill-open"}">${esc(e.classification)}</span></td>
            <td>${e.applied ? `✓ (v${esc(e.new_rule_version)})` : "✗"}</td>
          </tr>
        `
          )
          .join("")
      : `<tr><td colspan="5" class="muted">No inbound rule emails received yet.</td></tr>`;

    // Skipped candidates (last 50)
    const skipped = state.newsSeen
      .filter((n) => n.decision === "skipped")
      .slice(-50)
      .reverse();
    document.getElementById("skipped-tbody").innerHTML = skipped.length
      ? skipped
          .map(
            (n) => `
          <tr>
            <td>${esc((n.created_utc || "").slice(5, 16).replace("T", " "))}</td>
            <td>${esc((n.symbols || []).join(", "))}</td>
            <td>${esc(n.source)}</td>
            <td>${n.signal_score !== null && n.signal_score !== undefined ? Number(n.signal_score).toFixed(3) : "—"}</td>
            <td><code>${esc(n.skip_reason)}</code></td>
            <td>${
              n.url
                ? `<a href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">${esc(n.headline)}</a>`
                : esc(n.headline)
            }</td>
          </tr>
        `
          )
          .join("")
      : `<tr><td colspan="6" class="muted">No skipped items logged yet.</td></tr>`;
  }

  function renderFamilyTab() {
    const families = state.families.length
      ? state.families
      : [{ code: "F01", contribution_usd: 14000, units: 1400 }];

    const sel = document.getElementById("family-select");
    if (!sel.options.length) {
      sel.innerHTML = families
        .map(
          (f) =>
            `<option value="${esc(f.code)}" ${f.code === state.selectedFamily ? "selected" : ""}>${esc(
              f.code
            )} — ${fmtUsd(f.contribution_usd, 0)} (${Number(f.units).toLocaleString()} units)</option>`
        )
        .join("");
    }

    const fam = families.find((f) => f.code === state.selectedFamily) || families[0];
    const startEq = Number(state.meta.starting_equity || 100000);
    const latestNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const equity = latestNav ? Number(latestNav.equity) : startEq;
    const cash = latestNav ? Number(latestNav.cash) : startEq;
    const navPerUnit = equity / TOTAL_UNITS;

    const units = Number(fam.units);
    const contrib = Number(fam.contribution_usd);
    const shareFrac = units / TOTAL_UNITS;
    const curVal = units * navPerUnit;
    const gainUsd = curVal - contrib;
    const gainPct = contrib > 0 ? (gainUsd / contrib) * 100 : 0;

    document.getElementById("family-title").textContent = `Family ${fam.code} — Pilot Sleeve Valuation`;
    document.getElementById(
      "family-positions-heading"
    ).textContent = `Family ${fam.code}'s ${(shareFrac * 100).toFixed(1)}% Proportional Share of Open Holdings`;

    document.getElementById("family-kpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Initial Contribution</div>
        <div class="kpi-val">${fmtUsd(contrib)}</div>
        <div class="kpi-sub">${(shareFrac * 100).toFixed(1)}% of $100,000 pool</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Units Held</div>
        <div class="kpi-val">${units.toLocaleString()}</div>
        <div class="kpi-sub">Out of ${TOTAL_UNITS.toLocaleString()} total units</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Today's Unit NAV</div>
        <div class="kpi-val">${fmtUsd(navPerUnit, 4)}</div>
        <div class="kpi-sub">Start NAV: $10.0000</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Current Sleeve Value</div>
        <div class="kpi-val">${fmtUsd(curVal)}</div>
        <div class="kpi-sub">Units × Today's NAV</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Gain / Loss</div>
        <div class="kpi-val ${clsSign(gainUsd)}">${fmtSignedUsd(gainUsd)}</div>
        <div class="kpi-sub ${clsSign(gainPct)}">${fmtSignedPct(gainPct)} since start</div>
      </div>
    `;

    const livePos = Array.isArray(state.meta.live_positions) ? state.meta.live_positions : [];
    const rows = livePos.map(
      (p) => `
        <tr>
          <td><strong>${esc(p.symbol)}</strong></td>
          <td>${Number(p.pct_of_equity || 0).toFixed(2)}%</td>
          <td>${fmtUsd(Number(p.market_value || 0) * shareFrac)}</td>
        </tr>
      `
    );
    rows.push(`
      <tr>
        <td><strong>Cash Reserve</strong></td>
        <td>${equity > 0 ? ((cash / equity) * 100).toFixed(2) : "100.00"}%</td>
        <td>${fmtUsd(cash * shareFrac)}</td>
      </tr>
    `);
    document.getElementById("family-positions-tbody").innerHTML = rows.join("");
  }

  function renderAnandTab() {
    const startEq = Number(state.meta.starting_equity || 100000);
    const latestNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const equity = latestNav ? Number(latestNav.equity) : startEq;
    const portRet = startEq > 0 ? ((equity - startEq) / startEq) * 100 : 0;
    const spyRet = latestNav ? Number(latestNav.spy_return_pct || 0) : 0;
    const todayRet = latestNav ? Number(latestNav.today_return_pct || 0) : 0;

    const activeRule = getActiveRuleEntry();
    const rs = activeRule.settings || {};
    const cashFloor = Number(rs.cash_floor_pct || 15);
    const absCap = Number(rs.abs_cap_pct || 10);

    const strictTrades = getStrictPilotTrades();
    const closed = strictTrades.filter((t) => t.status === "closed");
    const wins = closed.filter((t) => Number(t.pnl_usd || 0) > 0);
    const winRate = closed.length ? ((wins.length / closed.length) * 100).toFixed(1) + "%" : "—";

    let bestWin = null;
    let worstLoss = null;
    closed.forEach((t) => {
      const p = Number(t.pnl_usd || 0);
      if (!bestWin || p > Number(bestWin.pnl_usd || 0)) bestWin = t;
      if (!worstLoss || p < Number(worstLoss.pnl_usd || 0)) worstLoss = t;
    });

    document.getElementById("anand-kpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Portfolio Value</div>
        <div class="kpi-val">${fmtUsd(equity)}</div>
        <div class="kpi-sub ${clsSign(portRet)}">${fmtSignedPct(portRet)} since start</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">vs S&amp;P 500 (SPY)</div>
        <div class="kpi-val ${clsSign(portRet - spyRet)}">${fmtSignedPct(portRet - spyRet)}</div>
        <div class="kpi-sub">SPY same period: ${fmtSignedPct(spyRet)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Today's Change</div>
        <div class="kpi-val ${clsSign(todayRet)}">${fmtSignedPct(todayRet)}</div>
        <div class="kpi-sub">vs previous market close</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Completed Trades &amp; Win Rate</div>
        <div class="kpi-val">${closed.length} / ${rs.trade_target || 20}</div>
        <div class="kpi-sub">Win rate: ${winRate}</div>
      </div>
    `;

    document.getElementById("anand-highlights").innerHTML = `
      <div class="kv-item">
        <div class="k">Biggest Win</div>
        <div class="v ${bestWin && bestWin.pnl_usd > 0 ? "pos" : ""}">
          ${bestWin ? `${esc(bestWin.symbol)}: ${fmtSignedUsd(bestWin.pnl_usd)} (${fmtSignedPct(bestWin.pnl_pct)})` : "—"}
        </div>
      </div>
      <div class="kv-item">
        <div class="k">Biggest Loss</div>
        <div class="v ${worstLoss && worstLoss.pnl_usd < 0 ? "neg" : ""}">
          ${worstLoss ? `${esc(worstLoss.symbol)}: ${fmtSignedUsd(worstLoss.pnl_usd)} (${fmtSignedPct(worstLoss.pnl_pct)})` : "—"}
        </div>
      </div>
      <div class="kv-item">
        <div class="k">Open Positions Now</div>
        <div class="v">${strictTrades.filter((t) => t.status === "open").length}</div>
      </div>
      <div class="kv-item">
        <div class="k">Active Governance Version</div>
        <div class="v">Version ${esc(activeRule.version || 1)}</div>
      </div>
    `;

    // Live data-driven governance checks
    const livePos = Array.isArray(state.meta.live_positions) ? state.meta.live_positions : [];
    const maxEntryPct = strictTrades.reduce((m, t) => Math.max(m, Number(t.pct_of_equity_at_entry || 0)), 0);
    const maxLivePct = livePos.reduce((m, p) => Math.max(m, Number(p.pct_of_equity || 0)), 0);
    const capOk = maxEntryPct <= absCap + 0.05 && maxLivePct <= absCap + 0.05;

    const minCashPct = state.nav.length
      ? state.nav.reduce((m, n) => Math.min(m, Number(n.cash_pct ?? 100)), 100)
      : 100;
    const minCashUsd = state.nav.length
      ? state.nav.reduce((m, n) => Math.min(m, Number(n.cash ?? startEq)), startEq)
      : startEq;
    const cashOk = minCashUsd >= 0 && minCashPct >= cashFloor - 0.5;

    const maxDaysHeld = strictTrades.reduce((m, t) => Math.max(m, Number(t.days_held || 0)), 0);
    const holdOk = maxDaysHeld <= 3;

    const linksOk = strictTrades.every(
      (t) => t.reason && t.news_url && (t.news_url.startsWith("http://") || t.news_url.startsWith("https://"))
    );

    const checks = [
      {
        ok: capOk,
        title: `No position over ${absCap}% of portfolio`,
        detail: `Peak entry size: ${maxEntryPct.toFixed(2)}% · Peak current holding: ${maxLivePct.toFixed(2)}%`,
      },
      {
        ok: cashOk,
        title: `Cash never below ${cashFloor}% floor (and never negative)`,
        detail: `Lowest recorded cash reserve: ${minCashPct.toFixed(1)}% (${fmtUsd(minCashUsd)})`,
      },
      {
        ok: holdOk,
        title: "Every trade closed within 3 trading days",
        detail: `Longest holding period: ${maxDaysHeld} trading day(s) (target exit Day +2)`,
      },
      {
        ok: linksOk,
        title: "Every trade carries a written reason and public news link",
        detail: `${strictTrades.length} / ${strictTrades.length} pilot trades verified`,
      },
    ];

    document.getElementById("anand-compliance-list").innerHTML = checks
      .map(
        (c) => `
        <div class="compliance-row">
          <span class="chk-icon ${c.ok ? "chk-pass" : "chk-fail"}">${c.ok ? "✓" : "✗"}</span>
          <div>
            <div><strong>${esc(c.title)}</strong></div>
            <div class="muted">${esc(c.detail)}</div>
          </div>
        </div>
      `
      )
      .join("");
  }

  function renderAll() {
    renderHeader();
    renderKarthikTab();
    renderFamilyTab();
    renderAnandTab();
  }

  function setupTabsAndControls() {
    const buttons = document.querySelectorAll(".tab-btn");
    const panels = document.querySelectorAll(".tab-panel");

    function activateTab(tabName) {
      buttons.forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
      panels.forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, "", `#${tabName}`);
      }
    }

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => activateTab(btn.dataset.tab));
    });

    const initialHash = (window.location.hash || "").replace("#", "");
    if (["karthik", "family", "anand"].includes(initialHash)) {
      activateTab(initialHash);
    }

    const chkTest = document.getElementById("toggle-test-trades");
    if (chkTest) {
      chkTest.addEventListener("change", (e) => {
        state.showTestTrades = Boolean(e.target.checked);
        renderKarthikTab();
      });
    }

    const famSelect = document.getElementById("family-select");
    if (famSelect) {
      famSelect.addEventListener("change", (e) => {
        state.selectedFamily = e.target.value;
        renderFamilyTab();
      });
    }
  }

  async function init() {
    setupTabsAndControls();
    try {
      await loadAllData();
      renderAll();
    } catch (err) {
      const banner = document.getElementById("error-banner");
      banner.textContent = "Unable to load dashboard JSON snapshots: " + (err && err.message ? err.message : String(err));
      banner.classList.remove("hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
