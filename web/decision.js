"use strict";

const $ = (id) => document.getElementById(id);
const rows = (value) => Array.isArray(value) ? value : Array.isArray(value?.rows) ? value.rows : [];
const valid = (value) => typeof value === "number" && Number.isFinite(value);
const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 });
const usd = new Intl.NumberFormat(undefined, { style: "currency", currency: "USD" });
const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const count = (value, suffix = "") => valid(value) ? number.format(value) + suffix : "—";
const money = (value) => valid(value) ? usd.format(value) : "—";
const pct = (value) => valid(value) ? count(value * 100, "%") : "—";
const pctPoint = (value) => valid(value) ? count(value * 100, " pp") : "—";
const signedPoint = (value) => valid(value) ? (value > 0 ? "+" : "") + count(value, " pp") : "—";
const human = (value) => typeof value === "string" ? value.replaceAll("_", " ") : "";
const together = (...values) => values.filter((value) => value != null && value !== "" && value !== "—").join(" · ");
const hiddenMarkets = new Set();
const dismissed = [];
let current;

function node(tag, value = "", style = "") {
  const element = document.createElement(tag);
  if (value !== "") element.textContent = value;
  if (style) element.className = style;
  return element;
}

function stamp(value) {
  if (typeof value !== "string") return "—";
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const time = Date.parse(value);
  return Number.isFinite(time) ? date.format(time) + " UTC" : "—";
}

function link(title, target) {
  if (typeof target === "string") {
    try {
      const url = new URL(target);
      if (url.protocol === "https:" && !url.username && !url.password) {
        const anchor = node("a", title, "text-link");
        anchor.href = url.href;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        return anchor;
      }
    } catch { /* Invalid evidence stays as text. */ }
  }
  return node("span", title);
}

function textLine(parent, text, style = "caption") {
  if (typeof text === "string" && text) parent.append(node("p", text, style));
}

function metrics(entries, cards = false) {
  const layout = node("dl", "", cards ? "brief-metrics" : "inline-metrics");
  for (const [label, value] of entries.filter(([, value]) => value != null && value !== "" && value !== "—")) {
    const item = node("div", "", cards ? "metric" : "");
    item.append(node("dt", label), node("dd", value));
    layout.append(item);
  }
  return layout;
}

function table(label, columns, records, emptyMessage) {
  if (!records.length) return node("p", emptyMessage, "empty");
  const scroll = node("div", "", "table-wrap");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", label);
  const result = node("table");
  const head = node("thead");
  const titles = node("tr");
  for (const column of columns) {
    const title = node("th", column);
    title.scope = "col";
    titles.append(title);
  }
  head.append(titles);
  const body = node("tbody");
  for (const record of records) {
    const row = node("tr");
    for (const value of record) {
      const cell = node("td");
      cell.append(value instanceof Node ? value : document.createTextNode(value == null || value === "" ? "—" : value));
      row.append(cell);
    }
    body.append(row);
  }
  result.append(head, body);
  scroll.append(result);
  return scroll;
}

function evidenceList(evidence) {
  const list = node("ul", "", "brief-evidence");
  for (const item of evidence) {
    const detail = node("li");
    if (typeof item === "string") detail.textContent = item;
    else {
      detail.append(link(item.title || item.label || item.name || "Source", item.url || item.source_url));
      textLine(detail, together(item.publisher || item.source, human(item.basis || item.availability_basis),
        item.published_at ? "Published " + stamp(item.published_at) : "",
        item.available_at ? "Available " + stamp(item.available_at) : "",
        item.observed_at ? "Observed " + stamp(item.observed_at) : "",
        valid(item.event_count) ? count(item.event_count) + (item.event_count === 1 ? " linked event" : " linked events") :
          valid(item.market_count) ? count(item.market_count) + " linked markets" : ""));
    }
    list.append(detail);
  }
  return list;
}

