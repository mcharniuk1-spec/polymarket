"use strict";

const $ = (id) => document.getElementById(id);
const list = (value) => Array.isArray(value) ? value : [];
const numeric = (value) => typeof value === "number" && Number.isFinite(value);
const moneyFormat = new Intl.NumberFormat(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 2 });
const countFormat = new Intl.NumberFormat();
const numberFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 });
const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const hourFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC" });
const pages = {
  "/betting": ["portfolio", "Paper Portfolio", "Compare research forecasts and venue quotes, and track the virtual bankroll and simulated positions."],
  "/betting/slots": ["slots", "Time slots", "Compare hourly batches by review volume, approvals, and simulated activity."],
  "/betting/knowledge": ["knowledge", "Evidence graph", "Follow the recorded links among contracts, evidence, and estimated factors."],
};
const route = pages[location.pathname.replace(/\/$/, "")] || pages["/betting"];
const state = { payload: null, pending: false, decision: "", decisionFilter: "", slot: "", graphType: "", graphNode: "", trend: "", zoom: 1, nodes: [], edges: [], hits: [] };
const replayState = { payload: null, pending: false, expanded: new Set() };

function element(tag, klass = "", value = "") {
  const node = document.createElement(tag);
  if (klass) node.className = klass;
  if (value !== "" && value != null) node.textContent = value;
  return node;
}

function readDate(value) {
  if (typeof value !== "string" || !value) return null;
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? null : date;
}

function stamp(value, format = dateFormat) {
  const date = readDate(value);
  return date ? format.format(date) + " UTC" : "—";
}

function label(value) {
  return typeof value === "string" && value ? value.replaceAll("_", " ") : "—";
}

function portfolioSourceName(value) {
  switch (value) {
    case "Zeta": return "Paper Portfolio";
    case "Zeta evidence and snapshot": return "Paper portfolio evidence and snapshot";
    case "Zeta dashboard": return "Paper Portfolio dashboard";
    default: return value;
  }
}

function count(value) {
  return numeric(value) ? countFormat.format(value) : "—";
}

function money(value) {
  return numeric(value) ? moneyFormat.format(value) : "—";
}

function number(value, suffix = "") {
  return numeric(value) ? numberFormat.format(value) + suffix : "—";
}

function percentage(value, suffix = "%") {
  return numeric(value) ? number(value * 100, suffix) : "—";
}

function combined(values) {
  return values.filter((value) => value != null && value !== "" && value !== "—").join(" · ");
}

function textLine(parent, content, klass = "caption") {
  if (typeof content === "string" && content) parent.append(element("p", klass, content));
}

function link(title, target) {
  if (!target) return element("span", "", title || "Source");
  try {
    const url = new URL(target, location.origin);
    const sameOrigin = url.origin === location.origin;
    const isCatalog = url.pathname === "/api/research" && url.search === "?view=zeta-universe";
    if ((sameOrigin && (isCatalog || ["/betting", "/betting/slots", "/betting/knowledge", "/research", "/research/reports"].includes(url.pathname))) ||
        (url.origin !== location.origin && url.protocol === "https:" && !url.username && !url.password)) {
      const anchor = element("a", "text-link", title || "Source");
      anchor.href = url.href;
      if (url.origin !== location.origin) {
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
      }
      return anchor;
    }
  } catch {
    // Invalid source links remain plain labels.
  }
  return element("span", "", title || "Source");
}

function empty(target, message) {
  $(target).replaceChildren(element("p", "empty", message));
}

function metrics(id, entries, cards = false) {
  const target = $(id);
  const wrapper = cards ? target : element("dl", "inline-metrics");
  wrapper.replaceChildren();
  for (const [title, value, emphasis] of entries) {
    const block = element(cards ? "article" : "div", cards ? "metric" + (emphasis ? " focus" : "") : "");
    block.append(element(cards ? "span" : "dt", "", title), element(cards ? "strong" : "dd", "", value));
    wrapper.append(block);
  }
  if (!cards) target.replaceChildren(wrapper);
}

function tone(value) {
  if (["ready", "approved", "settled", "opened", "passed", "qualified", "win", "won", "complete"].includes(value)) return "good";
  if (["rejected", "error", "blocked", "failed", "loss", "lost", "unavailable"].includes(value)) return "bad";
  return "warn";
}

function stateCell(value) {
  return element("span", tone(value), label(value));
}

function table(id, heads, rows, message, max = 18) {
  if (!rows.length) {
    empty(id, message);
    return;
  }
  const scroller = element("div", "table-wrap");
  scroller.tabIndex = 0;
  scroller.setAttribute("role", "region");
  const heading = $(id).closest("section[aria-labelledby]")?.getAttribute("aria-labelledby");
  if (heading) scroller.setAttribute("aria-labelledby", heading);
  else scroller.setAttribute("aria-label", heads[0] + " records");
  const grid = element("table");
  const thead = element("thead");
  const labels = element("tr");
  for (const title of heads) {
    const th = element("th", "", title);
    th.scope = "col";
    labels.append(th);
  }
  thead.append(labels);
  const tbody = element("tbody");
  function addRows(first, last) {
    for (const record of rows.slice(first, last)) {
      const tr = element("tr");
      for (const value of record) {
        const td = element("td");
        td.append(value instanceof Node ? value : document.createTextNode(value == null || value === "" ? "—" : value));
        tr.append(td);
      }
      tbody.append(tr);
    }
  }
  addRows(0, max);
  grid.append(thead, tbody);
  scroller.append(grid);
  $(id).replaceChildren(scroller);
  if (rows.length > max) {
    const show = button("Show all " + count(rows.length), () => {
      addRows(max, rows.length);
      show.remove();
      scroller.focus();
    });
    $(id).append(show);
  }
}

