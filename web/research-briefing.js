"use strict";

const briefing = {
  snapshot: null, pending: false, fetchedAt: 0,
  country: "", countryTrend: "", countryWindow: "all", countryProfiles: new Map(), countryRequests: new Map(), peer: "", macroCountry: null, company: "", companyTrend: "", companyPeriod: "", topic: "", historyDomain: "quantitative",
};

const briefingViews = {
  quantitative: ["Daily analysis", "Economy and sovereign credit", "/research/reports#country-report"],
  news: ["News brief", "Evidence and implications", "/research/insights"],
  prediction: ["Prediction brief", "Strategy and watchlist", "/research/reports#strategy-report"],
};

function briefingLink(label, rawUrl) {
  try {
    const url = new URL(rawUrl, location.origin);
    if (url.origin === location.origin) {
      if (!["/research", "/research/reports", "/research/insights", "/paper"].includes(url.pathname)) return make("span", "", label);
      const link = make("a", "data-link", label);
      link.href = url.pathname + url.search + url.hash;
      return link;
    }
  } catch {
    // Invalid source links are displayed as text.
  }
  return safeLink(label, rawUrl);
}

function briefingLinks(links) {
  const sourcesList = readArray(links).slice(0, 12);
  if (!sourcesList.length) return null;
  const list = make("ul", "report-evidence");
  for (const link of sourcesList) {
    const item = make("li");
    item.append(briefingLink(link.label || link.title || "Source", link.url));
    list.append(item);
  }
  return list;
}

function reportParagraph(parent, text, className = "subtle") {
  if (typeof text === "string" && text) parent.append(make("p", className, text));
}

function renderBriefCards(daily) {
  for (const [view, [title, link, path]] of Object.entries(briefingViews)) {
    const items = readArray(daily?.[view]).slice(0, 4);
    const root = $(view + "-daily-cards");
    root.hidden = !items.length;
    const header = make("div", "daily-brief-head");
    header.append(make("h2", "", title), briefingLink(link + " ↗", path));
    const cards = make("div", "daily-brief-grid");
    for (const entry of items) {
      const block = make("article");
      block.append(make("h3", "", entry.title));
      reportParagraph(block, entry.fact, "");
      reportParagraph(block, entry.interpretation);
      const links = briefingLinks(entry.links);
      if (links) block.append(links);
      cards.append(block);
    }
    root.replaceChildren(header, cards);
  }
}

function updateInsights(items) {
  const root = $("insights-list");
  const needle = $("insight-search").value.trim().toLowerCase();
  const matches = items.filter((insight) => (!briefing.topic || insight.category === briefing.topic) &&
    (!needle || [insight.title, insight.category, insight.fact, insight.interpretation, insight.connection]
      .some((value) => typeof value === "string" && value.toLowerCase().includes(needle))));
  if (!matches.length) {
    showEmpty("insights-list", items.length ? "No insight matches this view." : "No sourced insights are available.");
    return;
  }
  root.replaceChildren(...matches.slice(0, 75).map((insight) => {
    const card = make("article", "panel insight-card");
    card.dataset.severity = insight.severity || "";
    const category = [insight.category, insight.severity].filter(Boolean).map(labelOf).join(" · ");
    reportParagraph(card, category, "caption");
    card.append(make("h2", "", insight.title));
    const statements = make("dl", "insight-detail");
    for (const [label, content] of [["Observed", insight.fact], ["Interpretation", insight.interpretation], ["Connections", insight.connection]]) {
      if (content) statements.append(make("dt", "", label), make("dd", "", Array.isArray(content) ? content.join(" · ") : content));
    }
    card.append(statements);
    const links = briefingLinks(insight.links);
    if (links) card.append(links);
    return card;
  }));
}

function renderInsightControls(items) {
  const topics = [...new Set(items.map((item) => item.category).filter(Boolean))].sort();
  if (!topics.includes(briefing.topic)) briefing.topic = "";
  const options = [{ key: "", name: "All topics" }, ...topics.map((topic) => ({ key: topic, name: labelOf(topic) }))];
  selectControl("insight-topics", "Insight topic", topics.length ? options : [], briefing.topic, (topic) => {
    briefing.topic = topic;
    updateInsights(items);
  });
  updateInsights(items);
}

function indicatorValue(value, unit, signed = false) {
  if (!number(value)) return "—";
  if (!unit || unit === "index" || unit === "index points") return metric(value, "", signed);
  if (unit === "%" || unit === "% of GDP") return metric(value, unit, signed);
  if (Math.abs(value) >= 1e6) return (signed && value > 0 ? "+" : "") + compact.format(value) + " " + unit;
  return metric(value, " " + unit, signed);
}

function reportDate(value) {
  if (typeof value !== "string" || !value) return "—";
  if (/^\d{4}(?:-Q[1-4])?$/.test(value)) return value;
  return /^\d{4}-\d{2}$/.test(value) ? dateText(value, monthYear) : dateText(value);
}