function summary(report) {
  const s = report.summary || {};
  const cash = s.portfolio || (s.balance && typeof s.balance === "object" ? s.balance : s);
  const block = $("brief-summary");
  block.replaceChildren(metrics([
    ["Starting bankroll", money(cash.starting_cash ?? cash.starting_bankroll)],
    ["Virtual cash", money(cash.cash ?? cash.balance)], ["Cash reserve", money(cash.reserved_cash ?? cash.reserve)],
    ["Open cost", money(cash.open_cost ?? cash.open_exposure)], ["Equity at cost", money(cash.cost_equity)],
    ["Marked equity", money(cash.marked_equity)], ["Realized P&L", money(cash.realized_pnl)],
    ["Reviewed", count(s.reviewed ?? s.analyzed)], ["Forecasted", count(s.forecasted)],
    ["Simulated positions", count(s.placed ?? s.total_positions)], ["Settled positions", count(s.settled)], ["Settled ROI", pct(s.settled_roi)],
  ], true));
  if (!block.querySelector("dt")) block.append(node("p", "Portfolio summary is unavailable in this brief.", "empty"));
  textLine(block, s.explanation || s.basis);
  const model = report.model || {};
  const experimental = model.experimental || model.forecast || model;
  const context = $("brief-model");
  context.replaceChildren();
  textLine(context, typeof model === "string" ? model : together(model.name || model.label || model.model, human(model.status)), "brief-basis");
  textLine(context, model.method || model.explanation);
  context.append(metrics([
    ["Training records", count(model.trained ?? model.training_count ?? model.training?.examples)],
    ["Scored outcomes", count(model.scored ?? model.scored_count)], ["Matched outcomes", count(experimental.n)],
    ["Experimental Brier", count(experimental.brier_score)], ["Venue Brier", count(model.venue?.brier_score)],
    ["Experimental log loss", count(experimental.log_loss)], ["Venue log loss", count(model.venue?.log_loss)],
  ]));
  const terms = Object.entries(model.attribution || {});
  if (terms.length) context.append(node("h3", "Model term effects"), table("Model term effects",
    ["Term", "Sample", "Status", "Full Brier", "Without term Brier", "Brier improvement", "Full log loss", "Without term log loss"],
    terms.map(([name, term]) => [human(name), count(term.n), human(term.status), count(term.full?.brier_score), count(term.without?.brier_score),
      count(term.brier_improvement), count(term.full?.log_loss), count(term.without?.log_loss)]), "No paired term effects are available."));
  const shadow = report.shadow || model.shadow;
  const rounds = [...rows(shadow?.rounds)].sort((a, b) => String(a.as_of).localeCompare(String(b.as_of)));
  if (rounds.length) {
    context.append(node("h3", "Retrospective model rounds"), metrics([
      ["Rounds", count(rounds.length)], ["Training outcomes", count(shadow.model?.trained)],
      ["Scored outcomes", count(shadow.model?.scored)],
    ]), table("Retrospective model rounds", ["Time (UTC)", "Evidence basis", "Forecasted", "Scored this round", "Cumulative training"],
      rounds.map((row) => [stamp(row.as_of), human(row.kind), count(row.forecasted), count(row.scored_this_round), count(row.trained)]), "No recovered rounds."));
    textLine(context, shadow.method);
  }
  const method = $("brief-method-body");
  method.replaceChildren();
  for (const value of [report.analysis_method, model.uncertainty, ...rows(report.limitations)]) {
    if (typeof value === "string") textLine(method, value);
    else if (value && typeof value === "object") {
      for (const item of Object.values(value)) if (typeof item === "string") textLine(method, item);
    }
  }
  $("brief-method").hidden = !method.childElementCount;
}

