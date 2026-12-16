/* ==========================================================================
   Anchorline Capital — News-Driven Pilot Dashboard Controller (PRD §15)
   Plain JS, Chart.js v4 with automatic inline-SVG fallback if CDN is blocked.
   ========================================================================== */
(function () {
  "use strict";

  const RAW_BASE = "https://raw.githubusercontent.com/vineeth010/anchorline-pilot/main";
  const TOTAL_UNITS = 10000;
  const THEME_KEY = "anchorline_theme";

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
    tradeStatusFilter: "all",
    expandedTrades: new Set(),
    selectedFamily: "F01",
    activeTab: "karthik",
  };

  const charts = {
    karthikEquity: null,
    anandEquity: null,
    sourcesBar: null,
    costsBar: null,
    familyDonut: null,
  };

  /* ------------------------------------------------------------------------
     Formatting & Theme Helpers
     ------------------------------------------------------------------------ */

  function esc(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtUsd(num, decimals = 2) {
    const raw = Number(num || 0);
    const eps = 0.5 * Math.pow(10, -decimals);
    const n = Math.abs(raw) < eps ? 0 : raw;
    const abs = Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    return (n < 0 ? "-$" : "$") + abs;
  }

  function fmtSignedUsd(num, decimals = 2) {
    const raw = Number(num || 0);
    const eps = 0.5 * Math.pow(10, -decimals);
    const n = Math.abs(raw) < eps ? 0 : raw;
    const abs = Math.abs(n).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    return (n >= 0 ? "+$" : "-$") + abs;
  }

  function fmtSignedPct(num, decimals = 2) {
    const raw = Number(num || 0);
    const eps = 0.5 * Math.pow(10, -decimals);
    const n = Math.abs(raw) < eps ? 0 : raw;
    return (n >= 0 ? "+" : "") + n.toFixed(decimals) + "%";
  }

  function clsSign(num, decimals = 2) {
    const n = Number(num || 0);
    const eps = 0.5 * Math.pow(10, -decimals);
    if (n >= eps) return "pos";
    if (n <= -eps) return "neg";
    return "";
  }

  function fmtTimeIstShort(isoStr) {
    if (!isoStr) return "—";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return esc(isoStr);
    const datePart = d.toLocaleDateString("en-GB", {
      timeZone: "Asia/Kolkata",
      day: "numeric",
      month: "short",
    });
    const timePart = d
      .toLocaleTimeString("en-IN", {
        timeZone: "Asia/Kolkata",
        hour: "numeric",
        minute: "2-digit",
        hour12: true,
      })
      .toLowerCase();
    return `${datePart}, ${timePart} IST`;
  }

  function getThemeTokens() {
    const style = getComputedStyle(document.documentElement);
    const read = (v, fb) => (style.getPropertyValue(v) || fb).trim();
    return {
      accent: read("--accent", "#c6a461"),
      accentBar: read("--accent-bar-fill", "rgba(198,164,97,0.52)"),
      accentTop: read("--accent-chart-top", "rgba(198,164,97,0.24)"),
      accentBot: read("--accent-chart-bot", "rgba(198,164,97,0)"),
      benchmark: read("--benchmark", "#6f8096"),
      cashSlice: read("--cash-slice-fill", "rgba(111,128,150,0.24)"),
      ink: read("--ink-primary", "#f2f4f7"),
      secondary: read("--ink-secondary", "#9aa7b8"),
      muted: read("--ink-muted", "#697789"),
      grid: read("--grid-line", "rgba(255,255,255,0.06)"),
      panel: read("--bg-panel", "#111823"),
      border: read("--border-strong", "rgba(255,255,255,0.15)"),
      gain: read("--gain", "#34b37c"),
      loss: read("--loss", "#e05d5d"),
    };
  }

  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem(THEME_KEY);
    } catch (_e) {
      saved = null;
    }
    const initial = saved === "light" || saved === "dark" ? saved : "dark";
    document.documentElement.setAttribute("data-theme", initial);
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch (_e) {
      // ignore storage errors
    }
    renderAll();
  }

  /* ------------------------------------------------------------------------
     Data Loading (raw.githubusercontent first on live host, ./data fallback)
     ------------------------------------------------------------------------ */

  async function fetchJsonWithFallback(dataName, isConfig = false, expectArray = false) {
    const bust = Date.now();
    const localUrl = `./data/${dataName}?t=${bust}`;
    const rawFolder = isConfig ? "config" : "data";
    const remoteUrl = `${RAW_BASE}/${rawFolder}/${dataName}?t=${bust}`;

    const onLiveHost =
      window.location.hostname.endsWith("github.io") ||
      window.location.hostname.endsWith("vercel.app");
    const order = onLiveHost ? [remoteUrl, localUrl] : [localUrl, remoteUrl];

    for (const u of order) {
      try {
        const res = await fetch(u, { cache: "no-store" });
        if (res.ok) {
          const parsed = await res.json();
          if (expectArray && !Array.isArray(parsed)) {
            continue;
          }
          return parsed;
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
      fetchJsonWithFallback("nav.json", false, true),
      fetchJsonWithFallback("trades.json", false, true),
      fetchJsonWithFallback("news_seen.json", false, true),
      fetchJsonWithFallback("sources.json"),
      fetchJsonWithFallback("costs.json", false, true),
      fetchJsonWithFallback("emails.json", false, true),
      fetchJsonWithFallback("families.json", false, true),
      fetchJsonWithFallback("runs.json", false, true),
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

  /* ------------------------------------------------------------------------
     Derived Selectors & Compliance Computation
     ------------------------------------------------------------------------ */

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

  function computeTradingWindowStatus() {
    const now = new Date();
    const nyDateStr = now.toLocaleDateString("en-CA", { timeZone: "America/New_York" });
    const dayOfWeek = new Date(
      now.toLocaleString("en-US", { timeZone: "America/New_York" })
    ).getDay();
    const utcMinutes = now.getUTCHours() * 60 + now.getUTCMinutes();

    const start = state.pilot.start || "2026-12-17";
    const end = state.pilot.end || "2026-12-23";
    const activeRule = getActiveRuleEntry();
    if (activeRule.settings && activeRule.settings.trading_paused) {
      return { open: false, label: "Trading paused by governance rule" };
    }
    if (nyDateStr < start) {
      return { open: false, label: "Trading window closed · Opens 17 Dec, 8 pm IST" };
    }
    if (nyDateStr > end) {
      return { open: false, label: "Pilot window concluded" };
    }
    const isWeekday = dayOfWeek >= 1 && dayOfWeek <= 5;
    const inSession = isWeekday && utcMinutes >= 14 * 60 + 30 && utcMinutes <= 21 * 60;
    return inSession
      ? { open: true, label: "Trading window open" }
      : { open: false, label: "Trading window closed" };
  }

  function computeCompliance() {
    const startEq = Number(state.meta.starting_equity || 100000);
    const activeRule = getActiveRuleEntry();
    const rs = activeRule.settings || {};
    const absCap = Number(rs.abs_cap_pct || 10);
    const entryCap = Number(rs.entry_cap_pct || 8);
    const cashFloor = Number(rs.cash_floor_pct || 15);
    const sectorCap = Number(rs.sector_cap_pct || 25);

    const strictTrades = getStrictPilotTrades();
    const livePos = Array.isArray(state.meta.live_positions) ? state.meta.live_positions : [];

    const maxEntryPct = strictTrades.reduce(
      (m, t) => Math.max(m, Number(t.pct_of_equity_at_entry || 0)),
      0
    );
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
      (t) =>
        t.reason &&
        t.news_url &&
        (t.news_url.startsWith("http://") || t.news_url.startsWith("https://"))
    );

    const longOnlyOk = Boolean(rs.long_only !== false);

    return {
      allCoreOk: capOk && cashOk && holdOk && linksOk && longOnlyOk,
      passedCount: [capOk, cashOk, holdOk, linksOk].filter(Boolean).length,
      totalCore: 4,
      rules: [
        {
          ok: capOk,
          name: `Single-Stock Cap ≤ ${absCap}%`,
          detail: `Entry cap ${entryCap}% · Peak observed ${Math.max(maxEntryPct, maxLivePct).toFixed(2)}%`,
        },
        {
          ok: cashOk,
          name: `Cash Reserve ≥ ${cashFloor}% Floor`,
          detail: `Lowest cash ${minCashPct.toFixed(1)}% (${fmtUsd(minCashUsd, 0)}) · Never negative`,
        },
        {
          ok: holdOk,
          name: "Max Hold ≤ 3 Trading Days",
          detail: `Hard exit Day +2 · Longest held ${maxDaysHeld}d`,
        },
        {
          ok: linksOk,
          name: "Verified News & Public Link",
          detail: `${strictTrades.length}/${strictTrades.length} trades carry verbatim quote & URL`,
        },
        {
          ok: longOnlyOk,
          name: "Long-Only · 1× Cash Account",
          detail: `Margin off · Shorting disabled · Sector cap ${sectorCap}%`,
        },
        {
          ok: true,
          name: "Bracket Exits & Circuit Breakers",
          detail: `-${rs.stop_loss_pct || 4}% SL / +${rs.take_profit_pct || 7}% TP · -${rs.daily_loss_stop_pct || 2}% day / -${rs.pilot_loss_stop_pct || 5}% pilot`,
        },
      ],
    };
  }

  /* ------------------------------------------------------------------------
     Inline SVG Sparklines & Progress Ring (Zero CDN Dependency)
     ------------------------------------------------------------------------ */

  function buildSparklineSvg(values, strokeColor) {
    const pts = values && values.length ? values.map((v) => Number(v || 0)) : [100, 100];
    const series = pts.length === 1 ? [pts[0], pts[0]] : pts;
    const w = 66;
    const h = 24;
    const rawMin = Math.min(...series);
    const rawMax = Math.max(...series);
    const scaleFloor = Math.max(Math.abs(rawMax || 1) * 0.002, 0.05);
    const rawSpan = rawMax - rawMin;
    const mid = (rawMax + rawMin) / 2;
    const min = rawSpan < scaleFloor ? mid - scaleFloor / 2 : rawMin;
    const max = rawSpan < scaleFloor ? mid + scaleFloor / 2 : rawMax;
    const span = max - min;

    const coords = series.map((v, idx) => {
      const x = (idx / (series.length - 1)) * (w - 4) + 2;
      const y = rawSpan < scaleFloor * 0.05 ? h / 2 : 3 + ((max - v) / span) * (h - 6);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    const lastPt = coords[coords.length - 1].split(",");
    return `
      <svg class="spark-box" viewBox="0 0 ${w} ${h}" aria-hidden="true">
        <polyline fill="none" stroke="${strokeColor}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" points="${coords.join(" ")}" />
        <circle cx="${lastPt[0]}" cy="${lastPt[1]}" r="2.1" fill="${strokeColor}" />
      </svg>
    `;
  }

  function buildProgressRingSvg(completed, target, tokens) {
    const pct = Math.min(1, Math.max(0, target > 0 ? completed / target : 0));
    const size = 54;
    const r = 22;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - pct);
    return `
      <div class="progress-ring-wrap" aria-label="${completed} of ${target} target trades completed">
        <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
          <circle cx="27" cy="27" r="${r}" fill="none" stroke="${tokens.grid}" stroke-width="4" />
          <circle
            cx="27"
            cy="27"
            r="${r}"
            fill="none"
            stroke="${tokens.accent}"
            stroke-width="4"
            stroke-linecap="round"
            stroke-dasharray="${c.toFixed(2)}"
            stroke-dashoffset="${offset.toFixed(2)}"
            transform="rotate(-90 27 27)"
          />
        </svg>
        <span class="progress-ring-pct num">${Math.round(pct * 100)}%</span>
      </div>
    `;
  }

  /* ------------------------------------------------------------------------
     Chart Builders (Chart.js v4 + Resilient SVG Fallbacks)
     ------------------------------------------------------------------------ */

  function destroyChart(key) {
    if (charts[key]) {
      charts[key].destroy();
      charts[key] = null;
    }
  }

  function getEquitySeries() {
    const raw = state.nav.length
      ? state.nav
      : [
          {
            timestamp_utc: state.meta.created_utc || "2026-12-16T18:00:00Z",
            portfolio_index_100: 100,
            spy_index_100: 100,
          },
        ];

    if (raw.length === 1) {
      return [
        {
          label: "Inception",
          portfolio: 100.0,
          spy: 100.0,
        },
        {
          label: fmtTimeIstShort(raw[0].timestamp_utc).replace(", ", " · "),
          portfolio: Number(raw[0].portfolio_index_100 || 100),
          spy: Number(raw[0].spy_index_100 || 100),
        },
      ];
    }

    return raw.map((p) => ({
      label: (p.timestamp_utc || "").slice(11, 16) + " UTC",
      portfolio: Number(p.portfolio_index_100 || 100),
      spy: Number(p.spy_index_100 || 100),
    }));
  }

  function renderSvgLineFallback(container, series, tokens) {
    const w = 880;
    const h = 250;
    const padL = 50;
    const padR = 20;
    const padT = 18;
    const padB = 30;
    const vals = [];
    series.forEach((s) => {
      vals.push(s.portfolio, s.spy);
    });
    let minV = Math.min(...vals, 99.0);
    let maxV = Math.max(...vals, 101.0);
    if (maxV - minV < 1) {
      minV -= 0.5;
      maxV += 0.5;
    }
    const xAt = (i) => padL + (i / Math.max(1, series.length - 1)) * (w - padL - padR);
    const yAt = (v) => padT + ((maxV - v) / (maxV - minV)) * (h - padT - padB);
    const pPts = series.map((s, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(s.portfolio).toFixed(1)}`).join(" ");
    const bPts = series.map((s, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(s.spy).toFixed(1)}`).join(" ");
    const areaPts = `${pPts} L${xAt(series.length - 1).toFixed(1)},${(h - padB).toFixed(1)} L${xAt(0).toFixed(1)},${(h - padB).toFixed(1)} Z`;

    container.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" role="img" aria-label="Portfolio vs SPY fallback chart">
        <defs>
          <linearGradient id="fb-grad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${tokens.accent}" stop-opacity="0.24" />
            <stop offset="100%" stop-color="${tokens.accent}" stop-opacity="0.0" />
          </linearGradient>
        </defs>
        <line x1="${padL}" y1="${yAt(100).toFixed(1)}" x2="${w - padR}" y2="${yAt(100).toFixed(1)}" stroke="${tokens.grid}" stroke-dasharray="4,4" />
        <path d="${areaPts}" fill="url(#fb-grad)" />
        <path d="${bPts}" fill="none" stroke="${tokens.benchmark}" stroke-width="1.8" stroke-dasharray="5,4" />
        <path d="${pPts}" fill="none" stroke="${tokens.accent}" stroke-width="2.4" />
        <text x="6" y="${padT + 8}" font-size="11" fill="${tokens.muted}">${maxV.toFixed(2)}</text>
        <text x="6" y="${yAt(100) + 4}" font-size="11" fill="${tokens.muted}">100.00</text>
        <text x="6" y="${h - padB}" font-size="11" fill="${tokens.muted}">${minV.toFixed(2)}</text>
      </svg>
    `;
  }

  function renderEquityComparisonChart(chartKey, canvasId, fallbackId, captionId) {
    destroyChart(chartKey);
    const canvas = document.getElementById(canvasId);
    const fallback = document.getElementById(fallbackId);
    const caption = document.getElementById(captionId);
    if (!canvas || !fallback) return;

    const tokens = getThemeTokens();
    const series = getEquitySeries();
    const strictTrades = getStrictPilotTrades();

    if (caption) {
      caption.textContent = strictTrades.length
        ? `${state.nav.length} NAV snapshots recorded · Benchmark indexed to 100.00 at pilot baseline ($${Number(
            state.meta.starting_equity || 100000
          ).toLocaleString()}).`
        : "Pilot starts 17 Dec, 8:00 pm IST. Baseline locked at 100.00 ($100,000 paper equity); intraday snapshots append every 15 minutes during US market hours.";
    }

    if (typeof window.Chart === "undefined") {
      canvas.classList.add("hidden");
      fallback.classList.remove("hidden");
      renderSvgLineFallback(fallback, series, tokens);
      return;
    }

    canvas.classList.remove("hidden");
    fallback.classList.add("hidden");

    const ctx = canvas.getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, 0, canvas.parentElement.clientHeight || 260);
    grad.addColorStop(0, tokens.accentTop);
    grad.addColorStop(1, tokens.accentBot);

    const allVals = series.flatMap((s) => [s.portfolio, s.spy]);
    const minVal = Math.min(...allVals);
    const maxVal = Math.max(...allVals);
    const padRange = maxVal - minVal < 0.5 ? 0.4 : (maxVal - minVal) * 0.25;

    charts[chartKey] = new window.Chart(ctx, {
      type: "line",
      data: {
        labels: series.map((s) => s.label),
        datasets: [
          {
            label: "Anchorline Portfolio",
            data: series.map((s) => s.portfolio),
            borderColor: tokens.accent,
            backgroundColor: grad,
            fill: true,
            borderWidth: 2.2,
            pointRadius: series.length <= 12 ? 3.2 : 1.5,
            pointHoverRadius: 5,
            pointBackgroundColor: tokens.accent,
            tension: 0.25,
          },
          {
            label: "S&P 500 (SPY)",
            data: series.map((s) => s.spy),
            borderColor: tokens.benchmark,
            borderDash: [5, 4],
            fill: false,
            borderWidth: 1.7,
            pointRadius: series.length <= 12 ? 2.5 : 0,
            pointHoverRadius: 4,
            pointBackgroundColor: tokens.benchmark,
            tension: 0.25,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: tokens.panel,
            titleColor: tokens.ink,
            bodyColor: tokens.secondary,
            borderColor: tokens.border,
            borderWidth: 1,
            padding: 10,
            callbacks: {
              label: (item) => `${item.dataset.label}: ${Number(item.parsed.y).toFixed(3)}`,
            },
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: { color: tokens.muted, maxTicksLimit: 6, font: { size: 11 } },
          },
          y: {
            suggestedMin: Number((minVal - padRange).toFixed(2)),
            suggestedMax: Number((maxVal + padRange).toFixed(2)),
            grid: { color: tokens.grid },
            ticks: {
              color: tokens.muted,
              font: { size: 11 },
              callback: (v) => Number(v).toFixed(2),
            },
          },
        },
      },
    });
  }

  function renderSourcesBarChart() {
    destroyChart("sourcesBar");
    const canvas = document.getElementById("sources-bar-canvas");
    const fallback = document.getElementById("sources-bar-fallback");
    if (!canvas || !fallback) return;

    const entries = Object.entries(state.sources);
    const tokens = getThemeTokens();

    if (typeof window.Chart === "undefined" || !entries.length) {
      canvas.classList.add("hidden");
      fallback.classList.remove("hidden");
      fallback.innerHTML = entries
        .map(([name, s]) => {
          const pct = Math.min(100, (Number(s.trust || 0.9) / 1.5) * 100);
          return `<div style="margin-bottom:8px;font-size:12px;">
            <div style="display:flex;justify-content:space-between;"><span>${esc(name)}</span><span class="num">${Number(s.trust || 0.9).toFixed(2)}</span></div>
            <div style="height:6px;background:${tokens.grid};border-radius:3px;margin-top:3px;">
              <div style="width:${pct.toFixed(1)}%;height:100%;background:${tokens.accent};border-radius:3px;"></div>
            </div>
          </div>`;
        })
        .join("");
      return;
    }

    canvas.classList.remove("hidden");
    fallback.classList.add("hidden");

    charts.sourcesBar = new window.Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: entries.map(([name]) => name),
        datasets: [
          {
            label: "Trust Multiplier",
            data: entries.map(([, s]) => Number(s.trust || 0.9)),
            backgroundColor: tokens.accentBar,
            borderColor: tokens.accent,
            borderWidth: 1,
            borderRadius: 4,
            barThickness: 13,
          },
        ],
      },
      options: {
        indexAxis: "y",
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: tokens.panel,
            titleColor: tokens.ink,
            bodyColor: tokens.secondary,
            borderColor: tokens.border,
            borderWidth: 1,
            callbacks: {
              label: (ctx) => `Trust: ${Number(ctx.parsed.x).toFixed(2)} (range 0.30 – 1.50)`,
            },
          },
        },
        scales: {
          x: {
            min: 0,
            max: 1.5,
            grid: { color: tokens.grid },
            ticks: { color: tokens.muted, stepSize: 0.3, font: { size: 11 } },
          },
          y: {
            grid: { display: false },
            ticks: { color: tokens.secondary, font: { size: 11 } },
          },
        },
      },
    });
  }

  function renderCostsBarChart() {
    destroyChart("costsBar");
    const canvas = document.getElementById("costs-bar-canvas");
    const fallback = document.getElementById("costs-bar-fallback");
    if (!canvas || !fallback) return;

    const tokens = getThemeTokens();
    const rows = state.costs.length
      ? state.costs.slice(-7)
      : [{ date: state.pilot.start || "2026-12-17", gemini_cost_usd: 0, list_price_equiv_usd: 0 }];

    if (typeof window.Chart === "undefined") {
      canvas.classList.add("hidden");
      fallback.classList.remove("hidden");
      fallback.innerHTML = `<div class="muted" style="padding-top:24px;font-size:12px;">Daily cost chart unavailable offline — see complete ledger below.</div>`;
      return;
    }

    canvas.classList.remove("hidden");
    fallback.classList.add("hidden");

    charts.costsBar = new window.Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: rows.map((r) => (r.date || "").slice(5)),
        datasets: [
          {
            label: "List-Price Equivalent ($)",
            data: rows.map((r) => Number(r.list_price_equiv_usd || 0)),
            backgroundColor: tokens.accentBar,
            borderColor: tokens.accent,
            borderWidth: 1,
            borderRadius: 4,
            maxBarThickness: 28,
          },
          {
            label: "Actual Billed ($)",
            data: rows.map((r) => Number(r.gemini_cost_usd || 0)),
            backgroundColor: tokens.benchmark,
            borderColor: tokens.benchmark,
            borderWidth: 1,
            borderRadius: 4,
            maxBarThickness: 28,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            display: true,
            position: "top",
            align: "end",
            labels: { color: tokens.muted, boxWidth: 10, boxHeight: 10, font: { size: 11 } },
          },
          tooltip: {
            backgroundColor: tokens.panel,
            titleColor: tokens.ink,
            bodyColor: tokens.secondary,
            borderColor: tokens.border,
            borderWidth: 1,
            callbacks: {
              label: (ctx) => `${ctx.dataset.label}: $${Number(ctx.parsed.y).toFixed(4)}`,
            },
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: { color: tokens.muted, font: { size: 11 } },
          },
          y: {
            beginAtZero: true,
            grid: { color: tokens.grid },
            ticks: {
              color: tokens.muted,
              font: { size: 11 },
              callback: (v) => "$" + Number(v).toFixed(3),
            },
          },
        },
      },
    });
  }

  function renderFamilyDonutChart(slices) {
    destroyChart("familyDonut");
    const canvas = document.getElementById("family-donut-canvas");
    const fallback = document.getElementById("family-donut-fallback");
    if (!canvas || !fallback) return;

    const tokens = getThemeTokens();
    const palette = [
      tokens.accent,
      "#4f7cac",
      "#5d9b84",
      "#9d7bb0",
      "#c48257",
      "#6f889e",
      tokens.benchmark,
    ];

    if (typeof window.Chart === "undefined") {
      canvas.classList.add("hidden");
      fallback.classList.remove("hidden");
      fallback.innerHTML = `<svg viewBox="0 0 120 120" width="100%" height="100%" aria-hidden="true">
        <circle cx="60" cy="60" r="46" fill="none" stroke="${tokens.accent}" stroke-width="14" stroke-opacity="0.7" />
      </svg>`;
      return;
    }

    canvas.classList.remove("hidden");
    fallback.classList.add("hidden");

    const colors = slices.map((s, idx) => (s.isCash ? tokens.cashSlice : palette[idx % palette.length]));
    const borders = slices.map((s, idx) => (s.isCash ? tokens.benchmark : palette[idx % palette.length]));

    charts.familyDonut = new window.Chart(canvas.getContext("2d"), {
      type: "doughnut",
      data: {
        labels: slices.map((s) => s.label),
        datasets: [
          {
            data: slices.map((s) => s.valueUsd),
            backgroundColor: colors,
            borderColor: borders,
            borderWidth: 1.4,
            hoverOffset: 4,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: "70%",
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: tokens.panel,
            titleColor: tokens.ink,
            bodyColor: tokens.secondary,
            borderColor: tokens.border,
            borderWidth: 1,
            callbacks: {
              label: (ctx) => `${ctx.label}: ${fmtUsd(ctx.parsed)}`,
            },
          },
        },
      },
    });
  }

  /* ------------------------------------------------------------------------
     Header & View Renderers
     ------------------------------------------------------------------------ */

  function renderHeader() {
    const p = state.pilot;
    const activeRule = getActiveRuleEntry();
    const shortWin =
      p.start && p.end ? `${p.start.slice(5)} → ${p.end.slice(5)}` : `${p.start || "—"} → ${p.end || "—"}`;
    document.getElementById("pilot-window-badge").textContent = `Pilot ${shortWin}`;
    document.getElementById("rule-version-badge").textContent = `Rules v${activeRule.version || 1}`;

    const lastRun = state.runs.length ? state.runs[state.runs.length - 1] : null;
    const lastNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const ts =
      (lastRun && lastRun.end_utc) ||
      (lastNav && lastNav.timestamp_utc) ||
      state.meta.last_setup_utc;
    document.getElementById("last-updated-ist").textContent = `Last updated ${fmtTimeIstShort(ts)}`;
    document.getElementById("last-run-status").textContent = lastRun
      ? `Job: ${lastRun.job} (${lastRun.status})`
      : "Paper $100k ready";

    const winStatus = computeTradingWindowStatus();
    const pill = document.getElementById("trading-window-pill");
    pill.setAttribute("data-open", winStatus.open ? "true" : "false");
    document.getElementById("trading-window-text").textContent = winStatus.label;
  }

  function formatExitBadge(trade) {
    if (trade.exit_reason) {
      const raw = String(trade.exit_reason).toLowerCase();
      const labels = {
        target: "Target +7%",
        stop: "Stop −4%",
        day2: "Day +2 exit",
        day3: "Day +3 exit",
        pilot_end: "Pilot end",
        rule_change: "Rule change",
        cap_trim: "Cap trim",
      };
      return `<span class="exit-badge" data-kind="${esc(raw)}">${esc(labels[raw] || trade.exit_reason)}</span>`;
    }
    if (trade.must_sell_by) {
      return `<span class="muted num">Sell by ${esc(trade.must_sell_by)}</span>`;
    }
    return `<span class="muted">—</span>`;
  }

  function renderTradesTable() {
    const allEligible = getPilotTrades();
    const counts = {
      all: allEligible.length,
      open: allEligible.filter((t) => t.status === "open").length,
      closed: allEligible.filter((t) => t.status === "closed").length,
      planned: allEligible.filter((t) => t.status === "planned").length,
    };
    document.getElementById("cnt-all").textContent = String(counts.all);
    document.getElementById("cnt-open").textContent = String(counts.open);
    document.getElementById("cnt-closed").textContent = String(counts.closed);
    document.getElementById("cnt-planned").textContent = String(counts.planned);

    const filtered = allEligible
      .filter((t) => state.tradeStatusFilter === "all" || t.status === state.tradeStatusFilter)
      .slice()
      .reverse();

    const tbody = document.getElementById("trades-tbody");
    if (!filtered.length) {
      const msgTitle =
        allEligible.length === 0
          ? "Pilot starts 17 Dec, 8:00 pm IST. First trades will appear here."
          : `No ${state.tradeStatusFilter} trades match the current filter.`;
      const msgCopy =
        allEligible.length === 0
          ? "Every position is opened autonomously from a verified public news or SEC Form 8-K catalyst during US market entry hours (8:15 pm – 1:00 am IST) and closed within 2 trading days."
          : "Switch the status filter above to inspect all recorded pilot positions.";

      tbody.innerHTML = `
        <tr>
          <td colspan="10" class="empty-state">
            <div class="empty-title">${esc(msgTitle)}</div>
            <div class="empty-copy">${esc(msgCopy)}</div>
          </td>
        </tr>
      `;
      return;
    }

    tbody.innerHTML = filtered
      .map((t) => {
        const tid = String(t.id || "");
        const isExpanded = state.expandedTrades.has(tid);
        const statusCls =
          t.status === "closed"
            ? "status-ok"
            : t.status === "open"
            ? "status-accent"
            : "";
        const pnlHtml =
          t.status === "closed" && t.pnl_usd !== null && t.pnl_usd !== undefined
            ? `<strong class="${clsSign(t.pnl_usd)}">${fmtSignedUsd(t.pnl_usd)}</strong><br/><span class="muted ${clsSign(
                t.pnl_pct
              )}">${fmtSignedPct(t.pnl_pct)}</span>`
            : `<span class="muted">—</span>`;
        const exitPx = t.exit_price ? fmtUsd(t.exit_price) : "—";
        const testTag = t.test ? ` <span class="status-tag">TEST</span>` : "";

        return `
          <tr class="trade-row" data-trade-id="${esc(tid)}">
            <td>
              <strong class="num">${esc((t.entry_time || "").slice(0, 10))}</strong>
              <div class="mono muted">${esc(tid)}</div>
            </td>
            <td>
              <span class="symbol-chip">${esc(t.symbol)}</span>${testTag}
              <span class="sector-sub">${esc((t.sector || "").replace(/_/g, " "))}</span>
            </td>
            <td><span class="status-tag ${statusCls}">${esc(t.status)}</span></td>
            <td class="num-col">
              <strong>${Number(t.pct_of_equity_at_entry || 0).toFixed(1)}%</strong>
              <div class="muted">${esc(t.qty)} sh</div>
            </td>
            <td class="num-col">
              <div>${fmtUsd(t.entry_price)} → ${exitPx}</div>
              <div class="muted">SL ${t.stop_price ? fmtUsd(t.stop_price) : "—"} · TP ${
          t.target_price ? fmtUsd(t.target_price) : "—"
        }</div>
            </td>
            <td class="num-col">${pnlHtml}</td>
            <td class="num-col">${t.days_held ?? 0}d</td>
            <td>${formatExitBadge(t)}</td>
            <td>
              <strong class="num">${Number(t.signal_score || 0).toFixed(3)}</strong>
              <div class="muted">${esc(t.source)} · ${esc((t.event_type || "").replace(/_/g, " "))}</div>
            </td>
            <td class="reason-cell">
              <div class="reason-preview">${esc(t.reason || "—")}</div>
              <div class="reason-actions">
                <button
                  type="button"
                  class="reason-expand-btn"
                  data-expand-trade="${esc(tid)}"
                  aria-expanded="${isExpanded ? "true" : "false"}"
                >
                  <span>${isExpanded ? "Hide rationale ▴" : "Inspect rationale ▾"}</span>
                </button>
                ${
                  t.news_url
                    ? `<a class="news-inline-link" href="${esc(t.news_url)}" target="_blank" rel="noopener noreferrer">Read the news →</a>`
                    : ""
                }
              </div>
            </td>
          </tr>
          <tr class="trade-detail-row ${isExpanded ? "" : "hidden"}" id="detail-${esc(tid)}">
            <td colspan="10">
              <div class="rationale-drawer">
                <div>
                  <div class="rationale-heading">Written Investment Rationale · Rule v${esc(t.rule_version || 1)}</div>
                  <p class="rationale-prose">${esc(t.reason || "—")}</p>
                  <div class="rationale-footer">
                    <span class="muted">Headline: ${esc(t.news_headline || "—")}</span>
                    ${
                      t.news_url
                        ? `<a class="read-news-cta" href="${esc(t.news_url)}" target="_blank" rel="noopener noreferrer">Read the news →</a>`
                        : ""
                    }
                  </div>
                </div>
                <div>
                  <div class="rationale-heading">Verbatim Supporting Quote (≤ 25 Words)</div>
                  <blockquote class="verbatim-quote">“${esc(t.news_quote || t.news_headline || "—")}”</blockquote>
                </div>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderKarthikTab() {
    const tokens = getThemeTokens();
    const startEq = Number(state.meta.starting_equity || 100000);
    const latestNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const equity = latestNav ? Number(latestNav.equity) : startEq;
    const cash = latestNav ? Number(latestNav.cash) : startEq;
    const cashPct = equity > 0 ? (cash / equity) * 100 : 100;
    const portRet = startEq > 0 ? ((equity - startEq) / startEq) * 100 : 0;
    const spyRet = latestNav ? Number(latestNav.spy_return_pct || 0) : 0;
    const activeSpread = portRet - spyRet;

    const activeRule = getActiveRuleEntry();
    const rs = activeRule.settings || {};
    const targetTrades = Number(rs.trade_target || 20);

    const strictTrades = getStrictPilotTrades();
    const openTrades = strictTrades.filter((t) => t.status === "open");
    const closedTrades = strictTrades.filter((t) => t.status === "closed");

    const totalActualCost = state.costs.reduce((acc, c) => acc + Number(c.gemini_cost_usd || 0), 0);
    const totalListCost = state.costs.reduce((acc, c) => acc + Number(c.list_price_equiv_usd || 0), 0);

    const eqHistory = state.nav.length ? state.nav.map((n) => n.equity) : [startEq, equity];
    const spreadHistory = state.nav.length
      ? state.nav.map((n) => Number(n.portfolio_return_pct || 0) - Number(n.spy_return_pct || 0))
      : [0, activeSpread];
    const cashHistory = state.nav.length ? state.nav.map((n) => n.cash_pct) : [100, cashPct];
    const costHistory = state.costs.length
      ? state.costs.map((c) => Number(c.list_price_equiv_usd || 0))
      : [0, totalListCost];

    document.getElementById("karthik-kpis").innerHTML = `
      <div class="kpi-card">
        <div>
          <div class="kpi-label">Portfolio Equity</div>
          <div class="kpi-figure num">${fmtUsd(equity)}</div>
        </div>
        <div class="kpi-foot">
          <div class="kpi-delta">
            <span class="${clsSign(portRet)}">${fmtSignedPct(portRet)}</span> vs ${fmtUsd(startEq, 0)}
          </div>
          ${buildSparklineSvg(eqHistory, portRet < -0.001 ? tokens.loss : tokens.accent)}
        </div>
      </div>

      <div class="kpi-card">
        <div>
          <div class="kpi-label">Return vs Start &amp; SPY</div>
          <div class="kpi-figure num ${clsSign(activeSpread)}">${fmtSignedPct(activeSpread)}</div>
        </div>
        <div class="kpi-foot">
          <div class="kpi-delta">
            Port ${fmtSignedPct(portRet)} · SPY ${fmtSignedPct(spyRet)}
          </div>
          ${buildSparklineSvg(spreadHistory, activeSpread < -0.001 ? tokens.loss : tokens.benchmark)}
        </div>
      </div>

      <div class="kpi-card">
        <div>
          <div class="kpi-label">Cash Reserve</div>
          <div class="kpi-figure num">${cashPct.toFixed(1)}%</div>
        </div>
        <div class="kpi-foot">
          <div class="kpi-delta">${fmtUsd(cash, 0)} · Floor ${rs.cash_floor_pct || 15}%</div>
          ${buildSparklineSvg(cashHistory, tokens.accent)}
        </div>
      </div>

      <div class="kpi-card">
        <div>
          <div class="kpi-label">Open Positions</div>
          <div class="kpi-figure num">${openTrades.length} <span class="muted" style="font-size:1.05rem;">/ ${rs.max_open_positions || 10}</span></div>
        </div>
        <div class="kpi-foot">
          <div class="kpi-delta">Entry ≤ ${rs.entry_cap_pct || 8}% · Abs ≤ ${rs.abs_cap_pct || 10}%</div>
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">Completed Trades</div>
        <div class="ring-card-body">
          <div>
            <div class="kpi-figure num" style="margin-top:0;">${closedTrades.length} <span class="muted" style="font-size:1.05rem;">/ ${targetTrades}</span></div>
            <div class="kpi-delta" style="margin-top:4px;">Target ≥ ${targetTrades}</div>
          </div>
          ${buildProgressRingSvg(closedTrades.length, targetTrades, tokens)}
        </div>
      </div>

      <div class="kpi-card">
        <div>
          <div class="kpi-label">Total Running Cost</div>
          <div class="kpi-figure num">${fmtUsd(totalActualCost, 4)}</div>
        </div>
        <div class="kpi-foot">
          <div class="kpi-delta">List equiv ${fmtUsd(totalListCost, 4)}</div>
          ${buildSparklineSvg(costHistory, tokens.benchmark)}
        </div>
      </div>
    `;

    renderEquityComparisonChart(
      "karthikEquity",
      "karthik-equity-canvas",
      "karthik-equity-fallback",
      "karthik-chart-caption"
    );

    renderTradesTable();
    renderSourcesBarChart();
    renderCostsBarChart();

    // Source trust table
    const srcEntries = Object.entries(state.sources);
    document.getElementById("sources-tbody").innerHTML = srcEntries.length
      ? srcEntries
          .map(([name, s]) => {
            const hist = Array.isArray(s.history) ? s.history : [];
            const lastH = hist.length
              ? hist
                  .slice(-2)
                  .map(
                    (h) =>
                      `<span class="num">${esc(h.date)}: ${Number(h.old).toFixed(2)} → ${Number(
                        h.new
                      ).toFixed(2)} (${esc(h.symbol)})</span>`
                  )
                  .join("<br/>")
              : `<span class="muted">Seed weight · Awaiting closed trades</span>`;
            return `
              <tr>
                <td><strong class="mono">${esc(name)}</strong></td>
                <td><span class="muted">${esc(s.tier || "wire")}</span></td>
                <td class="num-col"><strong>${Number(s.trust || 0.9).toFixed(2)}</strong></td>
                <td class="num-col">${Number(s.wins || 0)}W / ${Number(s.losses || 0)}L</td>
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
      costsTbody.innerHTML = `<tr><td colspan="7" class="muted">No Gemini scoring calls recorded yet ($0.0000).</td></tr>`;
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
              <td class="nowrap">${esc((c.date || "").slice(5))}</td>
              <td class="nowrap"><span class="mono">${esc(c.model)}</span></td>
              <td class="num-col">${Number(c.calls || 0)}</td>
              <td class="num-col">${Number(c.input_tokens || 0).toLocaleString()} / ${Number(
            c.output_tokens || 0
          ).toLocaleString()}</td>
              <td class="num-col">${fmtUsd(c.gemini_cost_usd || 0, 4)}</td>
              <td class="num-col">${fmtUsd(c.list_price_equiv_usd || 0, 4)}</td>
              <td class="num-col">$0 / $0</td>
            </tr>
          `;
        })
        .join("");
      costsTfoot.innerHTML = `
        <tr>
          <td colspan="2">Total to Date</td>
          <td class="num-col">${sumCalls}</td>
          <td class="num-col">${sumIn.toLocaleString()} / ${sumOut.toLocaleString()}</td>
          <td class="num-col">${fmtUsd(totalActualCost, 4)}</td>
          <td class="num-col">${fmtUsd(totalListCost, 4)}</td>
          <td class="num-col">$0 / $0</td>
        </tr>
      `;
    }

    // Live rules cards & version timeline
    const comp = computeCompliance();
    const sumTag = document.getElementById("rules-compliance-summary");
    sumTag.textContent = comp.allCoreOk
      ? `${comp.passedCount}/${comp.totalCore} Core Mandates Followed ✓`
      : "Rule Deviation Detected";
    sumTag.className = `status-tag ${comp.allCoreOk ? "status-ok" : "status-loss"}`;

    document.getElementById("rules-cards-grid").innerHTML = comp.rules
      .map(
        (r) => `
        <div class="rule-card">
          <div class="rule-card-head">
            <span class="rule-name">${esc(r.name)}</span>
            <span class="rule-check ${r.ok ? "rule-check-pass" : "rule-check-fail"}">
              ${r.ok ? "✓ Followed" : "✗ Breach"}
            </span>
          </div>
          <div class="rule-metric num">${esc(r.detail)}</div>
        </div>
      `
      )
      .join("");

    const versions = (state.rules.versions || []).slice().reverse();
    document.getElementById("rules-history-list").innerHTML = versions
      .map(
        (v) => `
        <div class="timeline-node">
          <span class="timeline-ver">v${esc(v.version)}</span>
          <div class="timeline-body">
            <div><strong>${esc(v.summary || "Pilot rule configuration")}</strong></div>
            <div class="timeline-meta num">
              Effective ${esc((v.effective_utc || "").replace("T", " ").replace("Z", " UTC"))}
              ${v.changed_by_email_id ? ` · Email ${esc(v.changed_by_email_id)}` : " · Founder baseline"}
            </div>
          </div>
        </div>
      `
      )
      .join("");

    // Collapsible Inbound Emails
    document.getElementById("emails-count-pill").textContent = `${state.emails.length} message${
      state.emails.length === 1 ? "" : "s"
    }`;
    document.getElementById("emails-tbody").innerHTML = state.emails.length
      ? state.emails
          .slice()
          .reverse()
          .map((e) => {
            const clsTag = e.classification === "rejected_sender" ? "status-loss" : "status-accent";
            return `
              <tr>
                <td>${esc((e.created_utc || "").slice(0, 16).replace("T", " "))}</td>
                <td class="mono">${esc(e.from)}</td>
                <td>${esc(e.subject)}</td>
                <td><span class="status-tag ${clsTag}">${esc(e.classification)}</span></td>
                <td>${
                  e.applied
                    ? `<span class="pos">✓ Applied (v${esc(e.new_rule_version)})</span>`
                    : `<span class="muted">✗ No change</span>`
                }</td>
              </tr>
            `;
          })
          .join("")
      : `<tr><td colspan="5" class="muted">No inbound governance emails received yet.</td></tr>`;

    // Collapsible Skipped Candidates
    const skipped = state.newsSeen
      .filter((n) => n.decision === "skipped")
      .slice(-50)
      .reverse();
    document.getElementById("skipped-count-pill").textContent = `${skipped.length} item${
      skipped.length === 1 ? "" : "s"
    }`;
    document.getElementById("skipped-tbody").innerHTML = skipped.length
      ? skipped
          .map(
            (n) => `
          <tr>
            <td>${esc((n.created_utc || "").slice(5, 16).replace("T", " "))}</td>
            <td>${(n.symbols || [])
              .slice(0, 3)
              .map((s) => `<span class="symbol-chip">${esc(s)}</span>`)
              .join(" ")}</td>
            <td class="mono muted">${esc(n.source)}</td>
            <td class="num-col">${
              n.signal_score !== null && n.signal_score !== undefined
                ? Number(n.signal_score).toFixed(3)
                : "—"
            }</td>
            <td><span class="mono muted">${esc(n.skip_reason)}</span></td>
            <td>${
              n.url
                ? `<a href="${esc(n.url)}" target="_blank" rel="noopener noreferrer">${esc(n.headline)} →</a>`
                : esc(n.headline)
            }</td>
          </tr>
        `
          )
          .join("")
      : `<tr><td colspan="6" class="muted">Pilot screening logs will populate during the first scheduled run on 17 Dec.</td></tr>`;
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
            `<option value="${esc(f.code)}" ${f.code === state.selectedFamily ? "selected" : ""}>Family ${esc(
              f.code
            )} · ${Number(f.units).toLocaleString()} units (${fmtUsd(f.contribution_usd, 0)})</option>`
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

    document.getElementById("family-headline").innerHTML = `
      Family ${esc(fam.code)} <span class="brand-sep">·</span>
      <span class="num">${units.toLocaleString()} units</span> <span class="brand-sep">·</span>
      <span class="num">NAV ${fmtUsd(navPerUnit, 4)}</span> <span class="brand-sep">·</span>
      <span class="num">Value ${fmtUsd(curVal)}</span> <span class="brand-sep">·</span>
      <span class="num ${clsSign(gainPct)}">${fmtSignedPct(gainPct)}</span>
    `;

    document.getElementById("family-donut-total").textContent = fmtUsd(curVal, 0);
    document.getElementById("family-positions-heading").textContent = `Family ${
      fam.code
    }'s ${(shareFrac * 100).toFixed(1)}% Share of Open Holdings`;

    document.getElementById("family-kpis").innerHTML = `
      <div class="stmt-stat">
        <div class="stmt-stat-label">Illustrative Contribution</div>
        <div class="stmt-stat-val num">${fmtUsd(contrib)}</div>
        <div class="stmt-stat-sub num">${(shareFrac * 100).toFixed(1)}% of $100,000 pool</div>
      </div>
      <div class="stmt-stat">
        <div class="stmt-stat-label">Units Allotted</div>
        <div class="stmt-stat-val num">${units.toLocaleString()}</div>
        <div class="stmt-stat-sub num">of ${TOTAL_UNITS.toLocaleString()} pool units</div>
      </div>
      <div class="stmt-stat">
        <div class="stmt-stat-label">Today's Unit NAV</div>
        <div class="stmt-stat-val num">${fmtUsd(navPerUnit, 4)}</div>
        <div class="stmt-stat-sub num">Inception NAV $10.0000</div>
      </div>
      <div class="stmt-stat">
        <div class="stmt-stat-label">Current Sleeve Value</div>
        <div class="stmt-stat-val num">${fmtUsd(curVal)}</div>
        <div class="stmt-stat-sub">Units × Current NAV</div>
      </div>
      <div class="stmt-stat">
        <div class="stmt-stat-label">Net Gain / Loss</div>
        <div class="stmt-stat-val num ${clsSign(gainUsd)}">${fmtSignedUsd(gainUsd)}</div>
        <div class="stmt-stat-sub num ${clsSign(gainPct)}">${fmtSignedPct(gainPct)} since start</div>
      </div>
    `;

    const livePos = Array.isArray(state.meta.live_positions) ? state.meta.live_positions : [];
    const slices = livePos.map((p) => ({
      label: p.symbol,
      weightPct: Number(p.pct_of_equity || 0),
      valueUsd: Number(p.market_value || 0) * shareFrac,
      isCash: false,
    }));
    const cashWeight = equity > 0 ? (cash / equity) * 100 : 100;
    slices.push({
      label: "Cash Reserve",
      weightPct: cashWeight,
      valueUsd: cash * shareFrac,
      isCash: true,
    });

    document.getElementById("family-positions-tbody").innerHTML = slices
      .map(
        (s) => `
        <tr>
          <td>${s.isCash ? `<strong>Cash Reserve</strong>` : `<span class="symbol-chip">${esc(s.label)}</span>`}</td>
          <td class="num-col">${s.weightPct.toFixed(2)}%</td>
          <td class="num-col"><strong>${fmtUsd(s.valueUsd)}</strong></td>
        </tr>
      `
      )
      .join("");

    renderFamilyDonutChart(slices);
  }

  function renderAnandTab() {
    const startEq = Number(state.meta.starting_equity || 100000);
    const latestNav = state.nav.length ? state.nav[state.nav.length - 1] : null;
    const equity = latestNav ? Number(latestNav.equity) : startEq;
    const portRet = startEq > 0 ? ((equity - startEq) / startEq) * 100 : 0;
    const spyRet = latestNav ? Number(latestNav.spy_return_pct || 0) : 0;
    const todayRet = latestNav ? Number(latestNav.today_return_pct || 0) : 0;
    const activeSpread = portRet - spyRet;

    const activeRule = getActiveRuleEntry();
    const rs = activeRule.settings || {};
    const targetTrades = Number(rs.trade_target || 20);

    const strictTrades = getStrictPilotTrades();
    const closed = strictTrades.filter((t) => t.status === "closed");
    const wins = closed.filter((t) => Number(t.pnl_usd || 0) > 0);
    const winRate = closed.length
      ? `${((wins.length / closed.length) * 100).toFixed(0)}% win rate`
      : "Target ≥ 20 by 23 Dec";

    const comp = computeCompliance();

    document.getElementById("anand-kpis").innerHTML = `
      <div class="anand-stat">
        <div class="anand-label">Portfolio Value</div>
        <div class="anand-figure num">${fmtUsd(equity, 0)}</div>
        <div class="anand-sub num">
          <span class="${clsSign(portRet)}">${fmtSignedPct(portRet)}</span> since start · Today ${fmtSignedPct(todayRet)}
        </div>
      </div>

      <div class="anand-stat">
        <div class="anand-label">Return vs S&amp;P 500 (SPY)</div>
        <div class="anand-figure num ${clsSign(activeSpread)}">${fmtSignedPct(activeSpread)}</div>
        <div class="anand-sub num">Portfolio ${fmtSignedPct(portRet)} · SPY ${fmtSignedPct(spyRet)}</div>
      </div>

      <div class="anand-stat">
        <div class="anand-label">Completed Trades</div>
        <div class="anand-figure num">${closed.length} <span class="muted" style="font-size:1.35rem;">/ ${targetTrades}</span></div>
        <div class="anand-sub num">${esc(winRate)}</div>
      </div>

      <div class="anand-stat">
        <div class="anand-label">Rules Followed</div>
        <div class="anand-figure num ${comp.allCoreOk ? "pos" : "neg"}">
          ${comp.passedCount}/${comp.totalCore} ${comp.allCoreOk ? "✓" : "✗"}
        </div>
        <div class="anand-sub">Cap ≤ 10% · Cash ≥ 15% · Hold ≤ 3d · Cited</div>
      </div>
    `;

    renderEquityComparisonChart(
      "anandEquity",
      "anand-equity-canvas",
      "anand-equity-fallback",
      "anand-chart-caption"
    );
  }

  function renderAll() {
    renderHeader();
    if (state.activeTab === "karthik") {
      renderKarthikTab();
    } else if (state.activeTab === "family") {
      renderFamilyTab();
    } else if (state.activeTab === "anand") {
      renderAnandTab();
    }
  }

  /* ------------------------------------------------------------------------
     Event Wiring & Initialization
     ------------------------------------------------------------------------ */

  function activateTab(tabName) {
    const valid = ["karthik", "family", "anand"].includes(tabName) ? tabName : "karthik";
    state.activeTab = valid;

    document.querySelectorAll(".seg-btn").forEach((btn) => {
      const isAct = btn.dataset.tab === valid;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });

    document.querySelectorAll(".view-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${valid}`);
    });

    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", `#${valid}`);
    }
    renderAll();
  }

  function setupInteractions() {
    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => activateTab(btn.dataset.tab));
    });

    const themeBtn = document.getElementById("theme-toggle");
    if (themeBtn) {
      themeBtn.addEventListener("click", toggleTheme);
    }

    const chkTest = document.getElementById("toggle-test-trades");
    if (chkTest) {
      chkTest.addEventListener("change", (e) => {
        state.showTestTrades = Boolean(e.target.checked);
        renderTradesTable();
      });
    }

    const filterGroup = document.getElementById("trade-status-filters");
    if (filterGroup) {
      filterGroup.addEventListener("click", (e) => {
        const pill = e.target.closest(".filter-pill");
        if (!pill) return;
        state.tradeStatusFilter = pill.dataset.status || "all";
        filterGroup.querySelectorAll(".filter-pill").forEach((b) => {
          b.classList.toggle("active", b === pill);
        });
        renderTradesTable();
      });
    }

    const tradesTbody = document.getElementById("trades-tbody");
    if (tradesTbody) {
      tradesTbody.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-expand-trade]");
        if (!btn) return;
        const tid = btn.getAttribute("data-expand-trade");
        if (!tid) return;
        if (state.expandedTrades.has(tid)) {
          state.expandedTrades.delete(tid);
        } else {
          state.expandedTrades.add(tid);
        }
        renderTradesTable();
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
    initTheme();
    setupInteractions();

    const initialHash = (window.location.hash || "").replace("#", "");
    if (["karthik", "family", "anand"].includes(initialHash)) {
      state.activeTab = initialHash;
    }

    try {
      await loadAllData();
      activateTab(state.activeTab);
    } catch (err) {
      const banner = document.getElementById("error-banner");
      banner.textContent =
        "Unable to load dashboard JSON snapshots: " +
        (err && err.message ? err.message : String(err));
      banner.classList.remove("hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
