"use strict";

const byId = (id) => document.getElementById(id);
const numbers = new Intl.NumberFormat("uk-UA");
const decimals = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 4 });
const minuteDecimals = new Intl.NumberFormat("uk-UA", { maximumFractionDigits: 6 });
const dateTime = new Intl.DateTimeFormat("uk-UA", { dateStyle: "medium", timeStyle: "short", timeZone: "Europe/Sofia" });
const titles = { kalshi: "Kalshi", polymarket: "Polymarket" };
const labels = {
  ready: "Дані отримано", checked: "Перевірено", verified: "Перевірено", observed: "Є котирування",
  collected: "Дані отримано", sparse: "Є прогалини", timeout: "Тайм-аут", connection_error: "Помилка з’єднання",
  documented: "Документовано", partial: "Часткове покриття", unavailable: "Недоступно",
  blocked: "Доступ закритий", error: "Помилка джерела", empty: "Порожня відповідь",
  no_data: "Даних немає", no_quotes: "Котирувань немає", evaluated: "Оцінено",
  insufficient_sample: "Замало зіставних даних", exploratory: "Ретроспективна оцінка",
  no_holdout_improvement: "Базова модель краща", documented_only: "Документи про лістинг",
  debut_document_only: "Документи про лістинг", daily_bars_verified: "Перевірені денні бари",
  annual: "Річний", year_to_date: "З початку фінансового року", quarter: "Квартальний",
  settlement: "Результат контракту", issuer_report: "Звіт емітента",
};
const regions = {
  "north america": "Північна Америка", "united states": "США", "usa": "США", "us": "США",
  "europe": "Європа", "asia": "Азія", "asia-pacific": "Азія й Тихий океан",
};
const n = (value) => Number.isFinite(value) ? numbers.format(value) : "—";
const dec = (value) => Number.isFinite(value) ? decimals.format(value) : "—";
const minuteDec = (value) => Number.isFinite(value) ? minuteDecimals.format(value) : "—";
const readable = (value) => labels[String(value)] || String(value || "—").replaceAll("_", " ");
const rowsOf = (value) => Array.isArray(value) ? value : [];
const isoDate = (value) => {
  if (!value) return "—";
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const stamp = new Date(value);
  return Number.isNaN(stamp.getTime()) ? String(value) : stamp.toISOString().slice(0, 16).replace("T", " ") + " UTC";
};

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = String(value);
  if (className) node.className = className;
  return node;
}

function external(label, value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password) {
      const node = el("a", label + " ↗");
      node.href = url.href;
      node.target = "_blank";
      node.rel = "noopener noreferrer";
      return node;
    }
  } catch {
    // Source labels remain legible when no verified URL is present.
  }
  return el("span", label);
}

function traces(links) {
  const wrapper = el("span");
  const valid = links.filter(([, url]) => Boolean(url));
  valid.forEach(([label, url], index) => {
    if (index) wrapper.append(" · ");
    wrapper.append(external(label, url));
  });
  return valid.length ? wrapper : "—";
}

function labelBlock(primary, secondary) {
  const holder = el("span");
  holder.append(el("strong", primary || "—"));
  if (secondary) holder.append(el("small", secondary));
  return holder;
}

function table(id, captions, records, empty) {
  const root = byId(id);
  if (!records.length) {
    root.replaceChildren(el("p", empty, "empty"));
    return;
  }
  const wrap = el("div", undefined, "table-wrap");
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", root.closest("section")?.querySelector("h2")?.textContent || "Таблиця");
  const grid = el("table");
  const headings = el("tr");
  for (const title of captions) {
    const header = el("th", title);
    header.scope = "col";
    headings.append(header);
  }
  const header = el("thead");
  header.append(headings);
  const body = el("tbody");
  for (const row of records) {
    const line = el("tr");
    for (const value of row) {
      const cell = el("td");
      cell.append(value instanceof Node ? value : document.createTextNode(String(value ?? "—")));
      line.append(cell);
    }
    body.append(line);
  }
  grid.append(header, body);
  wrap.append(grid);
  root.replaceChildren(wrap);
}

function details(id, notes, refs = []) {
  const root = byId(id);
  const list = el("ul");
  for (const note of rowsOf(notes)) if (typeof note === "string") list.append(el("li", note));
  for (const [label, url] of refs) {
    const item = el("li");
    item.append(external(label, url));
    list.append(item);
  }
  root.replaceChildren(...(list.childElementCount ? [list] : []));
}

function stat(value, label) {
  const item = el("div", undefined, "metric");
  item.append(el("strong", typeof value === "number" ? n(value) : value || "—"), el("p", label));
  return item;
}

function options(id, values, show, paint) {
  const select = byId(id);
  for (const value of values) {
    const option = el("option", show(value));
    option.value = value;
    select.append(option);
  }
  select.addEventListener("change", () => paint(select.value));
  paint(select.value);
}

function regionName(row) {
  const name = row.region || row.country || "";
  return regions[String(name).toLowerCase()] || name;
}