function button(text, action, klass = "button") {
  const control = element("button", klass, text);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function picker(id, title, options, value, onChange) {
  const container = $(id);
  if (!options.length) {
    container.replaceChildren();
    return;
  }
  const select = element("select");
  select.setAttribute("aria-label", title);
  for (const option of options) {
    const entry = element("option", "", option.title);
    entry.value = option.value;
    select.append(entry);
  }
  select.value = value;
  select.addEventListener("change", () => onChange(select.value));
  container.replaceChildren(select);
}

function referenceList(rows) {
  const refs = list(rows).slice(0, 15);
  if (!refs.length) return null;
  const view = element("ul", "factor-list");
  for (const row of refs) {
    const item = element("li");
    if (typeof row === "string") {
      item.textContent = row;
    } else {
      item.append(link(portfolioSourceName(row.label || row.title || row.source) || "Source", row.url));
      textLine(item, combined([portfolioSourceName(row.source), row.kind ? label(row.kind) : "", row.observed_at ? stamp(row.observed_at) : row.published_at ? stamp(row.published_at) : ""]));
    }
    view.append(item);
  }
  return view;
}

function renderBatch(payload) {
  const coverage = payload.coverage || {};
  const target = coverage.target ?? payload.policy?.coverage_target;
  const rate = coverage.approved_rate;
  const capacity = coverage.max_new_positions_by_global_caps;
  const capRate = numeric(capacity) && coverage.analyzed > 0 ? capacity / coverage.analyzed : null;
  $("batch-date").textContent = combined([payload.slot_id ? "Batch " + payload.slot_id : "", payload.as_of ? stamp(payload.as_of) : ""]);
  metrics("batch-metrics", [
    ["Reviewed", count(coverage.analyzed ?? coverage.reviewed)], ["Eligible", count(coverage.eligible)],
    ["Approved", count(coverage.approved)], ["Approval rate", percentage(rate)], ["Rate target", percentage(target)],
    ["Approvals required", count(coverage.required_approvals)], ["Approval shortfall", count(coverage.approval_shortfall)],
    ["Capacity before screening", count(capacity)],
  ]);
  const gates = $("gate-list");
  gates.replaceChildren();
  if (numeric(rate)) {
    const track = element("div", "progress");
    const fill = element("span");
    fill.style.width = Math.min(1, Math.max(0, rate)) * 100 + "%";
    track.append(fill);
    track.setAttribute("role", "img");
    track.setAttribute("aria-label", "Actual approval rate " + percentage(rate) + ", target " + percentage(target));
    gates.append(track);
  }
  const entries = list(coverage.gates);
  const reasons = Object.entries(coverage.reason_counts || {}).filter(([, value]) => numeric(value) && value > 0).sort((a, b) => b[1] - a[1]);
  if (typeof coverage.meets_target === "boolean") {
    const targetLine = element("p", coverage.meets_target ? "good" : "warn", coverage.meets_target ? "Approval rate met the batch target." : "Approval rate fell short of the batch target.");
    gates.append(targetLine);
  }
  if (entries.length || reasons.length) {
    const checklist = element("ul", "gates");
    const rows = entries.length ? entries.slice(0, 12) : reasons.slice(0, 12).map(([name, value]) => ({ name: label(name), count: value }));
    for (const row of rows) {
      const item = element("li");
      item.append(element("strong", "", row.name || row.label || row.gate), element("span", "numeric", numeric(row.count) ? count(row.count) : label(row.status)));
      textLine(item, row.detail);
      checklist.append(item);
    }
    gates.append(checklist);
    if (!entries.length) textLine(gates, "A contract can fail more than one check.");
  } else if (!numeric(rate)) {
    gates.append(element("p", "empty", "Batch screening evidence is unavailable."));
  }
  if (numeric(coverage.approval_upper_bound) && numeric(coverage.required_approvals) && coverage.approval_upper_bound < coverage.required_approvals) {
    textLine(gates, "Eligibility and risk caps set an approval ceiling of " + count(coverage.approval_upper_bound) +
      ". The batch target required " + count(coverage.required_approvals) + ".");
  }
  if (numeric(capRate) && numeric(target) && capRate < target) {
    textLine(gates, "Even if every reviewed contract were eligible, the reserve, exposure, and daily stake limits allowed at most " +
      count(capacity) + " new positions, or " + percentage(capRate) + " of reviewed contracts.");
  }
  const policy = payload.policy || {};
  metrics("policy-limits", [
    ["Independent evidence sources", count(policy.min_evidence_sources)], ["Minimum net edge", percentage(policy.minimum_edge, " pp")],
    ["Maximum spread", percentage(policy.maximum_spread, " pp")], ["Quote age limit", number(policy.quote_max_age_hours, " hours")],
    ["Daily stake cap", money(policy.daily_cap)], ["Open exposure cap", money(policy.open_cap)], ["Cash reserve", money(policy.reserve)],
    ["Category cap", money(policy.category_cap)], ["Event cap", money(policy.event_cap)],
  ].filter(([, value]) => value !== "—"));
  textLine($("policy-limits"), policy.entry_method);
  textLine($("policy-limits"), policy.payout_method);
}

function curve(id, rows, { title = "Paper equity history", format = money, missing = "Portfolio history needs two recorded balances." } = {}) {
  const points = list(rows).map((row) => ({
    time: readDate(row.ts || row.as_of || row.observed_at || row.settled_at || row.date),
    value: row.marked_equity ?? row.equity ?? row.balance ?? row.value,
  })).filter((row) => row.time && numeric(row.value)).sort((a, b) => a.time - b.time);
  if (points.length < 2) {
    empty(id, missing);
    return;
  }
  const chart = element("figure", "chart");
  const canvas = element("canvas");
  const detail = combined([stamp(points[0].time.toISOString()), format(points[0].value), stamp(points.at(-1).time.toISOString()), format(points.at(-1).value)]);
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", title + ". " + detail);
  chart.append(canvas, element("figcaption", "caption", detail));
  $(id).replaceChildren(chart);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  const draw = canvas.getContext("2d");
  if (!draw) return;
  draw.scale(scale, scale);
  const low = Math.min(...points.map((row) => row.value));
  const high = Math.max(...points.map((row) => row.value));
  const range = high - low || 1;
  const period = points.at(-1).time - points[0].time || 1;
  draw.strokeStyle = "#52635a";
  draw.beginPath();
  draw.moveTo(6, height - 8);
  draw.lineTo(width - 6, height - 8);
  draw.stroke();
  draw.strokeStyle = "#c9ec89";
  draw.lineWidth = 2;
  draw.beginPath();
  points.forEach((point, index) => {
    const x = 6 + (width - 12) * (point.time - points[0].time) / period;
    const y = height - 8 - (height - 16) * (point.value - low) / range;
    if (index) draw.lineTo(x, y);
    else draw.moveTo(x, y);
  });
  draw.stroke();
}

function renderPortfolio(payload) {
  const portfolio = payload.portfolio || {};
  const policy = payload.policy || {};
  const performance = payload.performance || {};
  const settled = performance.settled;
  const ledger = [portfolio.positions, payload.positions, portfolio.open_positions, payload.new_positions].find(Array.isArray) || [];
  const hasPublicLedger = Array.isArray(payload.positions);
  metrics("portfolio-summary", [
    ["Paper equity at cost", money(portfolio.marked_equity), true],
    ["Cash balance", money(portfolio.cash)],
    ["Cash reserve", money(policy.reserve)],
    ["Cash above reserve", money(portfolio.available_cash)],
    ["Open exposure", money(portfolio.open_exposure)],
    ["Starting bankroll", money(policy.starting_bankroll)],
    ["Stake per position", money(policy.stake)],
  ], true);
  metrics("performance-metrics", [
    ["Positions opened", count(performance.total_positions ?? (settled === 0 && portfolio.open_positions === 0 ? 0 : null))],
    ["Settled", count(settled)], ["Wins", count(performance.wins)], ["Losses", count(performance.losses)], ["Voids", count(performance.voids)],
    ["Win rate", percentage(performance.win_rate)], ["Settled ROI", percentage(performance.settled_roi)],
    ["Total staked", money(performance.total_staked)], ["Settled stakes", money(performance.settled_stake)],
    ["Settlement payouts", money(performance.settled_payout)], ["Realized P&L", money(performance.realized_pnl ?? portfolio.realized_pnl)],
  ]);
  $("performance-note").textContent = settled === 0 ? "Win rate and settled ROI need completed positions." :
    numeric(settled) ? "Win rate uses wins and losses. Settled ROI is realized P&L divided by stakes in settled positions." : "";
  curve("portfolio-chart", portfolio.history || performance.equity_history || payload.runs, {
    title: "Paper equity at cost over time", missing: "The equity chart needs two published balance observations.",
  });
  renderBatch(payload);
  $("position-summary").textContent = combined([
    numeric(portfolio.open_positions) ? count(portfolio.open_positions) + (portfolio.open_positions === 1 ? " open position" : " open positions") : "",
    hasPublicLedger ? "Up to 200 most recently opened positions" : ledger.length ? "Positions in the published snapshot" : "",
  ]);
  table("positions-table", ["Market", "Status", "Side", "Entry price", "Stake", "Opened (UTC)"], ledger.map((row) => [
    link(row.title || row.key, row.url), stateCell(row.status || "opened"), row.side, percentage(row.entry_price), money(row.stake), stamp(row.opened_at || row.entry_at),
  ]), "No simulated positions are available in this snapshot.");
  const latestSettlements = list(payload.settlements || portfolio.settlements);
  const settlements = new Map(ledger.filter((row) => row.settled_at).map((row) => [row.position_id || row.id || decisionKey(row), row]));
  for (const row of latestSettlements) settlements.set(row.position_id || row.id || decisionKey(row), row);
  $("settlements-scope").textContent = hasPublicLedger ? "Includes the latest batch and settlements visible in the recent position history." : "Latest batch settlements.";
  table("settlements-table", ["Market", "Outcome", "Payout", "Realized P&L", "Settled (UTC)", "Result source"],
    [...settlements.values()].sort((a, b) => String(b.settled_at ?? b.resolved_at).localeCompare(String(a.settled_at ?? a.resolved_at))).map((row) => [
      link(row.title || row.key, row.url), row.result || row.resolved_outcome || row.outcome || row.status, money(row.payout),
      money(row.realized_pnl ?? row.pnl ?? row.net_pnl), stamp(row.settled_at || row.resolved_at),
      row.settlement_url ? link("Official result ↗", row.settlement_url) : "",
    ]), "No settlements are available in the published history.");
  renderDecisions(payload);
  renderBenchmarks(payload.benchmarks);
  renderAudit(payload.audit, payload.sources);
}

function replayModel(model) {
  return typeof model === "string" ? model : model?.name || model?.label || model?.id;
}

function replaySourceCounts(sources) {
  if (Array.isArray(sources)) {
    return combined(sources.map((source) => typeof source === "string" ? source : combined([
      source.name || source.source, count(source.count ?? source.markets ?? source.reviewed),
    ])));
  }
  if (sources && typeof sources === "object") {
    return combined(Object.entries(sources).map(([name, value]) => combined([name, count(value?.count ?? value?.markets ?? value)])));
  }
  return numeric(sources) ? count(sources) : "";
}

function replayMarkBasis(basis) {
  const mode = typeof basis === "string" ? basis.toLowerCase() : "";
  if (mode === "bid" || mode === "same_side_bid" || mode === "executable_bid" || mode.endsWith("_bid")) return "Same-side bid";
  if (mode === "cost_no_current_mark") return "Unmarked · carried at cost";
  if (mode === "unmarked" || !mode) return "Unmarked";
  return "Indicative · " + label(mode.replace(/^indicative_/, ""));
}

function replayOpenGroup(row) {
  if (!numeric(row.mark_price)) return "unmarked";
  if (["better", "worse", "flat", "unmarked"].includes(row.mark_status)) return row.mark_status;
  const movement = numeric(row.market_value) && numeric(row.stake) ? row.market_value - row.stake :
    row.mark_change_pp ?? (numeric(row.entry_price) ? (row.mark_price - row.entry_price) * 100 : null);
  if (!numeric(movement)) return "unmarked";
  if (Math.abs(movement) < 1e-8) return "flat";
  return movement > 0 ? "better" : "worse";
}

function replayOpenPositions(positions, summary) {
  const root = $("replay-open-groups");
  root.replaceChildren();
  const headings = {
    better: "Quote above entry", worse: "Quote below entry", flat: "Quote at entry", unmarked: "Unmarked",
  };
  const groups = { better: [], worse: [], flat: [], unmarked: [] };
  for (const row of positions) groups[replayOpenGroup(row)].push(row);
  metrics("replay-open-summary", [
    ["Open positions", count(summary.open ?? positions.length)],
    ["Marked at bid", count(summary.marked_at_bid)], ["Indicative marks", count(summary.marked_indicative)],
    ...Object.entries(headings).map(([key, title]) => [title, count(summary[key] ?? groups[key].length)]),
  ]);
  if (!positions.length) {
    root.append(element("p", "empty", "No open positions are listed in this replay report."));
    return;
  }
  for (const [key, title] of Object.entries(headings)) {
    const rows = groups[key];
    if (!rows.length) continue;
    const disclosure = element("details", "reveal");
    const details = element("div");
    details.id = "replay-mark-" + key;
    disclosure.open = replayState.expanded.has(key);
    disclosure.addEventListener("toggle", () => {
      if (disclosure.open) replayState.expanded.add(key);
      else replayState.expanded.delete(key);
    });
    disclosure.append(element("summary", "", title + " (" + count(rows.length) + ")"), details);
    root.append(disclosure);
    table(details.id, ["Market", "Venue", "Side", "Stake", "Model probability", "Entry price", "Entered (UTC)", "Entry quote (UTC)", "Latest same-side quote", "Mark basis", "Mark quote (UTC)", "Change", "Marked value"], rows.map((row) => [
      link(row.title || row.key, row.url), row.source, row.side, money(row.stake), percentage(row.side_probability ?? (numeric(row.probability) ? (row.side === "no" ? 1 - row.probability : row.probability) : null)), percentage(row.entry_price),
      stamp(row.opened_at), stamp(row.quote_at), percentage(row.mark_price), replayMarkBasis(row.mark_basis), stamp(row.mark_at),
      numeric(row.mark_price) ? number(row.mark_change_pp ?? (numeric(row.entry_price) ? 100 * (row.mark_price - row.entry_price) : null), " pp") : "—",
      money(row.market_value),
    ]), "No positions in this group.", 12);
  }
}

function renderReplay(report) {
  const summary = report.summary || {};
  const status = label(report.status);
  $("replay-status").textContent = combined(["Replay " + status, report.as_of ? stamp(report.as_of) : ""]);
  $("replay-report").hidden = false;
  const positions = list(report.positions);
  const rounds = [...list(report.rounds)].sort((a, b) => readDate(a.as_of) - readDate(b.as_of));
  const placed = summary.placed ?? report.positions_total;
  const markedOpen = summary.marked_open_value ??
    (numeric(summary.marked_equity) && numeric(summary.cash) ? summary.marked_equity - summary.cash : null);
  const staked = summary.staked ?? summary.total_staked ??
    (numeric(placed) && placed === positions.length && positions.every((row) => numeric(row.stake))
      ? positions.reduce((total, row) => total + row.stake, 0) : null);
  metrics("replay-balances", [
    ["Starting bankroll", money(summary.starting_cash)], ["Cash balance", money(summary.cash)], ["Total staked", money(staked)],
    ["Open positions at cost", money(summary.open_cost)], ["Marked open value", money(markedOpen)], ["Equity at cost", money(summary.cost_equity)],
    ["Marked equity", money(summary.marked_equity), true], ["Realized P&L", money(summary.realized_pnl)],
  ], true);
  const historical = rounds.filter((row) => String(row.kind).startsWith("historical") && numeric(row.target_count));
  const quotas = [...new Set(historical.map((row) => row.target_count))];
  metrics("replay-targets", [
    ["Rounds", count(summary.round_count ?? rounds.length)], ["Funded rounds", count(summary.funded_rounds)],
    ["Review attempts", count(summary.reviewed)], ["Distinct contracts", count(summary.unique_reviewed)], ["Forecasts", count(summary.forecasted)],
    ["Target rate", percentage(summary.target)], ["Historical quota per round", quotas.length === 1 ? count(quotas[0]) : ""],
    ["Position goal", count(summary.position_goal)], ["Total entry quota", count(summary.total_quota)], ["Positions placed", count(placed)],
    ["Entries with zero or negative edge", count(summary.nonpositive_edge ?? summary.nonpositive_edge_placements)],
    ["Settled", count(summary.settled)], ["Wins", count(summary.won)], ["Losses", count(summary.lost)], ["Voids", count(summary.void)],
    ["Settlement payouts", money(summary.payout ?? summary.settled_payout)],
  ].filter(([, value]) => value && value !== "—"));
  const listed = numeric(report.positions_total) && report.positions_total > positions.length
    ? "Displaying " + count(positions.length) + " of " + count(report.positions_total) + " positions published in summary totals." : "";
  $("replay-balance-note").textContent = combined([
    listed, summary.unmarked > 0 ? "Unmarked positions are carried at cost in marked equity." : "",
    ...list(report.limitations).filter((value) => typeof value === "string"),
  ]);
  const model = report.model || {};
  metrics("replay-model", [
    ["Model status", model.status ? label(model.status) : "—"],
    ["Matched events", count(model.comparison?.n)], ["Minimum matched events", count(model.minimum_paired)],
    ["Model Brier score", number(model.experimental?.brier_score)], ["Venue Brier score", number(model.venue?.brier_score)],
    ["Relative Brier improvement", percentage(model.comparison?.brier_skill)],
    ["Required Brier improvement", percentage(model.comparison?.minimum_brier_skill)], ["Events used in training", count(model.trained)],
  ]);
  const horizonLabels = { through_24h: "Through 24 hours", "24_to_48h": "24–48 hours", "2_to_7d": "2–7 days", over_7d: "Over 7 days" };
  table("replay-horizons", ["Horizon at entry", "Opened", "Still open", "Settled", "Wins", "Settled P&L", "Settled ROI"],
    Object.entries(report.horizons || {}).map(([key, row]) => [
      horizonLabels[key] || label(key), count(row.total_positions), count(row.open), count(row.settled), count(row.wins),
      money(numeric(row.realized_pnl_cents) ? row.realized_pnl_cents / 100 : null), percentage(row.settled_roi),
    ]), "No horizon statistics have been published.");
  const form = replayModel(report.model);
  table("replay-rounds", ["Round (UTC)", "Data basis", "Reviewed", "Forecasted", "Quota", "Placed", "Settled", "Available headlines", "Training sample", "Model", "Sources", "Cash", "Open cost", "Marked equity"], rounds.map((row) => [
    stamp(row.as_of), label(row.kind), count(row.reviewed), count(row.forecasted), count(row.target_count), count(row.placed), count(row.settled),
    count(row.available_news), count(row.trained), label(replayModel(row.model) || form),
    replaySourceCounts(row.sources ?? row.venue_counts ?? row.source_counts ?? row.market_sources),
    money(row.cash), money(row.open_cost), money(row.marked_equity),
  ]), "No replay rounds have been published.", 12);
  const sourcesNode = $("replay-sources");
  sourcesNode.replaceChildren();
  const references = referenceList(report.sources);
  if (references) sourcesNode.append(references);
  if (typeof report.model?.method === "string") textLine(sourcesNode, report.model.method);
  replayOpenPositions(positions.filter((row) => row.status === "open"), summary);
  const settled = positions.filter((row) => ["won", "lost", "void", "settled", "resolved"].includes(row.status));
  table("replay-settlements", ["Market", "Venue", "Side", "Result", "Stake", "Entry price", "Payout", "Realized P&L", "Resolved (UTC)", "Outcome source"], settled.map((row) => [
    link(row.title || row.key, row.url), row.source, row.side, stateCell(row.status), money(row.stake), percentage(row.entry_price),
    money(row.payout), money(row.realized_pnl), stamp(row.resolved_at ?? row.settled_at),
    row.evidence_url ? link("Official outcome ↗", row.evidence_url) : "",
  ]), "No settled positions are listed in this replay report.", 12);
}

async function refreshReplay(force = false) {
  if (route[0] !== "portfolio" || replayState.pending || (!force && document.hidden)) return;
  replayState.pending = true;
  try {
    const response = await fetch("/api/research?view=paper-replay", { cache: "no-store", signal: AbortSignal.timeout(18000) });
    if (!response.ok) throw new Error("Replay report unavailable");
    const body = await response.json();
    const report = body?.report ?? body;
    if (!report || report.virtual_only !== true || !report.summary) throw new Error("Replay report unavailable");
    renderReplay(report);
    replayState.payload = report;
  } catch {
    $("replay-status").textContent = replayState.payload
      ? "Replay refresh unavailable. Showing the report from " + stamp(replayState.payload.as_of) + "."
      : "The historical replay report is currently unavailable.";
  } finally {
    replayState.pending = false;
  }
}

function decisionKey(row) {
  return [row.source, row.key].join("/");
}

function decisionBasis(row) {
  if (row.review?.status === "validated") return "Qualified model";
  if (row.review?.model === "venue_quote" || row.review?.confidence === "venue_baseline") return "Venue baseline";
  return "Reported probability";
}

function venueReference(row) {
  if (row.venue_reference) return row.venue_reference;
  const observed = list(row.factors).find((factor) => factor.type === "venue_quote" && numeric(factor.value));
  if (observed) return { probability: observed.value, observed_at: row.quote_at, source: row.source };
  if (decisionBasis(row) === "Venue baseline") return { probability: row.probability, observed_at: row.quote_at, source: row.source };
  return {};
}

function forecastTime(forecast) {
  return forecast?.forecast_at || forecast?.as_of || forecast?.observed_at;
}

function forecastCell(probability, metadata) {
  const cell = element("span", "forecast-cell", percentage(probability));
  if (metadata) cell.append(element("small", "", metadata));
  return cell;
}

function showForecastComparison(card, row) {
  const independent = row.independent_forecast;
  const venue = venueReference(row);
  const observed = venue.observed_at ? stamp(venue.observed_at) : "";
  const generated = forecastTime(independent) ? stamp(forecastTime(independent)) : "";
  const compared = element("section", "ref-comparison");
  compared.append(element("h4", "", "Yes probability"));
  const keys = element("dl", "forecast-key");
  for (const [title, probability, detail] of [
    ["Independent forecast", independent?.probability, combined([label(independent?.model), label(independent?.status), generated])],
    ["Venue reference", venue.probability, combined([venue.source, label(venue.method), observed])],
    ["Paper screening input", row.probability, decisionBasis(row)],
  ]) {
    const block = element("div");
    const description = element("dd");
    description.append(forecastCell(probability, detail));
    block.append(element("dt", "", title), description);
    keys.append(block);
  }
  compared.append(keys);
  if (independent) {
    textLine(compared, independent.method);
    if (independent.uses_news === true && numeric(independent.prior_probability) && numeric(independent.probability)) {
      const shift = (independent.probability - independent.prior_probability) * 100;
      textLine(compared, "Category prior " + percentage(independent.prior_probability) + " · Timed headline adjustment " +
        (shift > 0 ? "+" : "") + number(shift, " pp"));
    }
    textLine(compared, combined([
      numeric(independent.trained_count) ? count(independent.trained_count) + " historical category outcomes" : "",
      numeric(independent.evidence_count) ? count(independent.evidence_count) + (independent.uses_news ? " model evidence items" : " linked context items") : "",
    ]));
  } else {
    textLine(compared, "This published snapshot has no independent forecast for the contract.");
  }
  card.append(compared);
}

function showDecision(row, focus = false) {
  state.decision = row ? decisionKey(row) : "";
  const detail = $("decision-detail");
  detail.hidden = !row;
  detail.replaceChildren();
  if (!row) return;
  const card = element("article", "detail-card");
  const title = element("h3", "", row.title || row.key);
  title.tabIndex = -1;
  card.append(title);
  const reasonCodes = list(row.reason_codes);
  const reasons = (reasonCodes.length ? reasonCodes : [row.reason]).map(label).join(" · ");
  textLine(card, combined([label(row.status), label(row.action), reasons]), "");
  showForecastComparison(card, row);
  const values = element("dl", "inline-metrics");
  for (const [name, value] of [
    ["Side tested", row.side], ["Executable side ask", percentage(row.venue_quote)], ["Net edge", percentage(row.net_edge ?? row.edge, " pp")],
    ["Expected P&L", money(row.expected_pnl)], ["Limit price", percentage(row.limit_price)], ["Stake", money(row.stake)],
    ["Executable quote time", stamp(row.quote_at)], ["Screened at", stamp(row.reviewed_at ?? row.review?.reviewed_at)],
    ["Contract close", stamp(row.close_at)],
  ]) {
    if (!value || value === "—") continue;
    const cell = element("div");
    cell.append(element("dt", "", name), element("dd", "", value));
    values.append(cell);
  }
  if (values.childElementCount) card.append(values);
  const groups = list(row.risk_groups || row.group_keys);
  if (groups.length) textLine(card, "Risk groups · " + groups.map(label).join(" · "));
  const assessment = typeof row.review === "string" ? row.review : row.review?.conclusion || row.review?.summary || row.review?.reason;
  textLine(card, assessment, "");
  textLine(card, combined([row.review?.model ? "Model " + label(row.review.model) : "", label(row.review?.confidence),
    numeric(row.review?.independent_source_count) ? count(row.review.independent_source_count) + " independent sources" : ""]));
  const factors = list(row.factors);
  if (factors.length) {
    const estimates = element("ul", "factor-list");
    for (const factor of factors.slice(0, 20)) {
      const item = element("li");
      item.append(element("strong", "", factor.name || factor.factor || factor.asset || factor.label));
      textLine(item, combined([
        factor.status ? label(factor.status) : "", factor.direction ? label(factor.direction) : "",
        numeric(factor.value) ? (factor.unit === "probability" ? percentage(factor.value) : number(factor.value, factor.unit ? " " + factor.unit : "")) : "",
        numeric(factor.coefficient ?? factor.beta ?? factor.slope) ? "Coefficient " + number(factor.coefficient ?? factor.beta ?? factor.slope) : "",
        numeric(factor.correlation) ? "Correlation " + number(factor.correlation) : "",
        numeric(factor.model_weight) ? "Decision weight " + number(factor.model_weight) : "",
        factor.slope_unit || "", numeric(factor.n ?? factor.sample_size) ? "n = " + count(factor.n ?? factor.sample_size) : "",
      ]));
      if (factor.url) item.append(link("Factor source ↗", factor.url));
      estimates.append(item);
    }
    card.append(element("h3", "", "Estimated factors"), estimates);
  }
  const refs = referenceList(list(row.evidence).length ? row.evidence : row.news || row.review?.evidence);
  if (refs) card.append(element("h3", "", "Evidence"), refs);
  if (row.url) card.append(link("Open contract source ↗", row.url));
  detail.append(card);
  if (focus) title.focus();
}

function renderDecisions(payload) {
  const coverage = payload.forecast_coverage || {};
  const entries = [
    ["Contracts reviewed", coverage.reviewed], ["Independent forecasts", coverage.forecasted],
    ["With venue reference", coverage.with_market_quote], ["With timed news links", coverage.with_timed_news],
    ["With quantitative links", coverage.with_quant_relationship], ["Historical prior only", coverage.prior_only],
    ["Qualified for paper screening", coverage.qualified_for_execution], ["Paper entries approved", payload.coverage?.approved],
  ].filter(([, value]) => numeric(value)).map(([title, value]) => [title, count(value)]);
  if (numeric(coverage.reviewed) && entries.length) {
    metrics("forecast-coverage", entries);
    if (coverage.reviewed > 0 && numeric(coverage.forecasted)) {
      textLine($("forecast-coverage"), percentage(coverage.forecasted / coverage.reviewed) + " of reviewed contracts have independent forecasts.");
    }
  } else empty("forecast-coverage", "Independent forecast coverage is unavailable in this snapshot.");
  const all = list(payload.decisions);
  const statuses = [...new Set(all.map((row) => row.status).filter(Boolean))].sort();
  if (!statuses.includes(state.decisionFilter)) state.decisionFilter = "";
  picker("decision-controls", "Decision status", statuses.length ? [
    { title: "All decisions", value: "" }, ...statuses.map((status) => ({ title: label(status), value: status })),
  ] : [], state.decisionFilter, (status) => {
    state.decisionFilter = status;
    renderDecisions(payload);
    $("decision-controls").querySelector("select")?.focus({ preventScroll: true });
  });
  const rows = all.filter((row) => !state.decisionFilter || row.status === state.decisionFilter);
  table("decisions-table", ["Market", "Independent Yes forecast", "Venue Yes reference", "Paper decision", "Primary reason"], rows.map((row) => {
    const forecast = row.independent_forecast;
    const venue = venueReference(row);
    return [
      button(row.title || row.key || "Market", () => showDecision(row, true), "row-button"),
      forecastCell(forecast?.probability, forecastTime(forecast) ? stamp(forecastTime(forecast)) : forecast?.status ? label(forecast.status) : ""),
      forecastCell(venue.probability, venue.observed_at ? stamp(venue.observed_at) : ""),
      stateCell(row.status), label(row.reason || list(row.reason_codes)[0]),
    ];
  }), "No market decisions match this snapshot.");
  showDecision(rows.find((row) => decisionKey(row) === state.decision));
}

function scoreSummary(scores, name) {
  const brier = scores?.brier_score ?? scores?.brier;
  const logLoss = scores?.log_loss;
  return combined([
    numeric(brier) ? name + " Brier " + number(brier) : "",
    numeric(logLoss) ? name + " log loss " + number(logLoss) : "",
  ]);
}

function renderIndependentBenchmark(benchmark) {
  const { holdout, news_ablation: news, prospective } = benchmark || {};
  const weighted = holdout?.event_weighted;
  const matched = weighted?.venue_common;
  const weightedNews = news?.event_weighted;
  const matchedNews = weightedNews?.venue_common;
  const groups = [
    ["Historical holdout · equal event weight", weighted, weighted?.scored_count, weighted?.model, weighted?.uninformative, "Neutral 50%", holdout?.status],
    ["Historical holdout with venue quotes · equal event weight", matched, matched?.scored_count,
      matched?.model, matched?.venue, "Venue", holdout?.status],
    ["Historical test with and without news · equal event weight", weightedNews, news?.scored_count,
      weightedNews?.with_news, weightedNews?.prior_only, "Without news", news?.status],
    ["Historical news test with venue quotes · equal event weight", matchedNews, matchedNews?.scored_count,
      matchedNews?.model, matchedNews?.venue, "Venue", news?.status],
    ["Historical holdout · per contract", holdout, holdout?.scored_count, holdout?.model, holdout?.uninformative, "Neutral 50%"],
    ["Historical holdout with venue quotes · per contract", holdout?.venue_common, holdout?.venue_common?.scored_count,
      holdout?.venue_common?.model, holdout?.venue_common?.venue, "Venue", holdout?.status],
    ["Historical test with and without news · per contract", news, news?.scored_count, news?.with_news, news?.prior_only, "Without news"],
    ["Prospective outcomes", prospective, prospective?.scored_count, prospective?.forecast, prospective?.neutral, "Neutral 50%"],
    ["Prospective outcomes with venue quotes", prospective, prospective?.common_quote_count,
      prospective?.forecast_common, prospective?.venue, "Venue"],
  ].filter(([, row, sample]) => row && numeric(sample));
  table("independent-benchmark", ["Evaluation", "Status", "Sample", "Independent model", "Reference"], groups.map(([name, row, sample, model, reference, referenceLabel, status]) => [
    name, stateCell(status ?? row.status),
    combined([count(sample) + " contracts", numeric(row.events) ? count(row.events) + " event groups" : ""]),
    scoreSummary(model, "Model"), scoreSummary(reference, referenceLabel),
  ]), "Independent forecast evaluation is unavailable in this snapshot.");
  if (benchmark?.method) textLine($("independent-benchmark"), benchmark.method);
  if (weighted) textLine($("independent-benchmark"), "The primary historical score averages the scores of event groups equally. An event with many related contracts has the same weight as a smaller event.");
  if (holdout?.cutoff_at) textLine($("independent-benchmark"), "Historical holdout starts " + stamp(holdout.cutoff_at) + ".");
  if (numeric(news?.matched_holdout_contracts)) textLine($("independent-benchmark"), count(news.matched_holdout_contracts) +
    " holdout contracts linked to timed news. " + count(news.supported_holdout_count) + " had a supported news comparison.");
  if (numeric(prospective?.captured)) textLine($("independent-benchmark"), count(prospective.captured) + " prospective forecasts saved. " +
    count(prospective.awaiting_resolution) + " await official outcomes.");
  if (groups.length) textLine($("independent-benchmark"), "Lower Brier score and log loss are better.");
}

function renderBenchmarks(benchmarks = {}) {
  renderIndependentBenchmark(benchmarks.independent);
  const categories = [
    ["Resolved-market baseline", benchmarks.settlement],
    ["Equity next-session model", benchmarks.equity],
    ["News signal", benchmarks.news],
    ["Prospective paper evaluation", benchmarks.prospective],
    ["Estimated market factors", benchmarks.factors],
  ];
  const entries = categories.filter(([, row]) => row && Object.keys(row).length);
  table("benchmarks-table", ["Benchmark", "Status", "Sample", "Model measures", "Reference measures"], entries.map(([name, row]) => [
    name, stateCell(row.status),
    count(row.scored_contracts ?? row.settled_contracts ?? row.scored_count ?? row.holdout_count ?? row.eligible ?? row.series_count ?? (Array.isArray(row.rows) ? row.rows.length : null)),
    combined([numeric(row.brier_score ?? row.model?.brier_score ?? row.forecast?.brier) ? "Brier " + number(row.brier_score ?? row.model?.brier_score ?? row.forecast?.brier) : "",
      numeric(row.log_loss ?? row.model?.log_loss) ? "Log loss " + number(row.log_loss ?? row.model?.log_loss) : "",
      numeric(row.model_mae) ? "MAE " + number(row.model_mae, " pp") : "", row.method]),
    combined([numeric(row.venue?.brier_score ?? row.venue?.brier) ? "Venue Brier " + number(row.venue?.brier_score ?? row.venue?.brier) : "",
      numeric(row.venue?.log_loss) ? "Venue log loss " + number(row.venue.log_loss) : "",
      numeric(row.baseline_mae) ? "Baseline MAE " + number(row.baseline_mae, " pp") : ""]),
  ]), "No qualified research benchmark is available.");
  const training = benchmarks.training || {};
  const trainingMetrics = [
    ["Resolved training examples", count(training.examples)], ["Event groups", count(training.event_groups)],
    ["Yes outcomes", count(training.positive)], ["No outcomes", count(training.negative)],
    ["Holdout contracts", count(benchmarks.settlement?.holdout_count)],
  ].filter(([, value]) => value !== "—");
  if (trainingMetrics.length) {
    metrics("training-metrics", trainingMetrics);
    if (benchmarks.settlement?.cutoff_at) textLine($("training-metrics"), "Holdout starts " + stamp(benchmarks.settlement.cutoff_at));
  } else empty("training-metrics", "No training sample is published.");
  table("calibration-table", ["Forecast band", "Contracts", "Average forecast", "Observed Yes rate"], list(benchmarks.calibration).map((row) => [
    percentage(row.lower) + " to " + percentage(row.upper), count(row.count), percentage(row.mean_probability), percentage(row.observed_rate),
  ]), "Calibration results are unavailable.");
  const weights = Object.entries(benchmarks.parameters || {}).flatMap(([venue, model]) => [
    ["Price-only", list(model?.price_weights)], ["Price and timed news", list(model?.news_weights)],
  ].filter(([, values]) => values.some(numeric)).map(([method, values]) => [
    venue, method, number(values[0]), number(values[1]), number(values[2]), typeof model.improved === "boolean" ? (model.improved ? "Yes" : "No") : "—",
  ]));
  table("coefficient-table", ["Venue", "Model", "Intercept", "Venue logit ÷ 4 coefficient", "Log(1 + headline count) coefficient", "Holdout improved"], weights, "No fitted coefficient set is published.");
  if (weights.length) textLine($("coefficient-table"), "These coefficients adjust log odds.");
}

function sourceRows(id, rows, message) {
  table(id, ["Source", "Status", "Retrieved contracts", "Collected headlines", "Detail"], list(rows).map((source) => [
    source.name || source.source, stateCell(source.status), count(source.markets), count(source.articles), source.detail,
  ]), message);
}

function renderAuditTrend(trends) {
  const values = list(trends).filter((row) => row && (row.title || row.label) && Array.isArray(row.values));
  const options = values.map((row, index) => ({ value: String(index), title: row.title || row.label }));
  if (!options.some((row) => row.value === state.trend)) state.trend = options[0]?.value || "";
  const draw = () => {
    const row = values[Number(state.trend)];
    const unit = typeof row?.unit === "string" && row.unit ? " " + row.unit : "";
    curve("audit-trend", row?.values, {
      title: row?.title || row?.label || "Source trend",
      format: (value) => number(value, unit), missing: "A trend will appear when at least two observations are available.",
    });
    const details = $("audit-trend-reference");
    details.replaceChildren();
    textLine(details, row?.definition);
    if (row?.url) details.append(link(portfolioSourceName(row.source) || "Source ↗", row.url), document.createTextNode(" · "));
    else textLine(details, portfolioSourceName(row?.source));
    details.append(link("Country research reports ↗", "/research/reports"));
  };
  picker("audit-trend-picker", "Evidence trend", options, state.trend, (value) => {
    state.trend = value;
    draw();
  });
  draw();
}

function renderAudit(audit = {}, sources) {
  const news = audit.news || {};
  const countries = audit.countries || {};
  const listings = list(audit.instruments || audit.listings || audit.issuers);
  const people = list(audit.people?.rows || audit.people);
  const accounts = audit.public_accounts;
  const auditMetrics = [
    ["Indexed headlines", count(news.indexed ?? news.articles ?? news.volume)],
    ["New headlines this batch", count(news.live_articles)],
    ["Headlines eligible for linking", count(news.qualified_articles)],
    ["Headlines linked to contracts", count(news.matched_articles)],
    ["Contracts with linked headlines", count(news.matched_markets)],
    ["News sources in the index", count(news.sources ?? news.covered)],
    ["Configured news feeds", count(news.configured_sources ?? news.configured)],
    ["News feeds checked", count(news.feeds_attempted)],
    ["News feeds with results", count(news.current_sources)],
    ["Covered countries", count(countries.countries ?? countries.country_count)],
    ["People in public records", count(audit.people_count ?? audit.people?.count)],
  ].filter(([, value]) => value !== "—");
  if (auditMetrics.length) metrics("coverage-audit-metrics", auditMetrics);
  else empty("coverage-audit-metrics", "No evidence coverage counts have been published.");
  renderAuditTrend(audit.trends);
  sourceRows("audit-source-table", sources, "No source coverage is recorded.");

  const catalog = audit.catalog || {};
  const catalogDetails = $("audit-catalog");
  catalogDetails.replaceChildren();
  const providerRows = list(catalog.sources || catalog.providers);
  if (catalog.url) {
    const title = element("p");
    title.append(link("Browse latest public provider listings (JSON) ↗", catalog.url));
    catalogDetails.append(title);
    const total = catalog.count ?? (numeric(catalog.rows) ? catalog.rows : catalog.row_count);
    textLine(catalogDetails, combined([numeric(total) ? count(total) + " provider records" : "",
      catalog.as_of ? stamp(catalog.as_of) : "", label(catalog.status)]));
  }
  if (providerRows.length) {
    table("audit-provider-table", ["Public provider", "Status", "Published records", "Provider update", "Observed through"], providerRows.map((row) => [
      link(row.label || row.name || row.provider, row.url), stateCell(row.status), count(row.rows ?? row.count),
      stamp(row.upstream_updated_at), stamp(row.observed_through ?? row.checked_at),
    ]), "No public provider listing counts are available.");
  } else $("audit-provider-table").replaceChildren();
  table("audit-listings-table", ["Directory", "Latest securities", "Indexed securities", "ETFs", "Nasdaq securities", "Nasdaq excluding ETFs", "Known listing dates", "First observation", "Latest observation"], listings.map((row) => [
    link(row.source || row.exchange || row.name, row.url), count(row.securities ?? row.instruments ?? row.count), count(row.indexed_securities), count(row.etfs_identified ?? row.etfs),
    count(row.nasdaq_securities), count(row.nasdaq_non_etf), count(row.listing_date_coverage),
    stamp(row.first || row.start), stamp(row.last || row.end),
  ]), "No public listing coverage has been recorded.");
  if (listings.length) textLine($("audit-listings-table"), "Historical exchange directory records retained in the database.");
  table("audit-price-table", ["Price history source", "Securities with prices", "Classified equities", "Observations", "First observation", "Latest observation"], list(audit.price_coverage).map((row) => [
    link(row.source, row.url), count(row.securities), count(row.equities_classified), count(row.observations), stamp(row.first), stamp(row.last),
  ]), "No price history coverage is recorded.");
  const metricsRows = list(audit.country_metrics || countries.metrics || countries.rows);
  const countryTotals = [
    ["Countries covered", count(countries.countries)], ["Currency areas", count(countries.currency_areas)],
    ["Indicators covered", count(countries.indicators)], ["Indicators configured", count(countries.configured_indicators)],
    ["Country observations", count(countries.observations)],
  ].filter(([, value]) => value !== "—");
  if (countryTotals.length) metrics("audit-country-metrics", countryTotals);
  else $("audit-country-metrics").replaceChildren();
  if (metricsRows.length) {
    table("audit-country-table", ["Country", "Metric", "Value", "Period", "Source"], metricsRows.map((row) => [
      row.country_name || row.country || row.name, row.label || row.metric || row.indicator,
      numeric(row.value) ? number(row.value, row.unit ? " " + row.unit : "") : row.value,
      row.period || row.date, row.url ? link(row.source || "Source ↗", row.url) : row.source,
    ]), "No country metrics are in this snapshot.");
  } else {
    table("audit-country-table", ["Country or currency area", "Code", "Indicators covered"], list(audit.country_index).map((row) => [
      row.name, row.code, count(row.indicator_count),
    ]), "No country metrics are in this snapshot.");
  }
  table("audit-people-table", ["Person", "Record and role", "Company", "Transaction date", "Disclosed amount", "Source", "Filing date"], people.map((row) => [
    link(row.name || row.person || row.title, row.url), combined([label(row.filing_type || row.kind || row.method), row.role, label(row.disclosure_kind)]),
    combined([row.company, row.symbol]), stamp(row.transaction_at), combined([typeof row.amount === "string" ? row.amount : money(row.amount), row.size_basis]),
    row.source, stamp(row.as_of || row.observed_at),
  ]), "No people have sourced public records in this snapshot.");
  const accountsList = list(accounts?.rows || accounts?.accounts || accounts);
  if (accountsList.length) {
    table("audit-accounts", ["Public venue account", "Handle", "Venue rank", "Reported P&L", "Reported volume", "Public position value", "Latest activity"], accountsList.map((row) => [
      link(row.name || row.handle || row.account, row.url), row.handle, count(row.rank), money(row.pnl), number(row.volume),
      numeric(row.public_position_value) ? number(row.public_position_value, row.position_value_unit ? " " + row.position_value_unit : "") : money(row.public_position_value_usd),
      link(combined([stamp(row.last_activity_at), row.activity?.side, row.activity?.outcome, row.activity?.event_title]) || "—", row.activity?.event_url),
    ]), "No public account coverage is available.");
    textLine($("audit-accounts"), combined([numeric(accounts?.count) ? count(accounts.count) + " venue-reported accounts" : "",
      numeric(accounts?.details_sampled) ? count(accounts.details_sampled) + " accounts checked for activity" : "", accounts?.scope, accounts?.detail]));
  } else {
    $("audit-accounts").replaceChildren();
    if (accounts?.status) textLine($("audit-accounts"), combined(["Public accounts", label(accounts.status), accounts.detail]));
  }
}

function slotTime(row) {
  return row.slot_id || row.as_of || "";
}

function slotRun(row) {
  const url = row?.run_url;
  return typeof url === "string" && /^https:\/\/github\.com\/mcharniuk1-spec\/polymarket\/actions\/runs\/\d+$/.test(url)
    ? link("Actions run ↗", url)
    : "—";
}

function chooseSlot(row, payload, rows) {
  state.slot = row?.slot_id || "";
  const time = $("selected-slot-time");
  time.textContent = row ? combined([stamp(slotTime(row)), row.as_of ? "Published " + stamp(row.as_of) : ""]) : "";
  const actions = $("selected-slot-run");
  actions.replaceChildren();
  const run = slotRun(row);
  if (run instanceof Node) actions.append(run);
  if (!row) {
    empty("slot-detail", "No hourly batch has been published.");
  } else {
    metrics("slot-detail", [
      ["Reviewed", count(row.reviewed ?? row.analyzed)], ["Eligible", count(row.eligible)],
      ["Opened", count(row.opened)], ["Settled", count(row.settled)], ["Approval rate", percentage(row.coverage_rate)],
      ["Indexed headlines", count(row.articles)], ["Headlines collected", count(row.current_articles)],
      ["Linked headlines", count(row.matched_articles)],
      ["Batch status", label(row.status)],
    ]);
  }
  for (const control of $("slot-picker").querySelectorAll("button[data-slot]")) {
    control.setAttribute("aria-pressed", String(control.dataset.slot === state.slot));
  }
  const sources = list(row?.sources);
  const localSources = sources.length ? sources : list(payload.sources);
  sourceRows("source-table", localSources, "No source coverage is recorded.");
  if (row && rows.length && !sources.length && localSources.length) {
    textLine($("source-table"), "Source coverage shown for the latest snapshot.");
  }
}

function drawCadence(cadence) {
  const gaps = $("slot-gap-details");
  const dates = list(cadence?.missing_slot_ids).map(readDate).filter(Boolean).map(Number).sort((a, b) => a - b);
  const ranges = [];
  for (const date of new Set(dates)) {
    const tail = ranges.at(-1);
    if (tail && date - tail[1] === 3600000) tail[1] = date;
    else ranges.push([date, date]);
  }
  gaps.hidden = !ranges.length;
  $("slot-gap-title").textContent = count(cadence?.missing_slots ?? dates.length) + " unpublished UTC slots";
  $("slot-gaps").replaceChildren(...ranges.map(([first, last]) => {
    const start = stamp(new Date(first).toISOString());
    const end = stamp(new Date(last).toISOString());
    return element("li", "", first === last ? start : start + " to " + end);
  }));
  if (!numeric(cadence?.expected_slots)) {
    $("slot-cadence").replaceChildren();
    return;
  }
  metrics("slot-cadence", [
    ["Scheduled slots", count(cadence.expected_slots)], ["Published slots", count(cadence.published_slots)],
    ["Unpublished slots", count(cadence.missing_slots)], ["Publishing coverage", percentage(cadence.coverage_rate)],
  ]);
}

function renderSlots(payload) {
  const rows = [...list(payload.slots?.length ? payload.slots : payload.runs)].sort((a, b) => readDate(slotTime(b)) - readDate(slotTime(a)));
  const oldest = rows.at(-1), latest = rows[0];
  const cadence = payload.cadence;
  const from = cadence?.from_slot || (oldest && slotTime(oldest));
  const until = cadence?.through_slot || (latest && slotTime(latest));
  $("slot-span").textContent = from && until ? combined([
    numeric(cadence?.window_hours) ? count(cadence.window_hours) + " hour reporting window" : "Recorded span",
    stamp(from) + " to " + stamp(until),
  ]) : "";
  drawCadence(cadence);
  metrics("slot-metrics", [
    ["Batches listed", count(rows.length)], ["Review attempts across listed batches", count(rows.reduce((total, row) => total + (row.reviewed ?? row.analyzed ?? 0), 0))],
    ["Positions opened in listed batches", count(rows.reduce((total, row) => total + (row.opened ?? 0), 0))],
    ["Settlements in listed batches", count(rows.reduce((total, row) => total + (row.settled ?? 0), 0))],
  ]);
  $("slot-metrics-note").textContent = rows.length ? "A contract reviewed in several slots contributes one attempt to each slot." : "";
  const controls = element("div", "slot-picker");
  for (const row of rows.slice(0, 12)) {
    const control = button("", () => chooseSlot(row, payload, rows), "button slot-button");
    control.dataset.slot = row.slot_id;
    control.title = stamp(slotTime(row));
    control.setAttribute("aria-label", "View slot " + stamp(slotTime(row)));
    control.append(element("strong", "", stamp(slotTime(row), hourFormat)), element("small", "", combined([count(row.reviewed ?? row.analyzed), "reviewed"])));
    controls.append(control);
  }
  $("slot-picker").replaceChildren(controls);
  table("slots-table", ["Slot (UTC)", "Batch status", "Reviewed", "Eligible", "Opened", "Settled", "Approval rate", "Headlines collected", "Linked headlines", "Run log"], rows.map((row) => [
    button(stamp(slotTime(row)), () => chooseSlot(row, payload, rows), "row-button"), stateCell(row.status),
    count(row.reviewed ?? row.analyzed), count(row.eligible), count(row.opened), count(row.settled), percentage(row.coverage_rate),
    count(row.current_articles), count(row.matched_articles), slotRun(row),
  ]), "No hourly slate is available.", 12);
  chooseSlot(rows.find((row) => row.slot_id === state.slot) || latest, payload, rows);
}

const graphColors = {
  market: "#cbf08d", decision: "#dda8ef", factor: "#f0ca89", news: "#f0ae9e",
  event: "#afc8f9", country: "#8fd9c7", company: "#98c4e8", person: "#edbed0", asset: "#80cbb2", topic: "#abb9b0",
};

function graphType(node) {
  return typeof node.type === "string" && node.type ? node.type : "other";
}

function edgeScore(edge) {
  return numeric(edge.confidence_score) ? edge.confidence_score : numeric(edge.weight) ? edge.weight : 0;
}

function graphNodeName(node) {
  return portfolioSourceName(node?.label) || node?.id || "Evidence node";
}

function graphNeighbors(id) {
  return state.edges.filter((edge) => edge.source === id || edge.target === id).sort((a, b) => edgeScore(b) - edgeScore(a));
}

function visibleGraphNodes() {
  const focal = state.nodes.find((node) => node.id === state.graphNode);
  if (!focal) return [];
  const nearby = [...new Set(graphNeighbors(focal.id).map((edge) => edge.source === focal.id ? edge.target : edge.source))];
  const byId = new Map(state.nodes.map((node) => [node.id, node]));
  return [focal, ...nearby.slice(0, 25).map((id) => byId.get(id)).filter(Boolean)];
}

function graphMetricRows(node) {
  const values = node.metrics || {};
  const measured = [
    ["Venue", values.source],
    ["Market volume", numeric(values.volume_24h) ? compact.format(values.volume_24h) : ""],
    ["Liquidity", numeric(values.liquidity) ? compact.format(values.liquidity) : ""],
    ["Market size basis", values.market_weight_basis],
    ["Probability", numeric(values.probability) ? percentage(values.probability) : ""],
    ["Net edge", numeric(values.net_edge ?? values.edge) ? percentage(values.net_edge ?? values.edge, " pp") : ""],
    ["Coefficient", numeric(values.coefficient ?? values.beta ?? values.slope) ? number(values.coefficient ?? values.beta ?? values.slope) : ""],
    ["Coefficient unit", values.slope_unit || values.unit],
    ["Observations", numeric(values.n ?? values.sample_size) ? count(values.n ?? values.sample_size) : ""],
  ];
  return measured.filter(([, value]) => typeof value === "string" && value);
}

function graphDetail() {
  const root = $("graph-node-detail");
  root.replaceChildren();
  const node = state.nodes.find((item) => item.id === state.graphNode);
  if (!node) {
    root.append(element("p", "empty", "No node selected."));
    return;
  }
  root.append(element("h3", "", graphNodeName(node)));
  const neighbors = graphNeighbors(node.id);
  textLine(root, combined([label(graphType(node)), count(neighbors.length) + " linked evidence edges"]));
  const measures = graphMetricRows(node);
  if (measures.length) {
    const view = element("dl", "inline-metrics");
    for (const [heading, value] of measures) {
      const field = element("div");
      field.append(element("dt", "", heading), element("dd", "", value));
      view.append(field);
    }
    root.append(view);
  }
  const refs = referenceList(node.provenance);
  if (refs) root.append(refs);
  if (neighbors.length) {
    const byId = new Map(state.nodes.map((item) => [item.id, item]));
    const items = element("ul", "factor-list");
    for (const edge of neighbors.slice(0, 12)) {
      const adjacent = byId.get(edge.source === node.id ? edge.target : edge.source);
      if (!adjacent) continue;
      const item = element("li");
      item.append(button(graphNodeName(adjacent), () => chooseGraphNode(adjacent.id, true), "row-button"));
      textLine(item, combined([label(edge.relation), edge.confidence ? "evidence " + label(edge.confidence) : ""]));
      items.append(item);
    }
    root.append(element("h3", "", "Linked nodes"), items);
  }
  const byId = new Map(state.nodes.map((item) => [item.id, item]));
  table("edge-table", ["Source", "Relation", "Target", "Evidence grade", "Coefficient", "Correlation", "Lag", "Observations", "Reference"], neighbors.map((edge) => {
    const attrs = edge.attributes || {};
    const ref = list(edge.provenance).find((item) => item?.url);
    return [
      graphNodeName(byId.get(edge.source)), label(edge.relation), graphNodeName(byId.get(edge.target)),
      combined([label(edge.confidence), number(edge.confidence_score)]),
      combined([number(attrs.coefficient ?? attrs.beta ?? attrs.slope), attrs.slope_unit || attrs.unit]), number(attrs.correlation), number(attrs.lag_days, " days"), count(attrs.n ?? attrs.sample_size),
      ref ? link(ref.label || ref.source || "Source ↗", ref.url) : "",
    ];
  }), "No evidence links are recorded for this node.", 12);
}

function graphPosition(nodes, width, height) {
  const center = { x: width / 2, y: height / 2 - 7 };
  const maxWidth = Math.max(10, width / 2 - 29);
  const maxHeight = Math.max(10, height / 2 - 35);
  const degrees = new Map();
  for (const edge of state.edges) {
    degrees.set(edge.source, 1 + (degrees.get(edge.source) || 0));
    degrees.set(edge.target, 1 + (degrees.get(edge.target) || 0));
  }
  return nodes.map((node, index) => {
    const spread = index <= 8 ? Math.min(8, nodes.length - 1) : nodes.length - 9;
    const ringIndex = index <= 8 ? index - 1 : index - 9;
    const angle = -Math.PI / 2 + ringIndex * Math.PI * 2 / Math.max(1, spread);
    const orbit = (nodes.length <= 9 || index > 8 ? 0.83 : 0.49) * state.zoom;
    return {
      node, radius: Math.min(15, 5 + Math.sqrt(degrees.get(node.id) || 0)) + (index === 0 ? 5 : 0),
      x: index === 0 ? center.x : center.x + Math.cos(angle) * maxWidth * orbit,
      y: index === 0 ? center.y : center.y + Math.sin(angle) * maxHeight * orbit,
    };
  });
}

function drawGraph() {
  const canvas = $("evidence-canvas");
  if ($("graph-stage").hidden || route[0] !== "knowledge") return;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  const draw = canvas.getContext("2d");
  if (!draw) return;
  draw.scale(scale, scale);
  const positions = graphPosition(visibleGraphNodes(), width, height);
  state.hits = positions;
  const byId = new Map(positions.map((entry) => [entry.node.id, entry]));
  draw.strokeStyle = "#597268";
  draw.fillStyle = "#597268";
  for (const edge of state.edges) {
    const origin = byId.get(edge.source), target = byId.get(edge.target);
    if (!origin || !target || origin === target) continue;
    const theta = Math.atan2(target.y - origin.y, target.x - origin.x);
    const endpoint = { x: target.x - Math.cos(theta) * (target.radius + 3), y: target.y - Math.sin(theta) * (target.radius + 3) };
    draw.lineWidth = Math.min(2.5, 0.85 + Math.max(0, edgeScore(edge)) * 0.35);
    draw.beginPath();
    draw.moveTo(origin.x, origin.y);
    draw.lineTo(endpoint.x, endpoint.y);
    draw.stroke();
    draw.beginPath();
    draw.moveTo(endpoint.x, endpoint.y);
    draw.lineTo(endpoint.x - 6 * Math.cos(theta - .45), endpoint.y - 6 * Math.sin(theta - .45));
    draw.lineTo(endpoint.x - 6 * Math.cos(theta + .45), endpoint.y - 6 * Math.sin(theta + .45));
    draw.fill();
  }
  for (const [index, item] of positions.entries()) {
    const { node, radius, x, y } = item;
    draw.beginPath();
    draw.arc(x, y, radius, 0, Math.PI * 2);
    draw.fillStyle = graphColors[graphType(node)] || "#abb9b0";
    draw.fill();
    if (index === 0) {
      draw.strokeStyle = "#edf1e8";
      draw.lineWidth = 2;
      draw.beginPath();
      draw.arc(x, y, radius + 4, 0, Math.PI * 2);
      draw.stroke();
    }
    if (index > (width <= 460 ? 5 : 12)) continue;
    draw.font = index === 0 ? "700 12px sans-serif" : "11px sans-serif";
    draw.fillStyle = "#edf1e8";
    draw.textAlign = "center";
    const text = graphNodeName(node);
    const max = index === 0 ? (width <= 460 ? 28 : 38) : (width <= 460 ? 12 : 20);
    const title = text.length > max ? text.slice(0, max - 1) + "…" : text;
    draw.fillText(title, Math.min(width - 43, Math.max(43, x)), y + radius + 15);
  }
}

function renderNodePicker() {
  const candidates = state.nodes.filter((node) => !state.graphType || graphType(node) === state.graphType);
  picker("graph-node-picker", "Evidence node", candidates.map((node) => ({
    value: node.id, title: graphNodeName(node),
  })), state.graphNode, (id) => chooseGraphNode(id, true));
}

function chooseGraphNode(id, focus = false) {
  const node = state.nodes.find((item) => item.id === id);
  if (!node) return;
  state.graphNode = node.id;
  if (state.graphType && state.graphType !== graphType(node)) {
    state.graphType = "";
    $("graph-filters").querySelector("select").value = "";
  }
  renderNodePicker();
  graphDetail();
  drawGraph();
  if (focus) $("graph-node-picker").querySelector("select")?.focus({ preventScroll: true });
}

function renderGraph(graph = {}) {
  const candidates = list(graph.nodes).filter((node) => node && typeof node.id === "string" && node.id);
  const unique = new Map(candidates.map((node) => [node.id, node]));
  state.nodes = [...unique.values()];
  state.edges = list(graph.links).filter((edge) => unique.has(edge.source) && unique.has(edge.target));
  const types = [...new Set(state.nodes.map(graphType))].sort();
  if (!types.includes(state.graphType)) state.graphType = "";
  if (!unique.has(state.graphNode)) state.graphNode = state.nodes.find((node) => graphType(node) === "market")?.id || state.nodes[0]?.id || "";
  metrics("graph-metrics", [["Nodes", count(state.nodes.length)], ["Evidence links", count(state.edges.length)], ["Node types", count(types.length)]]);
  $("graph-stage").hidden = !state.nodes.length;
  $("graph-empty").hidden = Boolean(state.nodes.length);
  $("graph-summary").textContent = state.nodes.length ? "Select a circle or use the node menu to inspect its evidence." : "";
  $("graph-legend-explanation").textContent = state.nodes.length
    ? "Circle size follows the number of evidence links. Line emphasis reflects evidence grade." : "";
  $("graph-legend").replaceChildren(...types.map((type) => {
    const item = element("span");
    const swatch = element("i");
    swatch.setAttribute("aria-hidden", "true");
    swatch.style.background = graphColors[type] || "#abb9b0";
    item.append(swatch, document.createTextNode(label(type)));
    return item;
  }));
  picker("graph-filters", "Evidence node type", types.length ? [
    { title: "All node types", value: "" }, ...types.map((type) => ({ title: label(type), value: type })),
  ] : [], state.graphType, (type) => {
    state.graphType = type;
    const matched = state.nodes.find((node) => (!type || graphType(node) === type) && node.id === state.graphNode)
      || state.nodes.find((node) => !type || graphType(node) === type);
    if (matched) chooseGraphNode(matched.id);
  });
  renderNodePicker();
  graphDetail();
  drawGraph();
}

function render(snapshot) {
  const status = snapshot.status || "unavailable";
  const waiting = !snapshot.policy && status === "unavailable";
  $("snapshot-status").textContent = waiting ? "Awaiting first batch" : combined(["Snapshot", label(status)]);
  $("status-led").className = "led" + (["ready", "ok"].includes(status) ? " ready" : waiting ? "" : ["error", "unavailable"].includes(status) ? " error" : "");
  $("snapshot-date").textContent = snapshot.as_of ? stamp(snapshot.as_of) : "";
  const notice = $("zeta-notice");
  notice.hidden = ["ready", "ok", "complete"].includes(status);
  if (!notice.hidden) notice.textContent = waiting ? "The first paper research snapshot has not been published." :
    status === "partial" ? "The batch has partial coverage. See the recorded source and review counts." : "Check the batch and source coverage for this snapshot.";
  if (route[0] === "portfolio") renderPortfolio(snapshot);
  else if (route[0] === "slots") renderSlots(snapshot);
  else renderGraph(snapshot.graph);
}

async function refresh(force = false) {
  if (state.pending || (!force && document.hidden)) return;
  state.pending = true;
  $("refresh-zeta").disabled = true;
  try {
    const response = await fetch("/api/research?view=zeta", { cache: "no-store", signal: AbortSignal.timeout(18000) });
    if (!response.ok) throw new Error("Snapshot read failed");
    const snapshot = await response.json();
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) throw new Error("Unexpected snapshot");
    if (snapshot.paper_only !== true && (snapshot.policy || snapshot.status !== "unavailable")) throw new Error("Expected paper snapshot");
    render(snapshot);
    state.payload = snapshot;
  } catch {
    if (!state.payload) render({ status: "unavailable" });
    else {
      $("snapshot-status").textContent = "Refresh unavailable";
      $("status-led").className = "led error";
      $("zeta-notice").hidden = false;
      $("zeta-notice").textContent = "The latest refresh failed. Showing the previous snapshot.";
    }
  } finally {
    state.pending = false;
    $("refresh-zeta").disabled = false;
  }
}

