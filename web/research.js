"use strict";

const sections = {
  quantitative: ["Quantitative & Trading", "Follow regional and sector performance, economic releases, commodities and public trading disclosures."],
  news: ["News Analysis", "Follow global coverage and trace stories to companies, people and public trading disclosures."],
  prediction: ["Prediction Analysis", "Compare market-implied probabilities and inspect related prices and headlines."],
};
const state = { payload: null, refreshing: false, asset: "", market: "", region: "" };
const $ = (id) => document.getElementById(id);
const readArray = (value) => Array.isArray(value) ? value : [];
const number = (value) => typeof value === "number" && Number.isFinite(value);
const decimal = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const count = new Intl.NumberFormat();
const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 2 });
const shortDate = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
const fullTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const chartObservers = new Map();
const publicMarketStream = "wss://ws-subscriptions-clob.polymarket.com/ws/market";
const live = {
  watched: new Map(), quotes: new Map(), socket: null, channel: "", alive: 0,
  retry: 1000, heartbeat: 0, reconnect: 0, paint: 0,
};

function make(tag, className = "", copy = "") {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (copy !== "" && copy != null) element.textContent = copy;
  return element;
}

function dateOf(value) {
  if (typeof value !== "string" || !value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function dateText(value, formatter = fullDate) {
  const date = dateOf(value);
  return date ? formatter.format(date) : "—";
}

function metric(value, suffix = "", signed = false) {
  if (!number(value)) return "—";
  return (signed && value > 0 ? "+" : "") + decimal.format(value) + suffix;
}

function probability(value) {
  return number(value) && value >= 0 && value <= 1 ? metric(value * 100, "%") : "—";
}

function safeLink(label, rawUrl, className = "data-link") {
  const text = label || "Untitled";
  try {
    const url = new URL(rawUrl);
    if (url.protocol === "https:" && !url.username && !url.password) {
      const link = make("a", className, text);
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }
  } catch {
    // Invalid source links are displayed as text.
  }
  return make("span", className === "data-link" ? "" : className, text);
}

function showEmpty(id, note) {
  $(id).replaceChildren(make("p", "empty", note));
}

function numericCell(value, suffix = "", signed = false) {
  const direction = signed && number(value) && value !== 0 ? (value > 0 ? " positive" : " negative") : "";
  return make("span", "number" + direction, metric(value, suffix, signed));
}

function method(id, label, content) {
  const details = make("details", "metric-help");
  const button = make("summary", "", "i");
  button.setAttribute("aria-label", label);
  details.append(button, make("p", "", content));
  $(id).replaceChildren(details);
}

function renderTable(id, columns, rows, { empty, max = 24 } = {}) {
  const container = $(id);
  if (!rows.length) {
    showEmpty(id, empty || "No observations available.");
    return;
  }
  const scroller = make("div", "table-wrap");
  scroller.tabIndex = 0;
  scroller.setAttribute("role", "region");
  const headingId = container.closest(".panel")?.getAttribute("aria-labelledby");
  if (headingId) scroller.setAttribute("aria-labelledby", headingId);
  else scroller.setAttribute("aria-label", "Source coverage");
  const table = make("table");
  const heading = make("tr");
  for (const column of columns) {
    const cell = make("th", "", column);
    cell.scope = "col";
    heading.append(cell);
  }
  const head = make("thead");
  head.append(heading);
  const body = make("tbody");
  function appendRows(start, stop) {
    for (const row of rows.slice(start, stop)) {
      const tr = make("tr");
      for (const cell of row) {
        const td = make("td");
        td.append(cell instanceof Node ? cell : document.createTextNode(cell == null ? "—" : cell));
        tr.append(td);
      }
      body.append(tr);
    }
  }
  appendRows(0, max);
  table.append(head, body);
  scroller.append(table);
  container.replaceChildren(scroller);
  if (rows.length > max) {
    const button = make("button", "row-link more", "Show all " + count.format(rows.length) + " rows");
    button.type = "button";
    button.addEventListener("click", () => {
      appendRows(max, rows.length);
      button.remove();
      scroller.focus();
    });
    container.append(button);
  }
}

function renderBars(id, sets, empty) {
  const blocks = [];
  for (const { heading, rows, signed = false } of sets) {
    const values = rows.filter((row) => number(row.value));
    if (!values.length) continue;
    const max = Math.max(...values.map((row) => Math.abs(row.value))) || 1;
    const block = make("section", "breadth");
    if (heading) block.append(make("h3", "", heading));
    for (const row of values.slice(0, 15)) {
      const track = make("div", "bar-track" + (signed ? " split" : ""));
      const direction = row.value < 0 ? "negative" : "positive";
      const fill = make("span", "bar-fill " + direction);
      fill.style.setProperty("--width", Math.abs(row.value) / max * (signed ? 50 : 100) + "%");
      track.setAttribute("aria-hidden", "true");
      track.append(fill);
      const line = make("div", "bar-row");
      const title = make("span", "title", row.name);
      line.append(title, track, numericCell(row.value, row.suffix, signed));
      block.append(line);
    }
    blocks.push(block);
  }
  if (blocks.length) $(id).replaceChildren(...blocks);
  else showEmpty(id, empty);
}

function cleanPoints(history) {
  const points = [];
  for (const { date, value } of readArray(history)) {
    const stamp = dateOf(date);
    if (stamp && number(value)) points.push({ label: shortDate.format(stamp), key: stamp.getTime(), value });
  }
  return points.sort((a, b) => a.key - b.key);
}

function drawSeries(canvas, points, format, bounds) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  if (width < 45) return;
  const density = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = width * density;
  canvas.height = height * density;
  const context = canvas.getContext("2d");
  if (!context) return;
  context.scale(density, density);
  context.font = "11px ui-monospace, monospace";
  const values = points.map((point) => point.value);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const padding = (high - low || Math.abs(high) || 1) * 0.06;
  const domainMin = Math.max(bounds?.[0] ?? -Infinity, low - padding);
  const domainMax = Math.min(bounds?.[1] ?? Infinity, high + padding);
  const left = Math.max(context.measureText(format(domainMin)).width, context.measureText(format(domainMax)).width) + 10;
  const right = width - 8;
  const upper = 12;
  const bottom = height - 23;
  const firstKey = points[0].key;
  const timeRange = points.at(-1).key - firstKey;
  function x(index) {
    if (points.length === 1) return (left + right) / 2;
    const relative = timeRange ? (points[index].key - firstKey) / timeRange : index / (points.length - 1);
    return left + (right - left) * relative;
  }
  const y = (value) => bottom - (bottom - upper) * (value - domainMin) / (domainMax - domainMin);

  context.fillStyle = "#59645d";
  context.strokeStyle = "#dcded3";
  context.textAlign = "right";
  context.textBaseline = "middle";
  for (let tick = 0; tick <= 4; tick += 1) {
    const value = domainMin + (domainMax - domainMin) * tick / 4;
    context.beginPath();
    context.moveTo(left, y(value));
    context.lineTo(right, y(value));
    context.stroke();
    context.fillText(format(value), left - 5, y(value));
  }

  const middle = (left + right) / 2;
  const central = points.reduce((best, _, index) => Math.abs(x(index) - middle) < Math.abs(x(best) - middle) ? index : best, 0);
  const candidates = width > 330 && x(central) - left > 70 && right - x(central) > 70 ? [0, central, points.length - 1] : [0, points.length - 1];
  const labelled = [...new Set(candidates)];
  labelled.forEach((index, labelIndex) => {
    context.textAlign = labelIndex === 0 ? "left" : labelIndex === labelled.length - 1 ? "right" : "center";
    context.fillText(points[index].label, x(index), height - 7);
  });
  const gradient = context.createLinearGradient(0, upper, 0, bottom);
  gradient.addColorStop(0, "#75aa8756");
  gradient.addColorStop(1, "#75aa8706");
  context.beginPath();
  points.forEach((point, index) => {
    if (index === 0) context.moveTo(x(index), y(point.value));
    else context.lineTo(x(index), y(point.value));
  });
  if (points.length > 1) {
    context.lineTo(x(points.length - 1), bottom);
    context.lineTo(x(0), bottom);
    context.closePath();
    context.fillStyle = gradient;
    context.fill();
    context.beginPath();
    points.forEach((point, index) => {
      if (index === 0) context.moveTo(x(index), y(point.value));
      else context.lineTo(x(index), y(point.value));
    });
    context.strokeStyle = "#326547";
    context.lineWidth = 2;
    context.stroke();
  }
  context.beginPath();
  context.arc(x(points.length - 1), y(values.at(-1)), 4, 0, Math.PI * 2);
  context.fillStyle = "#326547";
  context.fill();
}

function renderChart(id, { points, title, caption, empty, format, stats, bounds }) {
  chartObservers.get(id)?.disconnect();
  chartObservers.delete(id);
  if (!points.length) {
    showEmpty(id, empty);
    return;
  }
  const figure = make("figure", "chart");
  const canvas = make("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", title + ". " + caption);
  const figures = make("div", "chart-stats");
  for (const [label, value] of stats) {
    const stat = make("span", "chart-stat", value);
    stat.setAttribute("aria-label", label + " " + value);
    const group = make("div");
    group.append(stat, make("div", "caption", label));
    figures.append(group);
  }
  figure.append(figures, canvas, make("figcaption", "", caption));
  $(id).replaceChildren(figure);
  const render = () => drawSeries(canvas, points, format, bounds);
  const observer = new ResizeObserver(render);
  observer.observe(canvas);
  chartObservers.set(id, observer);
  render();
}

function selectControl(id, label, rows, selected, update) {
  const picker = make("select");
  picker.setAttribute("aria-label", label);
  for (const row of rows) {
    const option = make("option", "", row.name);
    option.value = row.key;
    picker.append(option);
  }
  picker.value = selected;
  picker.addEventListener("change", () => update(picker.value));
  $(id).replaceChildren(rows.length ? picker : "");
}

function selectable(title, update) {
  const button = make("button", "row-link", title);
  button.type = "button";
  button.addEventListener("click", update);
  return button;
}

function assetName(asset) {
  return asset.name || asset.symbol || asset.key;
}

function assetMove(asset, period) {
  const change = asset?.["change_" + period + "_pp"];
  return number(change) ? numericCell(change, " pp", true) : numericCell(asset?.["return_" + period + "_pct"], "%", true);
}

function displayAsset(assets) {
  const asset = assets.find((candidate) => candidate.key === state.asset) || assets[0];
  const points = cleanPoints(asset?.history);
  renderChart("asset-chart", {
    points, title: assetName(asset || {}), empty: "Historical market values will appear after a source collects them.",
    caption: points.length ? [
      pointsCaption(points, (value) => metric(value, asset.unit ? " " + asset.unit : "")),
      asset.price_basis?.replaceAll("_", " "),
    ].filter(Boolean).join(" · ") : "",
    format: (value) => metric(value),
    stats: [
      ["Latest", metric(asset?.latest, asset?.unit ? " " + asset.unit : "")],
      ["1 day", assetMove(asset, "1d").textContent],
      ["30 days", assetMove(asset, "30d").textContent],
      ["200-observation mean", metric(asset?.sma_200, asset?.unit ? " " + asset.unit : "")],
    ],
  });
}

function pointsCaption(points, format) {
  const first = points[0];
  const last = points.at(-1);
  return count.format(points.length) + " displayed observations · " + fullDate.format(first.key) + " to " + fullDate.format(last.key) + " · " + format(first.value) + " to " + format(last.value);
}

function renderQuantitative(quantitative) {
  const assets = [...readArray(quantitative.assets)].sort((a, b) => (readArray(b.history).length > 1) - (readArray(a.history).length > 1));
  const summary = readArray(quantitative.summary).filter((line) => typeof line === "string");
  $("quant-summary").replaceChildren(...(summary.length ? summary : ["Awaiting sufficient recorded observations for the daily brief."]).map((line) => make("li", "", line)));
  const assetOptions = assets.map((asset) => ({ key: asset.key, name: assetName(asset) }));
  if (!assetOptions.some((entry) => entry.key === state.asset)) state.asset = assetOptions[0]?.key || "";
  const switchAsset = (value) => {
    state.asset = value;
    const picker = $("asset-controls").querySelector("select");
    if (picker) picker.value = value;
    displayAsset(assets);
  };
  selectControl("asset-controls", "Market trend series", assetOptions, state.asset, switchAsset);
  displayAsset(assets);
  const breadth = (rows) => readArray(rows).map((row) => ({
    name: row.name + (number(row.count) ? " (" + count.format(row.count) + ")" : ""),
    value: row.return_1d_pct, suffix: "%",
  }));
  renderBars("sector-breadth", [
    { heading: "Sectors", signed: true, rows: breadth(quantitative.sectors) },
  ], "Sector averages need sufficient price observations.");
  renderBars("region-breadth", [
    { heading: "Regions", signed: true, rows: breadth(quantitative.regions) },
  ], "No regional averages available.");
  const assetRows = [...assets].sort((a, b) => String(b.observed_at || "").localeCompare(String(a.observed_at || ""))).map((row) => [
    selectable(assetName(row), () => {
      switchAsset(row.key);
      $("asset-controls").querySelector("select")?.focus({ preventScroll: true });
      $("asset-chart").scrollIntoView({ block: "nearest" });
    }),
    row.source, row.region || row.sector || "—", dateText(row.observed_at),
    numericCell(row.latest, row.unit ? " " + row.unit : ""), assetMove(row, "1d"),
    assetMove(row, "30d"), assetMove(row, "252d"), numericCell(row.sma_20), numericCell(row.sma_50), numericCell(row.sma_200),
    number(row.volatility_30d_pp) ? numericCell(row.volatility_30d_pp, " pp") : numericCell(row.volatility_30d_pct, "%"),
    row.regime,
  ]);
  const benchmarks = Array.isArray(quantitative.benchmarks)
    ? quantitative.benchmarks
    : assets.filter((row) => ["index", "benchmark"].includes(row.asset_class || row.kind));
  renderTable("benchmarks", ["Index", "As of", "Level", "1 day", "30 days"], benchmarks.map((row) => [
    assetName(row), dateText(row.observed_at), numericCell(row.latest), numericCell(row.return_1d_pct, "%", true), numericCell(row.return_30d_pct, "%", true),
  ]), { empty: "No index benchmark observations available.", max: 10 });
  const curve = readArray(quantitative.yield_curve).filter((row) => row.maturity && number(row.yield_pct));
  const lastCurve = curve.at(-1);
  renderChart("yield-curve", {
    points: curve.map((row) => ({ label: row.maturity, value: row.yield_pct })),
    title: "Treasury yields by maturity", format: (value) => metric(value, "%"),
    caption: lastCurve ? "As of " + dateText(lastCurve.observed_at) + " · " + curve.map((row) => row.maturity + " " + metric(row.yield_pct, "%")).join(" · ") : "",
    empty: "No Treasury yield curve available.",
    stats: curve.length ? [[curve[0].maturity, metric(curve[0].yield_pct, "%")], [lastCurve.maturity, metric(lastCurve.yield_pct, "%")]] : [],
  });
  renderTable("asset-table", ["Series", "Source", "Region or sector", "As of", "Latest", "1 day", "30 days", "252 days", "SMA 20", "SMA 50", "SMA 200", "30-day vol.", "Trend"], assetRows);
  if (number(quantitative.asset_count) && quantitative.asset_count > assetRows.length) {
    $("asset-table").append(make("p", "caption", count.format(assetRows.length) + " displayed series from " + count.format(quantitative.asset_count) + " analyzed."));
  }
  renderValuations(quantitative.valuations);
  renderTable("asset-correlations", ["Series A", "Series B", "Correlation", "Matched days"], readArray(quantitative.correlations).map((row) => [
    row.left_name || row.left || row.a, row.right_name || row.right || row.b,
    numericCell(row.correlation ?? row.r), row.sample_size ?? row.samples ?? row.n,
  ]), { empty: "No correlations meet the overlap requirements.", max: 10 });
  renderDisclosures(quantitative.disclosures);
}

function renderValuations(rows) {
  function currency(value, code) {
    return number(value) ? metric(value) + (code ? " " + code : "") : "—";
  }
  renderTable("valuations", [
    "Company / filing", "Filed", "Latest price", "EPS", "P/E", "Book/share", "P/B", "Revenue", "Operating margin", "Net margin", "Reference P/E", "Low", "Base", "High", "Base vs price", "Evidence",
  ], readArray(rows).map((row) => {
    const company = make("div");
    company.append(safeLink(row.company || row.symbol, row.filing_url), make("p", "subtle", [row.symbol, row.fiscal_year && "FY " + row.fiscal_year].filter(Boolean).join(" · ")));
    const price = make("div");
    price.append(currency(row.price, row.currency), make("p", "subtle", dateText(row.price_as_of)));
    const basis = make("div");
    basis.append(make("span", "", String(row.valuation_status || "—").replaceAll("_", " ")));
    if (row.relative_to_range) basis.append(make("p", "subtle", "Price " + row.relative_to_range.replaceAll("_", " ")));
    if (row.reference_basis === "sector_peers" && number(row.peer_count)) basis.append(make("p", "subtle", count.format(row.peer_count) + " sector peers"));
    if (row.reference_basis === "illustrative_15x") basis.append(make("p", "subtle", "Illustrative 15× multiple"));
    if (number(row.mentions)) basis.append(make("p", "subtle", count.format(row.mentions) + " linked mentions"));
    return [
      company, dateText(row.filed_at), price, currency(row.eps, row.currency), numericCell(row.pe_ratio, "×"),
      currency(row.book_value_per_share, row.currency), numericCell(row.price_to_book, "×"),
      number(row.revenue) ? [compact.format(row.revenue), row.currency].filter(Boolean).join(" ") : "—",
      numericCell(row.operating_margin_pct, "%"), numericCell(row.net_margin_pct, "%"), numericCell(row.reference_multiple, "×"),
      currency(row.low_value, row.currency), currency(row.base_value, row.currency), currency(row.high_value, row.currency),
      numericCell(row.upside_pct, "%", true), basis,
    ];
  }), { empty: "Valuation requires filed fundamentals and matching market observations.", max: 12 });
}

function renderDisclosures(rows) {
  renderTable("disclosures", ["Person or reporter", "Company / issuer", "Reported activity", "Published"], readArray(rows).map((row) => [
    safeLink(row.person || row.reporter || row.filer || row.name || row.role || row.source, row.url || row.filing_url),
    row.company || row.symbol || row.issuer, row.transaction_type || row.form || row.role, dateText(row.published_at || row.observed_at),
  ]), { empty: "No public disclosures available in the current snapshot.", max: 10 });
}

function tags(values) {
  const valid = readArray(values).map((item) => typeof item === "string" ? item : item?.name || item?.label).filter(Boolean);
  if (!valid.length) return null;
  const container = make("div", "tags");
  for (const item of [...new Set(valid)].slice(0, 8)) container.append(make("span", "tag", item));
  return container;
}

function totalsBy(rows, labelFor) {
  const totals = new Map();
  for (const row of rows) {
    const label = labelFor(row);
    if (label) totals.set(label, (totals.get(label) || 0) + 1);
  }
  return [...totals].map(([name, value]) => ({ name, value })).sort((a, b) => b.value - a.value || a.name.localeCompare(b.name));
}

function articleList(id, articles) {
  const list = make("ul", "feed-list");
  for (const article of articles.slice(0, 30)) {
    const entry = make("li");
    entry.append(
      safeLink(article.title || "Untitled headline", article.url, "data-link news-title"),
      make("p", "subtle", [article.source, article.region, dateText(article.published_at, fullTime)].filter(Boolean).join(" · ")),
    );
    if (article.summary) entry.append(make("p", "subtle", String(article.summary).slice(0, 280)));
    const labels = tags([...readArray(article.entities), ...readArray(article.topics)]);
    if (labels) entry.append(labels);
    const filings = readArray(article.disclosures);
    if (filings.length) {
      const links = make("p", "credit subtle", "Related disclosures ");
      filings.slice(0, 3).forEach((filing, index) => {
        if (index > 0) links.append(" · ");
        links.append(safeLink(filing.person || filing.company || filing.source, filing.url || filing.filing_url));
      });
      entry.append(links);
    }
    list.append(entry);
  }
  $(id).replaceChildren(list);
  if (!articles.length) showEmpty(id, "No collected headlines available in this view.");
  else if (articles.length > 30) $(id).append(make("p", "caption", "Showing the 30 latest of " + count.format(articles.length) + " matching headlines."));
}

function renderNews(news) {
  const articles = readArray(news.articles);
  const regions = totalsBy(articles, (article) => article.region || "Unspecified");
  const regionOptions = [{ key: "", name: "All regions" }, ...regions.map((row) => ({ key: row.name, name: row.name }))];
  if (!regionOptions.some((entry) => entry.key === state.region)) state.region = "";
  const filtered = () => state.region ? articles.filter((article) => (article.region || "Unspecified") === state.region) : articles;
  selectControl("news-controls", "Headline source region", articles.length ? regionOptions : [], state.region, (region) => {
    state.region = region;
    articleList("headlines", filtered());
  });
  articleList("headlines", filtered());
  renderBars("news-regions", [{ rows: regions }], "Regional coverage appears after publication metadata is collected.");
  const entities = articles.flatMap((article) => readArray(article.entities));
  renderBars("entities", [{
    rows: totalsBy(entities, (entity) => typeof entity === "string" ? entity : entity?.name || entity?.label),
  }], "No known entities matched to collected headlines.");
  renderTable("people-table", ["Name", "Roles", "Companies", "Disclosures", "Latest filing"], readArray(news.people).map((person) => [
    person.person, readArray(person.roles).join(" · ") || "—", readArray(person.companies).join(" · ") || "—",
    number(person.disclosure_count) ? count.format(person.disclosure_count) : "—", dateText(person.latest_filed_at),
  ]), { empty: "No associated people or public filings available.", max: 12 });
}

function renderMarketChart(markets) {
  const market = markets.find((row) => row.key === state.market) || markets[0];
  const points = cleanPoints(market?.history).filter((point) => point.value >= 0 && point.value <= 1);
  renderChart("odds-chart", {
    points, title: market?.title, format: (value) => metric(value * 100, "%"), bounds: [0, 1],
    caption: points.length ? pointsCaption(points, probability) : "",
    empty: "Recorded probability histories appear here when the venue exposes them.",
    stats: [["Latest", probability(market?.latest_probability)], ["1-day move", metric(market?.change_1d_pp, " pp", true)]],
  });
  const related = readArray(market?.news);
  const context = $("market-context");
  if (!market) {
    context.replaceChildren();
    return;
  }
  const heading = make("h3", "", "Market details");
  const label = make("p", "", "");
  label.append(safeLink(market.title || market.key, market.url));
  const publication = make("p", "subtle", [market.source, market.category, market.outcome, market.quote_status, dateText(market.observed_at, fullTime)].filter(Boolean).join(" · "));
  const children = [heading, label, publication];
  if (related.length) {
    const links = make("ul", "feed-list");
    for (const item of related.slice(0, 5)) {
      const entry = make("li");
      entry.append(safeLink(item.title, item.url), make("p", "subtle", [item.source, item.relationship, dateText(item.published_at)].filter(Boolean).join(" · ")));
      links.append(entry);
    }
    children.push(make("h3", "", "Related headlines"), links);
  }
  context.replaceChildren(...children);
}

function renderPrediction(prediction) {
  const markets = [...readArray(prediction.markets)].sort((a, b) => (readArray(b.history).length > 1) - (readArray(a.history).length > 1));
  const marketOptions = markets.map((market) => ({ key: market.key, name: market.title || market.key }));
  if (!marketOptions.some((entry) => entry.key === state.market)) state.market = marketOptions[0]?.key || "";
  const switchMarket = (value) => {
    state.market = value;
    const select = $("odds-controls").querySelector("select");
    if (select) select.value = value;
    renderMarketChart(markets);
    watchMarketQuotes(markets);
  };
  selectControl("odds-controls", "Prediction market history", marketOptions, state.market, switchMarket);
  renderMarketChart(markets);
  watchMarketQuotes(markets);
  const composition = prediction.fragmentation || {};
  const counts = (rows) => readArray(rows).map((row) => ({ name: row.name, value: row.count }));
  renderBars("prediction-mix", [
    { heading: "Venues", rows: composition.sources ? counts(composition.sources) : totalsBy(markets, (market) => market.source) },
    { heading: "Topics", rows: composition.categories ? counts(composition.categories) : totalsBy(markets, (market) => market.category) },
    { heading: "Quote bands", rows: counts(composition.probability_buckets) },
  ], "No scoped prediction markets were collected in this snapshot.");
  if (number(composition.provider_hhi)) {
    const details = ["Venue concentration (HHI) " + metric(composition.provider_hhi)];
    if (number(composition.unquoted)) details.push(count.format(composition.unquoted) + " without a quote");
    $("prediction-mix").append(make("p", "caption", details.join(" · ")));
  }
  renderTable("market-table", ["Market", "Venue", "Topic", "Probability", "1-day move", "Quote status", "As of"], markets.map((market) => [
    selectable(market.title || market.key, () => {
      switchMarket(market.key);
      $("odds-controls").querySelector("select")?.focus({ preventScroll: true });
      $("odds-chart").scrollIntoView({ block: "nearest" });
    }),
    market.source, market.category, probability(market.latest_probability), numericCell(market.change_1d_pp, " pp", true), market.quote_status, dateText(market.observed_at, fullTime),
  ]));
  if (number(prediction.market_count) && prediction.market_count > markets.length) {
    $("market-table").append(make("p", "caption", count.format(markets.length) + " displayed markets from " + count.format(prediction.market_count) + " analyzed."));
  }
  const baseline = prediction.baseline_evaluation || {};
  const scoreRows = readArray(baseline.by_venue);
  renderTable("prediction-baseline", ["Venue", "Settled", "Eligible quotes", "Brier score", "Log loss"], scoreRows.map((row) => [
    row.source, row.resolved_contracts, row.scored_contracts, numericCell(row.brier_score), numericCell(row.log_loss),
  ]), { empty: "Awaiting verified settlements and quotes captured before the cutoff." });
  if (number(baseline.minimum_scored_contracts)) {
    $("prediction-baseline").append(make("p", "caption", "The quote must have been available at least " + baseline.horizon_hours
      + " hours before settlement. Scores appear after " + baseline.minimum_scored_contracts + " eligible contracts. Lower scores indicate smaller forecast errors."));
  }
  renderTable("prediction-relations", ["Prediction market", "Asset", "Correlation", "Slope", "Asset lead (days)", "Matched days"], readArray(prediction.relationships).map((row) => [
    row.market_title || row.market_key, row.asset || row.asset_key, numericCell(row.correlation),
    number(row.slope) ? metric(row.slope) + (row.slope_unit ? " " + row.slope_unit : "") : "—", row.lag_days, row.sample_size,
  ]), { empty: "Prediction and asset histories need sufficient overlap to estimate cross-market signals.", max: 15 });
}

function liveNumber(raw) {
  if (typeof raw === "string" && !/^\d+(?:\.\d+)?$/.test(raw)) return null;
  if (!number(raw) && typeof raw !== "string") return null;
  const value = Number(raw);
  return value >= 0 && value <= 1 ? value : null;
}

function readQuote(event) {
  if (!event || !live.watched.has(event.asset_id)) return;
  const time = typeof event.timestamp === "string" && /^\d{13}$/.test(event.timestamp) ? Number(event.timestamp) : event.timestamp;
  if (!number(time) || time <= 0 || time > Date.now() + 300000) return;
  const observations = live.quotes.get(event.asset_id) || {};
  if (event.event_type === "best_bid_ask") {
    const bid = liveNumber(event.best_bid);
    const ask = liveNumber(event.best_ask);
    if (bid === null || ask === null || bid > ask || time <= (observations.midpoint?.time ?? 0)) return;
    const value = (bid + ask) / 2;
    const prior = observations.midpoint?.value;
    observations.midpoint = { value, time, change: number(prior) ? (value - prior) * 100 : null, spread: (ask - bid) * 100 };
  } else if (event.event_type === "last_trade_price") {
    const value = liveNumber(event.price);
    if (value === null || time <= (observations.trade?.time ?? 0)) return;
    observations.trade = { value, time };
  } else {
    return;
  }
  live.quotes.set(event.asset_id, observations);
  if (!live.paint) live.paint = setTimeout(paintMarketQuotes, 350);
}

function paintMarketQuotes() {
  clearTimeout(live.paint);
  live.paint = 0;
  if (!live.watched.size) {
    $("live-odds").replaceChildren();
    return;
  }
  const time = new Intl.DateTimeFormat(undefined, { timeStyle: "medium", timeZone: "UTC" });
  renderTable("live-odds", ["Market", "Outcome", "Last midpoint", "Midpoint move", "Spread", "Last trade", "Last message (UTC)"], [...live.watched].map(([id, market]) => {
    const quote = live.quotes.get(id);
    const timestamp = Math.max(quote?.midpoint?.time || 0, quote?.trade?.time || 0);
    return [
      market.title || market.key, market.outcome,
      probability(quote?.midpoint?.value), numericCell(quote?.midpoint?.change, " pp", true),
      numericCell(quote?.midpoint?.spread, " pp"), probability(quote?.trade?.value), timestamp ? time.format(timestamp) : "—",
    ];
  }));
}

function closeMarketStream() {
  clearInterval(live.heartbeat);
  clearTimeout(live.reconnect);
  clearTimeout(live.paint);
  live.heartbeat = live.reconnect = live.paint = 0;
  const socket = live.socket;
  live.socket = null;
  if (socket && socket.readyState < WebSocket.CLOSING) socket.close();
}

function connectMarketStream() {
  if (!live.watched.size || $("prediction").hidden || document.hidden) return;
  $("quote-status").textContent = "Connecting to the public Polymarket feed…";
  let socket;
  try {
    socket = new WebSocket(publicMarketStream);
  } catch {
    $("quote-status").textContent = "The browser could not open the public quote feed.";
    return;
  }
  live.socket = socket;
  live.alive = Date.now();
  live.heartbeat = setInterval(() => {
    if (socket !== live.socket) return;
    if (Date.now() - live.alive > 30000) socket.close();
    else if (socket.readyState === WebSocket.OPEN) socket.send("PING");
  }, 10000);

  socket.addEventListener("open", () => {
    if (socket !== live.socket) return;
    socket.send(JSON.stringify({ assets_ids: [...live.watched.keys()], type: "market", custom_feature_enabled: true, initial_dump: false }));
    $("quote-status").textContent = "Connected · Watching " + live.watched.size + (live.watched.size === 1 ? " active outcome." : " active outcomes.");
  });
  socket.addEventListener("message", ({ data }) => {
    if (socket !== live.socket || typeof data !== "string" || data.length > 200000) return;
    if (data === "PONG") {
      live.alive = Date.now();
      live.retry = 1000;
      return;
    }
    try {
      const events = JSON.parse(data);
      for (const event of Array.isArray(events) ? events : [events]) readQuote(event);
      live.alive = Date.now();
      live.retry = 1000;
    } catch {
      // Ignore malformed public-stream frames.
    }
  });
  socket.addEventListener("close", () => {
    if (socket !== live.socket) return;
    closeMarketStream();
    $("quote-status").textContent = "Feed disconnected. Reconnecting; displayed quotes are the last received.";
    live.reconnect = setTimeout(connectMarketStream, live.retry);
    live.retry = Math.min(live.retry * 2, 30000);
  });
}

function syncMarketStream() {
  if ($("prediction").hidden || document.hidden) {
    closeMarketStream();
    live.quotes.clear();
    return;
  }
  if (!live.watched.size) {
    $("quote-status").textContent = "No active Polymarket outcomes with live quote coverage.";
    return;
  }
  if (typeof WebSocket !== "function") {
    $("quote-status").textContent = "Live WebSocket quotes are unavailable in this browser.";
    return;
  }
  if (!live.socket && !live.reconnect) {
    paintMarketQuotes();
    connectMarketStream();
  }
}

function watchMarketQuotes(markets) {
  const preferred = markets.find((row) => row.key === state.market);
  const watched = new Map();
  for (const market of preferred ? [preferred, ...markets] : markets) {
    if (String(market.source).toLowerCase() !== "polymarket" || typeof market.asset_id !== "string" || !/^[1-9][0-9]{0,77}$/.test(market.asset_id) || watched.has(market.asset_id)) continue;
    watched.set(market.asset_id, market);
    if (watched.size === 8) break;
  }
  const channel = [...watched.keys()].sort().join(",");
  if (channel !== live.channel) {
    closeMarketStream();
    live.channel = channel;
    live.retry = 1000;
    for (const id of live.quotes.keys()) {
      if (!watched.has(id)) live.quotes.delete(id);
    }
  }
  live.watched = watched;
  paintMarketQuotes();
  syncMarketStream();
}

function renderCoverage(rows) {
  renderTable("coverage-table", ["Source", "Chapter", "Latest attempt", "Rows", "Updated (UTC)", "Detail"], readArray(rows).map((row) => [
    row.name || row.source, row.domain, row.status, number(row.rows) ? count.format(row.rows) : "—", dateText(row.updated_at, fullTime), row.detail,
  ]), { empty: "No collection status available.", max: 16 });
}

function showChapter() {
  const hash = location.hash.slice(1);
  const chapter = Object.hasOwn(sections, hash) ? hash : "quantitative";
  const [title, description] = sections[chapter];
  $("page-title").textContent = title;
  $("page-description").textContent = description;
  document.title = title + " · Polymarket Research";
  for (const key of Object.keys(sections)) $(key).hidden = chapter !== key;
  for (const link of document.querySelectorAll(".sections a")) {
    if (link.hash === "#" + chapter) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  syncMarketStream();
}

function render(snapshot) {
  const status = String(snapshot.status || "").toLowerCase();
  const headline = {
    ok: "Research data loaded", ready: "Research data loaded", partial: "Partial coverage",
    empty: "Awaiting records", unconfigured: "Storage unavailable", unavailable: "Snapshot unavailable", error: "Snapshot unavailable",
  }[status] || "Research snapshot";
  $("feed-light").className = "signal" + (["ok", "ready"].includes(status) ? " ready" : ["error", "unavailable"].includes(status) ? " error" : "");
  $("feed-state").textContent = headline;
  const updated = snapshot.updated_at || snapshot.generated_at;
  const storage = typeof snapshot.storage === "string" ? snapshot.storage : snapshot.storage?.backend;
  $("feed-time").textContent = [storage, updated ? dateText(updated, fullTime) + " UTC" : "No recorded refresh"].filter(Boolean).join(" · ");
  $("snapshot-date").hidden = !updated;
  if (updated) $("snapshot-date").textContent = dateText(updated, fullDate) + " UTC";
  const notice = $("notice");
  notice.hidden = ["ok", "ready"].includes(status);
  if (!notice.hidden) {
    const message = {
      partial: "Some sources have gaps. Open Source coverage to check the latest collection attempts.",
      empty: "Waiting for collected observations. Open Source coverage to check collection status.",
      unconfigured: "Research storage is unavailable. Source coverage will appear when the dashboard can read a snapshot.",
      unavailable: "The dashboard could not read a research snapshot.",
      error: "The dashboard could not read a research snapshot.",
    }[status];
    notice.textContent = message || "Review Source coverage for the latest collection status.";
  }
  renderQuantitative(snapshot.quantitative || {});
  renderNews(snapshot.news || {});
  renderPrediction(snapshot.prediction || {});
  renderCoverage(snapshot.coverage);
}

async function refresh(manual) {
  if (state.refreshing || (!manual && document.hidden)) return;
  state.refreshing = true;
  $("refresh").disabled = true;
  try {
    const response = await fetch("/api/research", { cache: "no-store", signal: AbortSignal.timeout(18000) });
    if (!response.ok) throw new Error("Dashboard request failed");
    const snapshot = await response.json();
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot)) throw new Error("Unexpected research snapshot");
    render(snapshot);
    state.payload = snapshot;
  } catch {
    if (!state.payload) render({ status: "error" });
    else {
      $("feed-light").className = "signal error";
      $("feed-state").textContent = "Refresh unavailable";
      $("notice").hidden = false;
      $("notice").textContent = "The latest refresh failed. Showing the previous snapshot.";
    }
  } finally {
    state.refreshing = false;
    $("refresh").disabled = false;
  }
}