function decisionCard(row, index) {
  const item = node("article", "", "brief-card");
  const title = row.title || row.key || "Contract";
  const identity = JSON.stringify([row.source, row.key || row.title || index]);
  const header = node("header");
  const heading = node("h3");
  heading.append(link(title, row.url));
  header.append(heading);
  const control = node("button", "Dismiss", "button");
  control.type = "button";
  control.setAttribute("aria-label", "Dismiss " + title);
  control.addEventListener("click", () => {
    hiddenMarkets.add(identity);
    dismissed.push(identity);
    item.hidden = true;
    undoPanel();
    $("brief-undo").querySelector("button")?.focus();
  });
  rowButtons.set(identity, { item, control });
  header.append(control);
  const detail = node("details");
  detail.append(node("summary", "Decision, quotes, and evidence"));
  const quote = row.quote && typeof row.quote === "object" ? row.quote : row;
  const forecast = row.forecast || row;
  const time = row.decision_at || row.forecast_at || row.as_of;
  detail.append(metrics([
    ["Yes forecast", pct(forecast.probability)], ["Venue reference", pct(row.venue_probability ?? row.venue_reference?.probability)],
    ["Net edge", valid(row.net_edge_pp) ? count(row.net_edge_pp, " pp") : pctPoint(row.net_edge ?? row.edge)],
    ["Yes bid", pct(quote.yes_bid ?? row.yes_bid)], ["Yes ask", pct(quote.yes_ask ?? row.yes_ask)],
    ["No bid", pct(quote.no_bid ?? row.no_bid)], ["No ask", pct(quote.no_ask ?? row.no_ask)],
    ["Quoted", stamp(quote.observed_at || row.quote_at)], ["Quote available", stamp(quote.available_at || row.quote_available_at)],
    ["Decided", stamp(time)], ["Scheduled close", stamp(row.close_at)], ["Evidence items", count(row.evidence_count)],
    ["Selected side forecast", pct(row.side_probability)], ["Paper side", human(row.paper_side)],
    ["Paper entry price", pct(row.paper_entry_price)], ["Paper stake", money(row.stake)],
  ]));
  const headlines = rows(row.news_links);
  if (valid(row.news_contribution_pp)) textLine(detail, "Headline contribution to model Yes probability " +
    signedPoint(row.news_contribution_pp) + " · " + count(headlines.length) + (headlines.length === 1 ? " linked headline" : " linked headlines"));
  textLine(detail, row.decision_reason || row.reason || row.rationale, "");
  textLine(detail, row.uncertainty || row.model_note);
  textLine(detail, together(row.quant_series && typeof row.quant_series === "string" ? "Quantitative series " + row.quant_series : "",
    row.probability_source ? "Forecast source " + human(row.probability_source) : ""));
  for (const [name, value] of Object.entries(row.features || {})) {
    if (valid(value)) textLine(detail, human(name) + " · " + (name.startsWith("odds_") ? pctPoint(value) : count(value)));
  }
  const sources = [...rows(row.evidence), ...headlines, ...rows(row.quant_series), ...rows(row.quote_links)];
  if (row.quant_series && !Array.isArray(row.quant_series) && typeof row.quant_series === "object") sources.push(row.quant_series);
  if (sources.length) detail.append(evidenceList(sources));
  if (row.quote_url || row.url) detail.append(link("Venue record ↗", row.quote_url || row.url));
  item.append(header, node("p", together("#" + (row.rank ?? index + 1), human(row.source), human(row.category), human(row.status), row.side), "brief-basis"),
    metrics([["Yes forecast", pct(forecast.probability)], ["Net edge", valid(row.net_edge_pp) ? count(row.net_edge_pp, " pp") : pctPoint(row.net_edge ?? row.edge)]]), detail);
  item.hidden = hiddenMarkets.has(identity);
  return item;
}

const rowButtons = new Map();

function undoPanel() {
  const undo = $("brief-undo");
  undo.replaceChildren();
  undo.hidden = dismissed.length === 0;
  if (undo.hidden) return;
  const last = dismissed.at(-1);
  undo.append(node("span", hiddenMarkets.size + " hidden in this view", "caption"));
  const button = node("button", "Undo last dismissal", "button");
  button.type = "button";
  button.addEventListener("click", () => {
    dismissed.pop();
    hiddenMarkets.delete(last);
    const restored = rowButtons.get(last);
    if (restored) restored.item.hidden = false;
    undoPanel();
    restored?.control.focus();
  });
  undo.append(button);
}