function renderCountryTrend(indicator) {
  const stored = cleanPoints(indicator?.history);
  const horizon = { short: 365, medium: 5 * 365, long: 10 * 365 }[briefing.countryWindow];
  const cutoff = horizon && stored.length ? stored.at(-1).key - horizon * 86400000 : null;
  const points = cutoff === null ? stored : stored.filter((point) => point.key >= cutoff);
  const title = indicator?.label || "Country trend";
  $("country-trend-heading").textContent = title;
  const format = (value) => indicatorValue(value, indicator?.unit);
  const first = points[0];
  const last = points.at(-1);
  const change = points.length > 1 ? last.value - first.value : null;
  renderChart("country-trend", {
    points, title, format, caption: points.length ? pointsCaption(points, format) : "",
    empty: "Historical values for this indicator are unavailable.",
    stats: [[indicator?.latest?.period || "Latest", format(indicator?.latest?.value)],
      [indicator?.prior?.period || "Previous", format(indicator?.prior?.value)],
      ["Change", indicatorValue(indicator?.change, indicator?.change_unit, true)],
      ...(number(change) ? [["Change in selected window", indicatorValue(change, indicator?.change_unit, true)]] : []),
      ...(indicator?.prior_different ? [["Prior distinct level · " + indicator.prior_different.period, format(indicator.prior_different.value)]] : [])],
  });
}

function renderCountryIndicators(country) {
  const rows = readArray(country.indicators);
  renderTable("country-indicators", ["Indicator", "Group", "Basis", "Frequency", "Latest period", "Latest value", "Previous period", "Change", "History", "Source"], rows.map((row) => {
    const details = make("div");
    details.append(make("strong", "", row.label || row.id));
    reportParagraph(details, row.definition);
    return [
      details, row.group, labelOf(row.basis), labelOf(row.frequency), reportDate(row.latest?.period || row.latest?.date), indicatorValue(row.latest?.value, row.unit),
      reportDate(row.prior?.period || row.prior?.date), indicatorValue(row.change, row.change_unit, true),
      sample(row.history_count ?? readArray(row.history).length),
      briefingLink(row.latest?.publisher || row.latest?.source || "Source", row.latest?.url),
    ];
  }), { empty: "No indicators were found for this country.", max: 80 });
}

function renderPoliticalTimeline(country) {
  const rows = readArray(briefing.snapshot?.political_events).filter((row) => row.country === country.code)
    .sort((a, b) => String(b.date_end).localeCompare(String(a.date_end)));
  renderTable("country-politics", ["Date", "Event", "Person", "Role", "Evidence"], rows.map((row) => [
    row.time_precision === "year" ? String(row.date_start).slice(0, 4)
      : row.time_precision === "month" ? String(row.date_start).slice(0, 7) : reportDate(row.date_start),
    row.title || labelOf(row.operation), row.person, labelOf(row.role || ""),
    briefingLink(row.verification === "official_record" ? "Official record" : "Structured secondary source", row.url),
  ]), { empty: "No published political records for this country.", max: 100 });
}

function renderCountryRisk(country, report) {
  const container = $("country-risk");
  const data = country.risk || country.credit_risk || report.risk?.[country.code];
  container.replaceChildren();
  const descriptors = readArray(data).concat(readArray(country.risks));
  if (data && !Array.isArray(data)) {
    if (data.status || data.summary || data.rating) descriptors.push(data);
    descriptors.push(...readArray(data.credit), ...readArray(data.policy));
  }
  if (!descriptors.length) {
    if (country.code) reportParagraph(container, "This snapshot has no comparable sovereign credit rating or market spread for the selected country.");
    return;
  }
  const panel = make("div", "risk-note");
  panel.append(make("h3", "", "Credit and policy risk"));
  for (const row of descriptors.slice(0, 6)) {
    if (typeof row === "string") {
      reportParagraph(panel, row, "");
      continue;
    }
    const label = [row.agency, row.rating, row.outlook, row.as_of ? reportDate(row.as_of) : ""].filter(Boolean).join(" · ");
    reportParagraph(panel, row.title || label, "");
    reportParagraph(panel, row.summary || row.detail || row.fact || row.interpretation);
    const links = briefingLinks(row.links || (row.url ? [{ label: row.source || row.agency || "Source", url: row.url }] : []));
    if (links) panel.append(links);
  }
  container.append(panel);
}

function renderCountryPeers(selected, country) {
  const cohort = selected || {};
  const countryName = country.name || country.code;
  const reference = number(cohort.reference_value) ? [{ country: countryName, value: cohort.reference_value, source: "Reference country", url: cohort.reference_url }] : [];
  const median = number(cohort.peer_median) ? [{ country: "Peer median", value: cohort.peer_median, source: "Same-period peer observations" }] : [];
  const rows = [...reference, ...median, ...readArray(cohort.rows || cohort.peers)];
  const columns = readArray(cohort.columns || cohort.indicators);
  const container = $("country-peers");
  if (rows.length && columns.length && rows.some((row) => row.values || row.indicators)) {
    renderTable("country-peers", ["Country", ...columns.map((col) => col.label || col.name || col.id || col)], rows.map((row) => [
      row.name || row.country || row.country_code || row.code,
      ...columns.map((col) => {
        const raw = row.values?.[col.id || col] ?? row.indicators?.[col.id || col];
        return indicatorValue(raw?.value ?? raw, col.unit || cohort.unit);
      }),
    ]), { max: 12 });
  } else {
    renderTable("country-peers", ["Country", "Period", "Value", "Source"], rows.map((row) => [
      row.name || row.country || row.country_code || row.code,
      reportDate(row.period || row.date || cohort.period), indicatorValue(row.value ?? row.latest?.value, row.unit || cohort.unit),
      row.url || row.latest?.url ? briefingLink(row.source || row.latest?.source || "Source", row.url || row.latest?.url) : row.source,
    ]), { empty: "No comparable same-period observations are available.", max: 12 });
  }
  reportParagraph(container, [
    cohort.period ? "Common period " + reportDate(cohort.period) : "",
    number(cohort.peer_count) ? sample(cohort.peer_count) + " peers with values" : "",
    number(cohort.difference) ? "Reference minus peer median " + indicatorValue(cohort.difference, cohort.unit?.startsWith("%") ? "pp" : cohort.unit, true) : "",
    cohort.method || cohort.note,
  ].filter(Boolean).join(" · "));
}