function renderIpo(section) {
  const rows = rowsOf(section.rows);
  byId("ipo-method").textContent = "Ціну розміщення, підтверджену першу угоду та перше спостереження наведено в окремих колонках.";
  options("region", [...new Set(rows.map(regionName).filter(Boolean))].sort(), (name) => name, (region) => {
    table("ipo-table", ["Емітент", "Регіон біржі", "Дебют", "Розміщення", "Перша угода", "Покриття цін", "Джерела"],
      rows.filter((row) => !region || regionName(row) === region).map((row) => [
        labelBlock(row.company || row.issuer || row.name, [row.exchange, row.symbol].filter(Boolean).join(" · ")),
        regionName(row), labelBlock(isoDate(row.listing_date), row.debut_session_basis === "when_issued" ? "Умовні торги (when-issued)" : ""),
        row.offering_price == null ? "—" : [dec(row.offering_price), row.currency].filter(Boolean).join(" "),
        (row.confirmed_first_trade_price ?? row.first_trade_price) == null ? "—" :
          [dec(row.confirmed_first_trade_price ?? row.first_trade_price), row.currency].filter(Boolean).join(" "),
        labelBlock(row.bar_count > 0 ? n(row.bar_count) + " барів" : readable(row.coverage || row.status || "documented"),
          row.first_bar ? [isoDate(row.first_bar), isoDate(row.last_bar)].join(" — ") : row.price_detail),
        traces([["Лістинг", row.listing_url], ["Розміщення", row.offering_url], ["Історія цін", row.price_url],
          ...rowsOf(row.debut_evidence).slice(0, 3).map((item) => [
            { ipo_trade_open: "Відкриття", ipo_trade_close: "Закриття", ipo_listing_quote: "Дебютне котирування" }[item.kind] || "Дебют",
            item.url,
          ])]),
      ]), "Для цього регіону немає перевірених записів.");
  });
  details("ipo-notes", section.limitations);
}

function renderFilings(section) {
  byId("filing-method").textContent = "Лічильники враховують отримані записи. Доступність каталогу показана окремо від отриманих фінансових даних.";
  table("filing-table", ["Джерело", "Охоплення", "Звіти", "Приклад", "Публікація"],
    rowsOf(section.rows).map((row) => [
      labelBlock(row.provider || row.source_provider || row.name || row.id, row.region || row.country),
      readable(row.status), n(row.observations ?? row.records ?? row.statements ?? row.row_count ?? row.count),
      row.example || row.detail || row.period || "—",
      traces([["Джерело", row.url || row.source_url || row.filing_url], ["Опис", row.docs_url]]),
    ]), "Звіти емітентів ще не підтверджені в цьому знімку.");
  const amounts = (amount, currency) => Number.isFinite(amount) ? n(amount) + (currency ? " " + currency : "") : "—";
  table("filing-examples", ["Емітент", "Період", "Виручка", "Операційний прибуток", "Чистий прибуток", "Публікація / документ"],
    rowsOf(section.rows).flatMap((source) => rowsOf(source.samples).map((row) => [
      labelBlock(row.issuer, row.symbol), labelBlock(isoDate(row.period_end), readable(row.period_kind)),
      amounts(row.revenue, row.currency), amounts(row.operating_income, row.currency), amounts(row.net_income, row.currency),
      traces([[row.filed_at || row.released_at || "Документ", row.url]]),
    ])), "У вибірці немає опублікованих прикладів для цього звіту.");
  details("filing-notes", section.limitations);
}

function renderMinute(section) {
  const windows = rowsOf(section.windows || section.rows);
  const aggregate = rowsOf(section.venues);
  byId("minute-method").textContent = "Покриття виміряне за підтвердженими 60-секундними інтервалами. Пропущені хвилини зберігаються як прогалини.";
  byId("venue-metrics").replaceChildren(...aggregate.map((row) =>
    stat(row.verified_minutes ?? row.observations ?? row.count, (titles[row.venue] || row.venue) + " · підтверджені інтервали")));
  options("venue", [...new Set(windows.map((row) => row.venue).filter(Boolean))], (venue) => titles[venue] || venue, (venue) => {
    table("minute-table", ["Контракт / джерело", "Запит", "Перевірені хвилини", "Інші точки", "Перший / останній запис", "Стан"],
      windows.filter((row) => !venue || row.venue === venue).map((row) => [
        traces([[row.title || row.market_key || row.market || row.provider, row.url || row.market_url || row.endpoint]]),
        Number.isFinite(row.requested_minutes) ? n(row.requested_minutes) + " хв" : "—",
        labelBlock(n(row.verified_minutes), Number.isFinite(row.missing_minutes) ? n(row.missing_minutes) + " порожніх хв" : ""), n(row.other_points ?? row.unverified_points),
        [isoDate(row.first || row.earliest), isoDate(row.last || row.latest)].join(" — "),
        labelBlock(readable(row.status), row.basis ? readable(row.basis) : row.note),
      ]), "У вибраному вікні немає підтверджених котирувань.");
  });
  details("minute-notes", section.limitations, [
    ["Polymarket Data API", "https://docs.polymarket.com/api-reference/markets/get-a-tokens-price-history"],
    ["Kalshi Candlesticks", "https://docs.kalshi.com/api-reference/market/get-market-candlesticks"],
  ]);
}