$("page-title").textContent = route[1];
$("page-description").textContent = route[2];
document.title = route[1] + " · Quant Research";
document.querySelector(".forecast-explainer dd").textContent =
  "Experimental estimate of the Yes outcome from historical outcomes in the same category. Some forecasts include an adjustment from timed headlines. The contract details show when it is used.";
for (const tab of document.querySelectorAll(".tabs a")) {
  if (tab.dataset.page === route[0]) tab.setAttribute("aria-current", "page");
}
for (const page of document.querySelectorAll(".page")) page.hidden = page.id !== route[0];
$("refresh-zeta").addEventListener("click", () => {
  void refresh(true);
  void refreshReplay(true);
});
$("evidence-canvas").addEventListener("click", (event) => {
  const rect = event.currentTarget.getBoundingClientRect();
  const chosen = state.hits.find((item) => Math.hypot(event.clientX - rect.left - item.x, event.clientY - rect.top - item.y) <= item.radius + 6);
  if (chosen) chooseGraphNode(chosen.node.id);
});
$("graph-zoom-minus").addEventListener("click", () => { state.zoom = Math.max(.62, state.zoom - .18); drawGraph(); });
$("graph-zoom-plus").addEventListener("click", () => { state.zoom = Math.min(1.7, state.zoom + .18); drawGraph(); });
$("graph-zoom-reset").addEventListener("click", () => { state.zoom = 1; drawGraph(); });
const observer = new ResizeObserver(drawGraph);
observer.observe($("graph-stage"));
void refresh();
void refreshReplay();
setInterval(() => {
  if (!document.activeElement?.closest(".page")) {
    void refresh();
    void refreshReplay();
  }
}, 120000);