function countryCohorts(report, country) {
  const values = Array.isArray(report.cohorts) ? report.cohorts : Object.values(report.cohorts || {});
  const relevant = readArray(country.cohorts).length ? country.cohorts : values.filter((cohort) => {
    const reference = cohort.country_code || cohort.reference_country || cohort.focus_country;
    return reference ? reference === country.code : country.code === "UKR";
  });
  return relevant.flatMap((cohort) => {
    const comparisons = readArray(cohort.comparisons).filter((row) => number(row.reference_value) || readArray(row.peers).length);
    if (!comparisons.length && !cohort.comparisons) return [cohort];
    return comparisons.map((comparison) => ({
      ...comparison, method: comparison.method || cohort.method,
      label: [cohort.name || cohort.label, comparison.label].filter(Boolean).join(" · "),
    }));
  });
}

function renderCountryProfile(report, country) {
  const indicators = readArray(country.indicators);
  const trends = indicators.filter((row) => readArray(row.history).length > 1);
  const keyOf = (row) => row.id + ":" + (row.frequency || "");
  if (!trends.some((row) => keyOf(row) === briefing.countryTrend)) briefing.countryTrend = trends[0] ? keyOf(trends[0]) : "";
  const trendOptions = trends.map((row) => ({ key: keyOf(row), name: [row.label || row.id, row.frequency].filter(Boolean).join(" · ") }));
  const timeOptions = [{ key: "all", name: "All history" }, { key: "short", name: "Last year" }, { key: "medium", name: "Last 5 years" }, { key: "long", name: "Last 10 years" }];
  $("country-profile-context").textContent = [country.name, country.region, country.income_group, report.as_of ? reportDate(report.as_of) : ""].filter(Boolean).join(" · ");
  metadata("country-highlights", indicators.filter((row) => row.latest && number(row.latest.value)).slice(0, 5).map((row) => [
    row.label + (row.latest.period ? " · " + row.latest.period : ""), indicatorValue(row.latest.value, row.unit),
  ]));
  selectControl("country-trend-picker", "Country trend indicator", trendOptions, briefing.countryTrend, (key) => {
    briefing.countryTrend = key;
    renderCountryTrend(trends.find((row) => keyOf(row) === key));
  });
  const updateTrend = () => renderCountryTrend(trends.find((row) => keyOf(row) === briefing.countryTrend));
  selectControl("country-trend-period", "Country trend time window", trends.length ? timeOptions : [], briefing.countryWindow, (value) => {
    briefing.countryWindow = value;
    updateTrend();
  });
  updateTrend();
  const options = countryCohorts(report, country);
  const keys = options.map((cohort, index) => ({ key: String(index), name: cohort.label || cohort.indicator_label || cohort.title || "Comparison " + (index + 1) }));
  if (!keys.some((entry) => entry.key === briefing.peer)) briefing.peer = keys[0]?.key || "";
  selectControl("country-peer-picker", "Peer comparison indicator", keys, briefing.peer, (value) => {
    briefing.peer = value;
    renderCountryPeers(options[Number(value)], country);
  });
  renderCountryPeers(options[Number(briefing.peer)], country);
  renderCountryIndicators(country);
  renderCountryRisk(country, report);
  renderPoliticalTimeline(country);
}

async function fetchCountryProfile(code) {
  const query = new URLSearchParams({ country: code });
  const response = await fetch("/api/briefing?" + query, { cache: "no-store", signal: AbortSignal.timeout(18000) });
  if (!response.ok) throw new Error("Country profile unavailable");
  const payload = await response.json();
  const profile = readArray(payload?.country?.countries).find((row) => row.code === code);
  if (!profile) throw new Error("Country profile not found");
  briefing.countryProfiles.set(code, profile);
  return profile;
}

async function loadCountryProfile(report, option) {
  if (!option) return;
  const local = readArray(report.countries).find((row) => row.code === option.code);
  const cached = briefing.countryProfiles.get(option.code);
  if (cached) {
    renderCountryProfile(report, cached);
    return;
  }
  renderCountryProfile(report, local || { name: option.name, code: option.code });
  if (!local) showEmpty("country-highlights", "Loading " + (option.name || option.code) + "…");
  if (!briefing.countryRequests.has(option.code)) {
    const pending = fetchCountryProfile(option.code).finally(() => briefing.countryRequests.delete(option.code));
    briefing.countryRequests.set(option.code, pending);
  }
  try {
    const profile = await briefing.countryRequests.get(option.code);
    if (briefing.country === option.code) renderCountryProfile(report, profile);
  } catch {
    if (!local && briefing.country === option.code) showEmpty("country-highlights", "The selected country profile is temporarily unavailable.");
  }
}