method("benchmark-method", "How index benchmarks are compared", "Levels and returns are shown in each source's native terms. Index returns are percentage changes over the displayed observation window. Currency-adjusted and dividend-inclusive returns require source coverage for those measures.");
method("yield-method", "How to read the yield curve", "Each point gives the reported government yield for a maturity. The long-minus-short spread describes the slope of the curve. Use the observation date before comparing it with other markets.");
method("breadth-method", "How market breadth is calculated", "Each covered listing has equal weight in its group's average daily change. Coverage counts indicate how many listings contributed. Advancers and decliners count positive and negative changes.");
method("correlation-method", "How correlation is calculated", "Pearson correlation ranges from −1 to +1 and measures linear association among matched observations. The matched-day count shows the sample size.");
method("valuation-method", "How company valuation scenarios are calculated", "P/E is price divided by earnings per share. P/B is price divided by book value per share. The base scenario uses the median sector peer P/E when at least three eligible peers qualify. Otherwise it uses an illustrative 15× P/E. Low and high scenarios are 20% below and above base. Base vs price compares the scenario with the market price.");
method("trend-method", "How average, trend and volatility measures are calculated", "SMA is the simple average of the last 20, 50 or 200 recorded values. Trend uses the order of the current level and moving averages. Volatility uses the dispersion of recent changes and is annualized for daily series. Blank fields indicate insufficient data.");
method("stream-method", "How live quotes are interpreted", "The midpoint averages best bid and ask. Spread is ask minus bid. The midpoint move compares successive quotes during this view. The last trade is a separate observed market price. The historical chart uses the research snapshot.");
method("mix-method", "How market concentration is calculated", "Venue concentration uses the sum of squared venue shares among tracked markets. It is near one when most tracked markets come from one venue. Quote bands use each market’s latest observed implied probability.");
method("lag-method", "How prediction relationships are calculated", "Aligned daily price changes and probability changes estimate association. A positive lead means the asset change was observed before the prediction change. Slope describes the size of the fitted relationship in the units shown.");

document.addEventListener("visibilitychange", syncMarketStream);
window.addEventListener("pagehide", closeMarketStream);
window.addEventListener("pageshow", syncMarketStream);
window.addEventListener("hashchange", showChapter);
for (const link of document.querySelectorAll(".sections a")) {
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    history.pushState(null, "", link.hash);
    showChapter();
    $("content").scrollIntoView({ block: "start" });
  });
}
window.addEventListener("popstate", showChapter);
$("refresh").addEventListener("click", () => refresh(true));
const legacySections = new Set(["overview", "contract", "daily-bets", "bets", "news", "events", "intelligence", "model-progress", "categories", "details", "learning", "agents"]);
const previousQuery = new URLSearchParams(location.search).get("page");
const previousHash = location.hash.slice(1);
if (location.pathname === "/" && (legacySections.has(previousQuery) || (legacySections.has(previousHash) && !Object.hasOwn(sections, previousHash)))) {
  location.replace("/paper" + location.search + location.hash);
} else {
  showChapter();
  refresh(false);
}
setInterval(() => {
  if (!document.activeElement?.closest(".chapter, .coverage")) refresh(false);
}, 60000);