function ranked(report) {
  const records = rows(report.ranked);
  rowButtons.clear();
  undoPanel();
  const root = $("brief-ranked");
  root.replaceChildren();
  textLine(root, report.ranked?.method);
  if (records.length) {
    const visible = 16;
    root.append(...records.slice(0, visible).map(decisionCard));
    if (records.length > visible) {
      const more = node("button", "Show all " + count(records.length) + " ranked contracts", "button secondary");
      more.type = "button";
      more.addEventListener("click", () => {
        more.replaceWith(...records.slice(visible).map((row, index) => decisionCard(row, index + visible)));
        root.querySelectorAll("article summary")[visible]?.focus();
      }, { once: true });
      root.append(more);
    }
  } else root.append(node("p", "No ranked contracts are published in this brief.", "empty"));
}

function positionCard(row) {
  const title = row.title || row.key || "Position";
  const card = node("article", "", "brief-card");
  const rowHeader = node("header");
  const heading = node("h4");
  heading.append(link(title, row.url));
  const realized = row.realized_pnl ?? row.pnl;
  rowHeader.append(heading, node("strong", money(realized), realized > 0 ? "good" : realized < 0 ? "bad" : ""));
  const detail = node("details");
  detail.append(node("summary", "Position details"), metrics([
    ["Entered", stamp(row.opened_at || row.entry_at)], ["Settled", stamp(row.settled_at || row.resolved_at)],
    ["Stake", money(row.stake)], ["Payout", money(row.payout)], ["Entry price", pct(row.entry_price)],
    ["Entry basis", human(row.entry_basis)], ["Entry quote", stamp(row.quote_at)], ["Quote available", stamp(row.quote_available_at)],
    ["Quote source", human(row.quote_source)], ["Yes forecast", pct(row.probability)], ["Selected side forecast", pct(row.side_probability)],
    ["Forecast source", human(row.probability_source)],
    ["Entry edge", valid(row.edge_pp) ? count(row.edge_pp, " pp") : pctPoint(row.edge ?? row.net_edge)],
    ["Outcome", human(row.outcome || row.official_outcome)], ["Evidence items", count(row.evidence_count)],
  ]));
  if (row.coverage_experiment_only === true) textLine(detail, "Entry made under the experimental coverage policy.");
  for (const [name, value] of Object.entries(row.features || {})) {
    if (valid(value)) textLine(detail, human(name) + " · " + count(value));
  }
  const evidence = [...rows(row.evidence), ...rows(row.news_links), ...rows(row.quant_series), ...rows(row.quote_links)];
  if (row.quant_series && !Array.isArray(row.quant_series) && typeof row.quant_series === "object") evidence.push(row.quant_series);
  if (evidence.length) detail.append(evidenceList(evidence));
  const outcome = row.resolution_url || row.evidence_url || row.settlement_url;
  if (outcome) detail.append(link("Official result ↗", outcome));
  card.append(rowHeader, node("p", together(row.source, row.side, human(row.status)), "brief-basis"), detail);
  return card;
}

function positions(report) {
  const ledger = report.settled || report;
  for (const kind of ["best", "worst"]) {
    const positions = rows(ledger[kind]);
    $("brief-" + kind).replaceChildren(...(positions.length ? positions.map(positionCard) : [node("p", "No settled positions are available for this ranking.", "empty")]));
  }
  $("brief-history-note").textContent = together(valid(ledger.count) ? count(ledger.count) + " settled positions" : "",
    human(ledger.source), "Ranked by realized virtual P&L.");
}