function renderCountryReport(report) {
  report ||= {};
  const countries = readArray(report.countries);
  const index = readArray(report.country_index);
  const available = (index.length ? index : countries).filter((row) => /^[A-Z]{3}$/.test(row.code));
  if (!available.some((row) => row.code === briefing.country)) briefing.country = available.find((row) => row.code === "UKR")?.code || available[0]?.code || "";
  const options = available.map((row) => ({ key: row.code, name: row.name || row.code }));
  selectControl("country-picker", "Country profile", options, briefing.country, (country) => {
    briefing.country = country;
    briefing.countryTrend = "";
    briefing.peer = "";
    void loadCountryProfile(report, available.find((row) => row.code === country));
  });
  const selected = available.find((row) => row.code === briefing.country);
  if (!selected) {
    renderCountryProfile(report, {});
    showEmpty("country-highlights", "No country observations are available.");
  } else {
    void loadCountryProfile(report, selected);
  }
  const limits = $("country-limitations");
  limits.replaceChildren();
  for (const note of readArray(report.limits).slice(0, 5)) reportParagraph(limits, typeof note === "string" ? note : note.detail);
}

function renderMacroForecast(report) {
  const rows = readArray(report?.rows);
  const geographies = new Map();
  for (const row of rows) {
    if (row.country) geographies.set(row.country, row.country_name || row.country);
  }
  const countries = [...geographies].sort(([left, leftName], [right, rightName]) =>
    Number(right === "UKR") - Number(left === "UKR") || leftName.localeCompare(rightName));
  const options = [{ key: "", name: "All countries" }, ...countries.map(([key, name]) => ({ key, name }))];
  if (!options.some((row) => row.key === briefing.macroCountry)) briefing.macroCountry = geographies.has("UKR") ? "UKR" : "";
  $("macro-forecast-method").textContent = [report?.method, report?.status ? labelOf(report.status) : ""].filter(Boolean).join(" · ");

  const draw = () => {
    const selected = rows.filter((row) => !briefing.macroCountry || row.country === briefing.macroCountry);
    const order = new Map(countries.map(([code], index) => [code, index]));
    selected.sort((left, right) => (order.get(left.country) ?? Infinity) - (order.get(right.country) ?? Infinity) ||
      String(left.label || left.indicator).localeCompare(String(right.label || right.indicator)));
    renderTable("macro-forecast-table", ["Country", "Indicator", "Last observed period", "Last observed value", "Forecast period", "Next-period forecast", "Historical error band", "Model", "Model MAE", "Baseline MAE", "Observations / holdout", "Status", "Source"], selected.map((row) => {
      const unit = row.unit;
      const errorUnit = unit?.startsWith("%") ? "pp" : unit;
      const interval = number(row.lower) && number(row.upper)
        ? indicatorValue(row.lower, unit) + " to " + indicatorValue(row.upper, unit)
        : "—";
      const indicator = make("div");
      indicator.append(make("strong", "", row.label || row.indicator));
      reportParagraph(indicator, row.frequency);
      return [
        row.country_name || row.country, indicator, reportDate(row.last_period), indicatorValue(row.last_value, unit),
        reportDate(row.next_period), indicatorValue(row.forecast, unit), interval, labelOf(row.model),
        indicatorValue(row.model_mae, errorUnit), indicatorValue(row.baseline_mae, errorUnit), sample(row.sample_count) + " / " + sample(row.holdout_count),
        labelOf(row.status), row.reference_url ? briefingLink("Observation series ↗", row.reference_url) : "—",
      ];
    }), { empty: "No macroeconomic forecasts are available for this view.", max: 14 });
  };

  selectControl("macro-forecast-country", "Macroeconomic forecast country", countries.length ? options : [], briefing.macroCountry, (country) => {
    briefing.macroCountry = country;
    draw();
  });
  draw();
}

const financialTrends = [
  ["revenue", "Revenue"], ["operating_income", "Operating income"], ["net_income", "Net income"],
  ["debt", "Debt"], ["capex", "Capital expenditure"], ["free_cash_flow", "Free cash flow"], ["price", "Share price"],
];

function money(value, currency) {
  return number(value) ? (Math.abs(value) >= 1e6 ? compact.format(value) : metric(value)) + (currency ? " " + currency : "") : "—";
}

function companyPriceBasis(price) {
  const basis = price?.price_basis;
  return { raw_unadjusted: "Unadjusted close", adjusted_close: "Adjusted close" }[basis] || (basis ? labelOf(basis) : "");
}

function renderCompanyTrend(company, key, period) {
  const name = financialTrends.find(([field]) => field === key)?.[1] || "Company trend";
  const comparable = readArray(company.history).filter((row) => row.period_kind === period).sort((a, b) => String(a.period_end).localeCompare(String(b.period_end)));
  const history = key === "price" ? company.price?.history : comparable.map((row) => ({ date: row.period_end, value: row[key] }));
  const points = cleanPoints(history);
  const format = (value) => money(value, company.currency);
  renderChart("company-trend", {
    points, title: (company.name || company.symbol || "Company") + " " + name,
    format, caption: points.length ? [key === "price" ? companyPriceBasis(company.price) || "Observed price" : labelOf(period), pointsCaption(points, format)].join(" · ") : "",
    empty: "Comparable historical observations are unavailable.",
    stats: [[name, format(key === "price" ? company.price?.value : comparable.at(-1)?.[key])],
      ["Period", reportDate(key === "price" ? company.price?.as_of : comparable.at(-1)?.period_end)]],
  });
}