function renderModels(section) {
  const settlement = section.settlement || {};
  const scores = rowsOf(settlement.by_venue);
  const comparison = scores.find((row) => Number.isFinite(row.model?.brier_score) && Number.isFinite(row.venue?.brier_score));
  if (comparison) {
    const graph = el("figure", undefined, "comparison");
    const valued = [
      ["Модель", comparison.model.brier_score],
      [titles[comparison.market_source] || "Ринок", comparison.venue.brier_score],
    ];
    const max = Math.max(...valued.map(([, value]) => value)) * 1.15 || 1;
    for (const [label, value] of valued) {
      const line = el("div", undefined, "comparison-row");
      const meter = el("meter");
      meter.value = value;
      meter.max = max;
      meter.setAttribute("aria-label", label + " · Brier");
      line.append(el("span", label), meter, el("strong", dec(value)));
      graph.append(line);
    }
    graph.append(el("figcaption", "Brier score на тих самих " + n(comparison.scored_count) + " контрактах."));
    byId("settlement-chart").replaceChildren(graph);
  }
  table("settlement-table", ["Платформа", "Навчання / тест", "Brier моделі", "Brier ринку", "Log loss моделі / ринку", "Стан"],
    scores.map((row) => [
      titles[row.market_source] || row.market_source, n(row.train_count) + " / " + n(row.holdout_count),
      dec(row.model?.brier_score), dec(row.venue?.brier_score), dec(row.model?.log_loss) + " / " + dec(row.venue?.log_loss), readable(row.status),
    ]), "Для оцінки потрібні підтверджені результати контрактів і котирування до відсічення.");
  const minute = section.intraday || {};
  table("intraday-table", ["Платформа / база ціни", "Навчання / тест", "Контракти в тесті", "Хвилини без руху", "MAE моделі, в. п.", "MAE незмінної ціни, в. п.", "Стан"],
    rowsOf(minute.rows).map((row) => [
      labelBlock(titles[row.venue] || row.venue, readable(row.basis)), n(row.train_count) + " / " + n(row.holdout_count),
      n(row.holdout_markets), n(row.flat_baseline_observations), minuteDec(row.model_mae_pp), minuteDec(row.baseline_mae_pp), readable(row.status),
    ]), "Замало підтверджених послідовних хвилинних спостережень.");
  const macro = section.macro || {};
  const equity = section.equity || {};
  const news = section.news || {};
  table("other-table", ["Оцінка", "Вибірка", "Результат"], [
    ["Макроекономіка", n(macro.series) + " рядів", n(macro.improved_series) + " із меншою MAE за інерційний прогноз"],
    ["Наступна біржова сесія", n(equity.series_count) + " рядів", dec(equity.model_mae) + " / " + dec(equity.baseline_mae) + " MAE, в. п."],
    ["Новини", n(news.matched_holdout_contracts) + " зіставних контрактів", "Мінімум для порівняння: " + n(news.minimum_matched_holdout)],
    ["Перспективна перевірка", n(section.prospective?.eligible) + " придатних результатів", readable(section.prospective?.status)],
  ], "Оцінки ще недоступні.");
  details("model-notes", [
    "Тест на результат використовує відкладені в часі контракти. Якщо Brier або log loss не поліпшується, базою залишається ринкова ймовірність.",
    "Для хвилинного тесту потрібні три послідовні підтверджені 60-секундні спостереження. Відкладена вибірка починається після навчання. Хвилини одного контракту залежні між собою.",
    "Тести оцінюють прогноз. Паперові спостереження не є виконаними угодами.",
  ]);
}

async function start() {
  const response = await fetch("/data.json", { signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw new Error("snapshot response");
  const payload = await response.json();
  if (payload.schema !== 1 || !payload.generated_at) throw new Error("snapshot schema");
  const stamp = new Date(payload.generated_at);
  if (Number.isNaN(stamp.getTime())) throw new Error("snapshot date");
  byId("snapshot-time").textContent = dateTime.format(stamp) + " · Софія";
  byId("metrics").replaceChildren(
    stat(payload.ipo.totals?.issuers, "перевірені дебюти"),
    stat(payload.filings.totals?.statements, "отримані звіти"),
    stat(payload.minute.totals?.verified_minutes, "підтверджені хвилинні інтервали"),
    stat(payload.models.settlement?.scored_count, "контракти у відкладеній вибірці"),
  );
  renderIpo(payload.ipo);
  renderFilings(payload.filings);
  renderMinute(payload.minute);
  renderModels(payload.models);
}
start().catch(() => {
  byId("snapshot-time").textContent = "Знімок недоступний";
  byId("status").hidden = false;
  byId("status").textContent = "Дані не завантажились. Оновіть сторінку, щоб повторити запит.";
});