function correlations(report) {
  const dataset = report.correlations;
  const output = $("brief-correlations");
  const pairs = rows(dataset?.correlations || dataset);
  const confidence = (value) => Array.isArray(value) && value.length === 2 ? count(value[0]) + " to " + count(value[1]) : "—";
  output.replaceChildren(table("Cross-market correlations", ["Series", "Pearson r", "95% interval", "Sample", "Window", "Observations", "Details"], pairs.map((pair) => {
    const left = pair.left_name || pair.left?.name || pair.left;
    const right = pair.right_name || pair.right?.name || pair.right;
    const series = node("div", together(left, right));
    textLine(series, together(pair.left_source, human(pair.left_transform), pair.right_source, human(pair.right_transform)));
    const lag = node("details");
    lag.append(node("summary", "Inspect timing and rolling estimates"));
    for (const [direction, comparison] of Object.entries(pair.lagged || {})) {
      const directionTitle = direction === "left_leads_right" ? left + " leads " + right : right + " leads " + left;
      textLine(lag, together(directionTitle, count(comparison.lag_sessions, " session lead")), "");
      for (const [basis, estimate] of [["Timed signal", comparison.point_in_time], ["Retrospective date alignment", comparison.retrospective_date_alignment]]) {
        if (!estimate) continue;
        const test = estimate.validation || {};
        textLine(lag, together(basis, "n = " + count(estimate.n), valid(estimate.pearson_r) ? "r = " + count(estimate.pearson_r) : "",
          valid(test.accuracy) ? "Holdout accuracy " + pct(test.accuracy) : human(test.status),
          valid(test.baseline_accuracy) ? "Majority baseline " + pct(test.baseline_accuracy) : "",
          valid(test.holdout_n) ? count(test.holdout_n) + " holdout samples" : ""));
      }
    }
    if (rows(pair.rolling).length) textLine(lag, "Rolling estimates · " + rows(pair.rolling).map((estimate) =>
      together(stamp(estimate.date), valid(estimate.pearson_r) ? "r = " + count(estimate.pearson_r) : "insufficient data", "n = " + count(estimate.n))).join(" / "));
    return [series, count(pair.pearson_r ?? pair.correlation), confidence(pair.ci_95), count(pair.n ?? pair.sample_size),
      count(pair.window_days, " days"), together(stamp(pair.start), stamp(pair.end)), lag.children.length > 1 ? lag : "—"];
  }), "No correlation meets the reporting threshold in this brief."));
  textLine(output, dataset?.method);
}