function renderCompanyProfile(company, report) {
  const values = company.latest || {};
  const ratios = company.ratios || {};
  metadata("company-highlights", [
    ["Company", company.name || ""], ["Fiscal period", reportDate(values.period_end)],
    ["Cash", money(values.cash, company.currency)], ["Net debt", money(ratios.net_debt, company.currency)],
    ["Liabilities", money(values.liabilities, company.currency)],
    ["Construction and purchase commitments" + (values.period_kind ? " · " + labelOf(values.period_kind) : ""), money(values.commitments, company.currency)],
    ...(number(company.annual?.commitments) && values.period_kind !== "annual" ? [["Annual commitments · " + reportDate(company.annual.period_end), money(company.annual.commitments, company.currency)]] : []),
    ["Annual lease commitments · " + reportDate(company.annual?.period_end), money(company.annual?.lease_commitments, company.currency)],
    ["Price basis", companyPriceBasis(company.price)],
    ["Interest coverage", metric(ratios.interest_coverage, "×")], ["Revenue growth", metric(ratios.revenue_growth_pct, "%", true)],
    ["Capex / revenue", metric(ratios.capex_to_revenue_pct, "%")], ["Gross margin", metric(ratios.gross_margin_pct, "%")],
    ["Operating margin", metric(ratios.operating_margin_pct, "%")], ["Operating cash flow", money(values.operating_cash_flow, company.currency)],
    ["Customer financing advances", money(values.customer_financing_advances, company.currency)],
    ["Finance leases", money(values.finance_leases, company.currency)],
    ["Adjusted price return · 30 days", metric(ratios.adjusted_return_30d_pct, "%", true)],
    ["Adjusted price return · 365 days", metric(ratios.adjusted_return_365d_pct, "%", true)],
    ["Free cash flow yield", metric(ratios.fcf_yield_pct, "%")],
  ]);
  const periods = [...new Set(readArray(company.history).map((row) => row.period_kind).filter(Boolean))];
  if (!periods.includes(briefing.companyPeriod)) briefing.companyPeriod = periods.includes(company.latest?.period_kind) ? company.latest.period_kind : periods[0] || "";
  const showTrends = () => {
    const comparable = readArray(company.history).filter((row) => row.period_kind === briefing.companyPeriod);
    const trends = financialTrends.filter(([key]) => key === "price"
      ? readArray(company.price?.history).length > 1
      : comparable.filter((row) => number(row[key])).length > 1);
    if (!trends.some(([key]) => key === briefing.companyTrend)) briefing.companyTrend = trends[0]?.[0] || "";
    selectControl("company-trend-picker", "Company trend measure", trends.map(([key, name]) => ({ key, name })), briefing.companyTrend, (key) => {
      briefing.companyTrend = key;
      renderCompanyTrend(company, key, briefing.companyPeriod);
    });
    renderCompanyTrend(company, briefing.companyTrend, briefing.companyPeriod);
  };
  selectControl("company-period-picker", "Company reporting period", periods.map((key) => ({ key, name: labelOf(key) })), briefing.companyPeriod, (period) => {
    briefing.companyPeriod = period;
    showTrends();
  });
  showTrends();
  const scenarios = readArray(company.scenarios);
  renderTable("company-scenarios", ["Scenario", "Growth assumption", "Price/earnings assumption", "Modeled share value", "Return vs observed price"], scenarios.map((row) => [
    row.name, numericCell(row.growth_pct, "%", true), numericCell(row.target_multiple, "×"),
    money(row.value, company.currency), numericCell(row.return_pct, "%", true),
  ]), { empty: "No valuation scenario has enough comparable inputs for this company." });
  const scenarioView = $("company-scenarios");
  if (scenarios.length) {
    reportParagraph(scenarioView, "Scenario values depend on the displayed growth and earnings-multiple assumptions.");
    reportParagraph(scenarioView, typeof company.valuation_basis === "string" ? company.valuation_basis : company.valuation_basis?.method);
    reportParagraph(scenarioView, report.method);
  }
  const discounted = company.cash_flow_valuation;
  const discountedView = $("company-cash-flow-value");
  discountedView.replaceChildren();
  if (number(discounted?.value)) {
    const assumptions = make("div");
    assumptions.id = "cash-flow-valuation-assumptions";
    discountedView.append(make("h3", "", "Illustrative cash-flow valuation"), assumptions);
    metadata(assumptions.id, [
      ["Value per share", money(discounted.value, company.currency)],
      ["Discount rate", metric(discounted.discount_pct, "%")],
      ["Forecast growth", metric(discounted.growth_pct, "%")],
      ["Terminal growth", metric(discounted.terminal_growth_pct, "%")],
    ]);
    reportParagraph(discountedView, discounted.method);
  }
  const stress = company.debt_stress;
  const stressView = $("company-debt-stress");
  stressView.replaceChildren();
  if (number(stress?.incremental_annual_interest)) {
    stressView.append(make("h3", "", "Borrowing-cost stress scenario"));
    const assumptions = make("div");
    assumptions.id = "debt-stress-assumptions";
    stressView.append(assumptions);
    metadata(assumptions.id, [
      ["Rate shock", metric(stress.rate_shock_pp, " pp", true)],
      ["Assumed debt repricing", metric(stress.assumed_repricing_share_pct, "%")],
      ["Additional annual interest", money(stress.incremental_annual_interest, company.currency)],
    ]);
  }
  const sourcesList = readArray(company.news).slice(0, 5);
  const evidence = $("company-evidence");
  evidence.replaceChildren();
  const links = briefingLinks([
    ...(values.filing_url ? [{ label: "Company filing", url: values.filing_url }] : []),
    ...(company.annual?.filing_url && company.annual.filing_url !== values.filing_url ? [{ label: "Annual filing · " + reportDate(company.annual.period_end), url: company.annual.filing_url }] : []),
    ...(company.price?.url && company.price.source !== "keyless-us-equity" ? [{ label: "Share price source", url: company.price.url }] : []),
    ...sourcesList,
  ]);
  if (links) {
    evidence.append(make("h3", "", "Company evidence"), links);
    for (const note of [values.debt_basis, values.capital_spending_basis, values.commitments_basis || company.annual?.commitments_basis]) reportParagraph(evidence, note);
  }
}

function renderCompanyReport(report) {
  const companies = readArray(report?.companies);
  if (!companies.some((row) => row.symbol === briefing.company)) briefing.company = companies[0]?.symbol || "";
  const coverage = report?.coverage || {};
  $("company-report-context").textContent = [
    number(coverage.company_count) ? sample(coverage.company_count) + " companies" : "",
    number(coverage.filing_count) ? sample(coverage.filing_count) + " filing observations" : "",
    number(coverage.price_count) ? sample(coverage.price_count) + " price series" : "",
    number(coverage.private_price_observations) && coverage.private_price_observations > 0 ? sample(coverage.private_price_observations) + " local price observations" : "",
  ].filter(Boolean).join(" · ");
  const options = companies.map((row) => ({ key: row.symbol, name: [row.symbol, row.name].filter(Boolean).join(" · ") }));
  const switchCompany = (symbol) => {
    if (briefing.company !== symbol) briefing.companyPeriod = "";
    briefing.company = symbol;
    const select = $("company-picker").querySelector("select");
    if (select) select.value = symbol;
    renderCompanyProfile(companies.find((row) => row.symbol === symbol) || {}, report || {});
  };
  selectControl("company-picker", "Company report", options, briefing.company, switchCompany);
  switchCompany(briefing.company);
  renderTable("company-financials", ["Company", "Focus", "Fiscal period", "Revenue", "Operating income", "Net income", "Debt", "Interest expense", "Capex", "Free cash flow", "Price/earnings", "Filing"], companies.map((row) => {
    const filing = row.latest || {};
    const amount = (field) => money(filing[field], row.currency);
    return [
      selectable(row.symbol || row.name, () => {
        switchCompany(row.symbol);
        $("company-picker").querySelector("select")?.focus();
      }),
      typeof row.focus === "string" ? row.focus : row.focus ? "AI infrastructure" : row.sector, reportDate(filing.period_end), amount("revenue"), amount("operating_income"), amount("net_income"),
      amount("debt"), amount("interest_expense"), amount("capex"), amount("free_cash_flow"), numericCell(row.ratios?.pe, "×"),
      filing.filing_url ? briefingLink("Filing · " + reportDate(filing.filed_at), filing.filing_url) : "—",
    ];
  }), { empty: "No comparable filing or price observations are available.", max: 14 });
  const validation = report?.private_price_validation;
  $("company-private-validation").hidden = !readArray(validation?.forecasts).length;
  $("company-private-validation-context").textContent = [validation?.method, validation?.basis].filter(Boolean).join(" ");
  renderTable("company-private-validation-table", ["Series", "Holdout", "Model MAE", "Zero-return MAE"], readArray(validation?.forecasts).map((row) => [
    row.name, sample(row.holdout_count), numericCell(row.model_mae, " pp"), numericCell(row.baseline_mae, " pp"),
  ]), { empty: "More eligible same-basis sessions are needed." });
}

function horizonLabel(item) {
  return [item.label, number(item.horizon_hours) ? sample(item.horizon_hours) + " hours" : ""].filter(Boolean).join(" · ") || "—";
}

function renderStrategyModels(strategy) {
  const selections = readArray(strategy.selection?.by_venue);
  const evaluations = readArray(strategy.evaluation?.by_venue);
  renderTable("strategy-models", ["Venue", "Final result", "Selected method", "Final examples", "Model Brier", "Venue Brier", "Model log loss", "Venue log loss"], evaluations.map((row) => [
    row.source, labelOf(row.status), labelOf(row.selected), sample(row.final_count),
    scoreCell(row.model?.brier_score), scoreCell(row.venue?.brier_score),
    scoreCell(row.model?.log_loss), scoreCell(row.venue?.log_loss),
  ]), { empty: "No model has a final evaluation sample." });
  renderTable("strategy-candidates", ["Venue", "Candidate", "Selection Brier", "Selection log loss", "Train / selection / final", "Selection starts", "Final starts", "Selection result"], selections.flatMap((row) => {
    const candidates = readArray(row.candidates);
    return (candidates.length ? candidates : [{}]).map((candidate) => [
      row.source, labelOf(candidate.model), scoreCell(candidate.brier_score), scoreCell(candidate.log_loss),
      [sample(row.train_count), sample(row.selection_count), sample(row.final_count)].join(" / "),
      reportDate(row.selection_start), reportDate(row.final_start), labelOf(row.selected || row.status),
    ]);
  }), { empty: "No candidate selection scores are available." });
}

function reportMarketLink(title, key, url) {
  if (marketFor(key)) return marketAnchor(title, key);
  return briefingLink(title, url);
}