function daily(report) {
  const data = report.daily || {};
  const market = data.market || {};
  const news = data.news || {};
  const quantitative = data.quantitative || {};
  const root = $("brief-daily");
  root.replaceChildren();
  if (data.date) {
    root.append(node("h3", "Coverage for " + stamp(data.date)), metrics([
      ["Runs", count(market.round_count)], ["Reviewed", count(market.reviewed)], ["Forecasted", count(market.forecasted)],
      ["Positions placed", count(market.placed)], ["Positions settled", count(market.settled)], ["Available headlines", count(news.available)],
      ["Linked headlines", count(news.linked_articles)], ["Markets with news", count(news.linked_markets)],
      ["Publishers", count(news.publisher_count ?? (news.publishers && typeof news.publishers === "object" ? Object.keys(news.publishers).length : news.publishers))],
      ["Quantitative series", count(quantitative.series_usable ?? quantitative.series_seen)],
    ]));
    for (const group of [market, news, quantitative]) textLine(root, group.narrative, "");
    for (const [title, breakdown] of [["Venues reviewed", market.venues], ["Categories reviewed", market.categories]]) {
      if (breakdown && typeof breakdown === "object" && !Array.isArray(breakdown)) {
        const breakdownCounts = Object.entries(breakdown).filter(([, value]) => valid(value));
        if (breakdownCounts.length) textLine(root, title + " · " + breakdownCounts.map(([name, value]) => human(name) + " " + count(value)).join(" · "));
      }
    }
  }
  const recent = rows(quantitative.latest || report.correlations?.daily?.latest);
  if (recent.length) root.append(node("h3", "Latest quantitative observations"), table("Quantitative observations",
    ["Series", "Source", "Observation", "Level", "Change", "Available (UTC)"], recent.map((row) => [
      link(row.name || row.key, row.url), row.source, stamp(row.date), count(row.value, row.unit ? " " + row.unit : ""),
      count(row.change, row.change_unit ? " " + row.change_unit : ""), stamp(row.available_at),
    ]), "No dated observations are available."));
  const receipts = report.receipts || {};
  const timeline = Object.entries({ observed: receipts.observed, retrospective: receipts.retrospective, missing: receipts.missing })
    .flatMap(([basis, receipt]) => rows(receipt).map((row) => ({ ...row, basis })));
  if (Object.keys(receipts).length) {
    root.append(node("h3", "Run records"), metrics([
      ["Observed runs", count(receipts.observed?.count)], ["Retrospective records", count(receipts.retrospective?.count)],
      ["Missing runs", count(receipts.missing?.count)],
    ]), table("Chronological run records", ["Time (UTC)", "Evidence basis", "Run or status", "Reviewed", "Forecasted", "Positions", "Archived news", "Archived quantitative", "Archived predictions", "Run source"], timeline
      .sort((a, b) => String(a.as_of || a.slot_id || a.hour || a.date || "").localeCompare(String(b.as_of || b.slot_id || b.hour || b.date || ""))).map((row) => [
        stamp(row.as_of || row.slot_id || (typeof row.hour === "string" ? row.hour : row.date)),
        human(row.basis), together(human(row.kind || row.status), row.workflow), count(row.reviewed),
        count(row.forecasted), count(row.placed), count(row.news), count(row.quantitative), count(row.prediction),
        row.run_url ? link("Open run ↗", row.run_url) : "",
      ]), "Chronological run details are unavailable."));
  } else if (rows(data).length) {
    root.append(table("Daily coverage", ["Date (UTC)", "Reviewed", "Forecasted", "Positions"], [...rows(data)]
      .sort((a, b) => String(a.date || a.as_of).localeCompare(String(b.date || b.as_of))).map((row) => [
        stamp(row.date || row.as_of), count(row.reviewed), count(row.forecasted), count(row.placed),
      ]), "No published daily observations."));
  }
  const providers = Object.entries(report.provider_status || {});
  if (providers.length) {
    root.append(node("h3", "Recovery sources"), table("Recovery sources", ["Provider", "Status", "Rows"],
      providers.map(([name, value]) => [human(name), human(value.status), count(value.rows)]), "No recovery sources."));
  }
  const ingestion = report.ingestion || {};
  if (valid(ingestion.database_mib)) textLine(root, together("Supabase storage " + count(ingestion.database_mib, " MiB"),
    valid(ingestion.cap_mib) ? "Configured limit " + count(ingestion.cap_mib, " MiB") : ""));
  const runs = rows(report.runs || receipts.runs);
  if (runs.length) {
    const details = node("details", "", "brief-method");
    details.append(node("summary", "GitHub Actions executions (" + count(runs.length) + ")"),
      table("GitHub Actions executions", ["Started (UTC)", "Workflow", "Trigger", "Conclusion", "Publication", "Run"],
        runs.map((row) => [stamp(row.created_at || row.as_of), row.name, human(row.event), human(row.conclusion || row.status),
          human(row.publication), link("View run ↗", row.url || row.run_url)]), "No executions are available."));
    root.append(details);
  }
  if (!root.childElementCount) root.append(node("p", "No daily coverage is available.", "empty"));
  const top = $("brief-news");
  top.replaceChildren();
  const headlines = rows(report.top_news || report.news);
  if (headlines.length) top.append(node("h3", "Linked news"), evidenceList(headlines));
}

async function load() {
  const refresh = $("brief-refresh");
  refresh.disabled = true;
  try {
    const response = await fetch("/api/research?view=decision-brief", { cache: "no-store", signal: AbortSignal.timeout(20000) });
    if (!response.ok) throw new Error("Brief unavailable");
    const document = await response.json();
    const report = document.report || document;
    if (report.schema !== 1 || report.status === "unavailable") throw new Error("Brief unavailable");
    summary(report);
    ranked(report);
    positions(report);
    correlations(report);
    daily(report);
    $("brief-status").textContent = together(report.as_of ? "As of " + stamp(report.as_of) : "", human(report.status));
    $("brief-content").hidden = false;
    current = report;
  } catch {
    $("brief-status").textContent = current ? "Refresh unavailable. Showing the brief from " + stamp(current.as_of) + "." :
      "The decision brief is currently unavailable.";
  } finally {
    refresh.disabled = false;
  }
}

$("brief-refresh").addEventListener("click", load);
void load();