function renderWatchlist(rows) {
  const root = $("strategy-watchlist");
  if (!rows.length) {
    showEmpty("strategy-watchlist", "No watchlist market passed the available research checks.");
    return;
  }
  const list = make("ul", "feed-list report-watch");
  for (const row of rows.slice(0, 20)) {
    const item = make("li");
    const rank = number(row.rank) ? "#" + row.rank + " " : "";
    const title = make("h3");
    title.append(reportMarketLink(rank + (row.title || row.key || "Market"), row.key, row.url));
    item.append(title);
    reportParagraph(item, [
      row.source, row.category, probability(row.quote), number(row.spread_pp) ? metric(row.spread_pp, " pp spread") : "",
      number(row.volume_24h) ? compact.format(row.volume_24h) + " 24-hour volume" : "",
      row.observed_at ? dateText(row.observed_at, fullTime) + " UTC" : "",
    ].filter(Boolean).join(" · "));
    for (const reason of readArray(row.reasons).slice(0, 5)) reportParagraph(item, reason, "");
    if (row.url && marketFor(row.key)) {
      const links = make("p", "subtle");
      links.append(briefingLink("Open on venue ↗", row.url));
      item.append(links);
    }
    const evidence = briefingLinks(row.evidence);
    if (evidence) item.append(evidence);
    list.append(item);
  }
  root.replaceChildren(list);
}

function renderStrategyReport(strategy) {
  strategy ||= {};
  $("strategy-report-context").textContent = [strategy.method, strategy.status ? labelOf(strategy.status) : ""].filter(Boolean).join(" · ");
  renderStrategyModels(strategy);
  renderTable("strategy-horizons", ["Horizon", "Examples", "Matched to 24h", "Venue Brier", "24h Brier, matched", "Venue log loss", "24h log loss, matched", "Evidence status"], readArray(strategy.horizons).map((row) => [
    horizonLabel(row), sample(row.examples), sample(row.matched_count), scoreCell(row.venue?.brier_score),
    scoreCell(row.paired_daily_venue?.brier_score), scoreCell(row.venue?.log_loss),
    scoreCell(row.paired_daily_venue?.log_loss), labelOf(row.status),
  ]), { empty: "Horizon coverage is not available." });
  renderTable("strategy-factors", ["Asset", "Market", "Venue", "Beta or slope", "Correlation", "Matched sample", "Horizon", "Status"], readArray(strategy.factors?.rows).map((row) => [
    row.asset, reportMarketLink(row.market_title || row.market_key, row.market_key, row.url), row.market_source,
    number(row.slope ?? row.beta) ? [score.format(row.slope ?? row.beta), row.slope_unit].filter(Boolean).join(" ") : "—",
    scoreCell(row.correlation), sample(row.n), horizonLabel(row), labelOf(row.status),
  ]), { empty: "Paired observations are too sparse to display a statistical relationship." });
  reportParagraph($("strategy-factors"), strategy.factors?.method);
  renderPaperStrategy(strategy.paper);
  renderWatchlist(readArray(strategy.watchlist));
}

function renderPaperStrategy(paper) {
  const panel = $("strategy-paper");
  panel.replaceChildren();
  reportParagraph(panel, paper?.status ? labelOf(paper.status) : "No paper backtest is available.");
  const assumptions = paper?.assumptions;
  if (typeof assumptions === "string") reportParagraph(panel, assumptions, "");
  else if (Array.isArray(assumptions)) {
    const notes = make("ul");
    for (const note of assumptions.slice(0, 9)) notes.append(make("li", "", typeof note === "string" ? note : note.detail));
    panel.append(notes);
  } else if (assumptions && typeof assumptions === "object") {
    const notes = make("ul");
    for (const [key, value] of Object.entries(assumptions).slice(0, 10)) {
      if (!["number", "string"].includes(typeof value)) continue;
      const display = key === "stake_fraction" ? metric(value * 100, "%") : key.endsWith("_pp") ? metric(value, " pp") : value;
      notes.append(make("li", "", labelOf(key) + " · " + display));
    }
    panel.append(notes);
  }
  const metrics = paper?.metrics || {};
  const view = make("div");
  view.id = "paper-strategy-metrics";
  panel.append(view);
  metadata(view.id, Object.entries(metrics).filter(([, value]) => number(value)).slice(0, 12).map(([field, value]) => [
    labelOf(field), metric(value, field.endsWith("_pct") ? "%" : field.endsWith("_pp") ? " pp" : "", field.endsWith("_return_pct")),
  ]));
  const ledger = readArray(paper?.ledger);
  const points = cleanPoints(ledger.map((row) => ({ date: row.settled_at, value: row.settled_equity })));
  renderChart("strategy-equity", {
    points, title: "Settled paper equity", format: (value) => metric(value),
    caption: points.length ? "Settled paper equity · " + pointsCaption(points, (value) => metric(value)) : "",
    empty: "No simulated equity path is available.", stats: [["Ending bankroll", metric(metrics.ending_bankroll)], ["Net P&L", metric(metrics.net_pnl, "", true)]],
  });
  renderTable("strategy-ledger", ["Market", "Venue", "Side", "Entry (UTC)", "Settlement (UTC)", "Result", "Net paper units"], [...ledger].reverse().slice(0, 30).map((row) => [
    reportMarketLink(row.title || row.market_key || row.key, row.market_key || row.key, row.url), row.source || row.venue, row.side,
    dateText(row.entry_at, fullTime), dateText(row.settled_at, fullTime), typeof row.won === "boolean" ? (row.won ? "Won" : "Lost") : row.status,
    numericCell(row.net_pnl, "", true),
  ]), { empty: "No qualifying simulated ledger entries." });
  const trials = readArray(paper?.diagnostics?.selection_candidates);
  renderTable("strategy-diagnostics", ["Selection threshold", "Simulated positions", "Net paper units", "Return on stakes", "Drawdown"], trials.map((row) => [
    numericCell(row.threshold_pp, " pp"), sample(row.positions), numericCell(row.net_pnl, "", true), numericCell(row.roi_pct, "%", true), numericCell(row.max_drawdown_pct, "%"),
  ]), { empty: "No threshold diagnostics were recorded." });
}

function renderHistoricalCoverage(history, economies) {
  const rows = readArray(history?.sources);
  $("history-report-method").textContent = history?.method || "";
  const options = Object.keys(briefingViews).map((key) => ({ key, name: labelOf(key) }));
  const frequency = (value) => ({ "60s": "1 minute", "300s": "5 minutes", "1800s": "30 minutes",
    "3600s": "Hourly", "10800s": "3 hours", "43200s": "12 hours", "86400s": "Daily" }[value]
      || (value ? labelOf(value) : "—"));
  const draw = (domain) => {
    briefing.historyDomain = domain;
    renderTable("history-sources", ["Source", "Record type", "Frequency", "Storage", "Rows", "Entities", "First", "Last"],
      rows.filter((row) => row.domain === domain).map((row) => [
        row.source, labelOf(row.kind), frequency(row.frequency),
        row.location || "—",
        sample(row.observations), sample(row.entities), reportDate(row.first), reportDate(row.last),
      ]), { empty: "No retained observations are published for this chapter.", max: 210 });
  };
  selectControl("history-domain", "Historical coverage chapter", options, briefing.historyDomain, draw);
  draw(briefing.historyDomain);
  $("history-country-basis").textContent = economies?.year ? "Ranked by " + economies.year + " nominal GDP in current US dollars." : "";
  renderTable("history-countries", ["Rank", "Economy", "Nominal GDP", "Indicators", "10 consecutive years", "Policy rate observations", "First", "Last"],
    readArray(economies?.rows).map((row) => [
      row.rank, row.name, indicatorValue(row.gdp, "USD"), sample(row.indicators), sample(row.annual_10_years),
      sample(row.policy_rate_history), reportDate(row.first), reportDate(row.last),
    ]), { empty: "An aligned GDP ranking is unavailable.", max: 30 });
}

function renderSectorProfits(raw) {
  const rows = readArray(raw);
  const selected = $("sector-profit-picker").querySelector("select")?.value;
  const choices = rows.map((row) => ({ key: row.key, name: row.sector }));
  const draw = (key) => {
    const industry = rows.find((row) => row.key === key);
    const points = cleanPoints(industry?.history);
    const format = (value) => indicatorValue(value, "bn USD");
    renderChart("sector-profit-chart", { points, title: industry?.sector || "US corporate profits",
      format, caption: points.length ? pointsCaption(points, format) : "",
      empty: "Quarterly sector profits are unavailable." });
  };
  const key = choices.find((row) => row.key === selected)?.key || choices[0]?.key;
  selectControl("sector-profit-picker", "US profit industry", choices, key, draw);
  draw(key);
  renderTable("sector-profit-table", ["Industry", "Latest quarter", "Annualized profits", "Year-over-year change", "Quarters", "Source"],
    rows.map((row) => [row.sector, reportDate(row.latest?.date), indicatorValue(row.latest?.value, "bn USD"),
      indicatorValue(row.change_yoy, "bn USD", true), sample(row.observations), briefingLink("BEA via FRED", row.url)]),
    { empty: "No officially reported industry profits were retained.", max: 30 });
}

function renderBriefing(snapshot) {
  if (briefing.snapshot?.generated_at !== snapshot.generated_at) briefing.countryProfiles.clear();
  briefing.snapshot = snapshot;
  renderBriefCards(snapshot.daily);
  renderCountryReport(snapshot.country);
  renderHistoricalCoverage(snapshot.history, snapshot.country?.major_economies);
  renderSectorProfits(snapshot.sector_profit_history);
  renderMacroForecast(snapshot.macro_forecasts);
  renderCompanyReport(snapshot.company);
  renderStrategyReport(snapshot.strategy);
  renderInsightControls(readArray(snapshot.insights));
  const generated = snapshot.generated_at ? dateText(snapshot.generated_at, fullTime) + " UTC" : "";
  for (const view of ["reports", "insights"]) {
    const message = $(view + "-state");
    if (generated) message.textContent = "As of " + generated;
    else if (!snapshot.country && !snapshot.company && !snapshot.strategy && !readArray(snapshot.insights).length) {
      message.textContent = "Source-backed " + view + " are unavailable.";
    } else {
      message.textContent = "";
    }
  }
}

async function refreshBriefing(force) {
  if (briefing.pending || (!force && Date.now() - briefing.fetchedAt < 300000)) return;
  briefing.pending = true;
  try {
    const response = await fetch("/api/briefing", { cache: "no-store", signal: AbortSignal.timeout(18000) });
    if (!response.ok) throw new Error("Briefing unavailable");
    const payload = await response.json();
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw new Error("Unexpected briefing response");
    renderBriefing(payload);
    briefing.fetchedAt = Date.now();
  } catch {
    if (!briefing.snapshot) renderBriefing({});
    else for (const view of ["reports", "insights"]) $(view + "-state").textContent = "Refresh unavailable. Showing the previous snapshot.";
  } finally {
    briefing.pending = false;
  }
}

window.researchBriefing = {
  refresh: refreshBriefing,
  reconcileMarkets() {
    if (briefing.snapshot?.strategy) renderWatchlist(readArray(briefing.snapshot.strategy.watchlist));
  },
};
$("insight-search").addEventListener("input", () => updateInsights(readArray(briefing.snapshot?.insights)));
void refreshBriefing(false);
