# Global Prediction Research Engine

A research dashboard and PostgreSQL pipeline for answering three questions. What is changing in the economy and financial markets? Which public reports and news explain the context? How have prediction-market prices moved alongside those changes?

The active scope is macroeconomics, politics, stocks and trade. The engine consumes public information for research, backtesting and paper trading. Public-data collectors do not require a model provider. The optional OpenAI research assistant reviews evidence and answers dashboard questions.

## Dashboard

- **Quantitative & Trading** shows daily breadth, sector and regional moves, equity and commodity trends, benchmarks, volatility, moving averages, a Treasury curve, public disclosures and company valuations. Equity and trading coverage focuses on North America, Europe and Asia. Economic coverage is worldwide.
- **News Analysis** shows global and regional headlines with publication time, publisher, country, entities and related public filings. A link identifies a match in the available evidence. It does not establish motive or causation.
- **Prediction Analysis** shows Polymarket and Kalshi contracts, implied probabilities, observed history, venue and topic concentration, related headlines, and time-aligned correlations and lead/lag estimates. The public Polymarket stream displays midpoint, spread and last trade for active outcomes where available. The separate historical baseline reports Brier score and log loss only after 30 comparable pre-settlement quotes.
- **Learning & history** reports chronological holdouts, venue baselines, news ablation, next-session company and sector forecasts, forward monitoring and the 2026 archive calendar.
- **Reports** compares source-dated indicators for Ukraine and its peers, central-bank and commercial rates, funding flows, public issuer financial statements, estimated valuation sensitivities and chronological strategy tests.
- **Insights** puts each observed fact next to its interpretation, links the evidence and opens related research charts. Each of the three main chapters starts with a brief from the latest completed observations.
- **Research assistant** answers questions from the published research snapshot and returns market, evidence and dashboard links.
- **Zeta paper research** shows all reviewed in-scope contracts, the virtual portfolio, current coverage, and time-aligned evidence at `/betting`. Hourly outcomes are at `/betting/slots`. The interactive Graphify-compatible evidence graph is at `/betting/knowledge`. The original paper sandbox is at `/paper`.

The **Context Agent** supplies the news and disclosure context. The **Data Agent** supplies observations, coverage and financial metrics. The **Decision Agent** supplies research interpretations, scenario comparisons and paper-only evaluation.

## Run locally

Use Python 3.11 or 3.12 with PostgreSQL 15 or newer. `psycopg==3.2.9` with installed libpq also works on a Mac when the pinned binary wheel is unavailable for its Python version.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt

# Provide the connection through a secure local environment.
# RESEARCH_DATABASE_URL is the writer connection.
# RESEARCH_READ_DATABASE_URL optionally uses a role limited to the public dashboard snapshot.
python -m sports_edge.research migrate
python -m sports_edge.research sources
python -m sports_edge.research refresh --source fred --source kalshi --domain news \
  --lookback-days 400 --limit 350 --archive /path/to/local/research-archive
python -m sports_edge.app --host 127.0.0.1 --port 8766
```

Open [the local dashboard](http://127.0.0.1:8766/research). `GET /api/research` serves the last snapshot from the database. Refresh processes run separately. Source failures, missing history and stale quotes remain visible in the dashboard.

For Supabase, use the session pooler hostname and reference shown in **Connect**. The project includes the [public Supabase CA certificate](https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt) and uses verified TLS for Supabase Postgres connections. When the database password is in a local `pol.yaml`, the helper reads only its `db_password` field and passes it to the process environment.

```sh
python scripts/run_research_supabase.py \
  --credentials /path/to/pol.yaml --project-ref PROJECT_REF \
  --pooler-host SESSION_POOLER_HOST serve --host 127.0.0.1 --port 8766
```

The same helper accepts `cli migrate`, `cli refresh`, `cli publish` and `cycle train`. Add `--enable-openai` before `serve` or `cycle review` to load the existing local `openaikey` into that process. The web page never receives the key. Serve the assistant on loopback. `cycle review` records at most one paid attempt per eight-hour UTC window and requires at least two eligible headlines per market. A deployment should provision a separate role for dashboard reads. Its required database permissions are `USAGE` on `research_ops` and `SELECT` with a row-level policy on `research_ops.dashboard`.

## Data, sources and coverage

| Domain | Implemented sources | Coverage boundary |
| --- | --- | --- |
| Equity universe | Nasdaq Trader, S&P 500 membership, EU/EEA listed-company directory, JPX, HKEX and TWSE | Provider directories overlap. A listing proves inclusion in that directory, independently of price or filing coverage. |
| Prices and fundamentals | TWSE session closes and selected issuer histories from `STOCK_DAY`, FRED benchmarks, optional Yahoo Finance watchlist/benchmarks, SEC CompanyFacts annual filings for focused issuers and a [curated set of issuer statements](config/issuer-annual-statements.json) | Watchlist and annual filing support are bounded. Set `SEC_USER_AGENT` with a legitimate organization and contact address. The optional Yahoo adapter requires provider permission and `RESEARCH_ALLOW_YAHOO=1`. |
| Economic and commodities | FRED rates, currencies, market indices, energy, metals and agriculture. World Bank country indicators across regions. | The supported start date is series-specific. World Bank and FRED latest revisions may differ from data first released at the time. |
| News | Public publisher and official RSS/Atom feeds across North America, South America, Europe, Asia, Africa and Oceania, plus headline search feeds for AP and Reuters. The 2026 history uses dated current-events citations and sampled GDELT GKG headline snapshots. | The archive stores titles, links, available excerpts and time provenance. Daily event summaries carry date precision. Archived GDELT observations become available at the snapshot time plus a conservative lag. Coverage depends on provider retention and sampling. |
| Market forecasts | Polymarket Gamma keyset and public price history, Kalshi public market data and verified settlements | Collection is bounded by topic tags, catalog access and the run's limits. Availability and status are tracked per source. |
| People and public records | US House transaction filing index and SEC Form 4 ingestion | The House source provides filing metadata. Report dates and trade dates are distinct. Private holdings and undisclosed activity remain unknown. |

Use [the source registry](config/research-sources.json) and `python -m sports_edge.research sources` for current identifiers. The first launch provides a source-by-source coverage table. Headlines use publisher links. FRED links identify the original series. Filing links lead to the relevant accession.

Public alternatives for due diligence include [SEC Forms 3, 4 and 5](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets), [US House Financial Disclosure](https://disclosures-clerk.house.gov/FinancialDisclosure), [Senate eFD](https://efdsearch.senate.gov/search/) and [SEC Form 13F](https://www.sec.gov/rules-regulations/staff-guidance/frequently-asked-questions-about-form-13f). Quarterly institutional holdings and transaction-date portfolios are distinct. [Quiver Quantitative](https://api.quiverquant.com/pricing/), [InsiderCat](https://www.insidercat.com/api-mcp), [OpenInsider](http://openinsider.com/), [Capitol Trades](https://www.capitoltrades.com/), [Unusual Whales](https://unusualwhales.com/public-api), [Signal8](https://signal8.ai/developer/docs) and [Autopilot](https://start.joinautopilot.com/strategies) are reference products. The engine uses primary reports where feasible. Programmatic access and redistribution rights vary across these products.

## Methods

- Equity breadth compares eligible recent sessions by sector or region. Returns use adjusted closes when available, while valuation uses the observed native-currency close. Volatility, 20/50/200-session averages and longer return windows require sufficient observations. Rates and market-implied probability changes use percentage points.
- Company valuation uses fiscal-year diluted EPS filed before the matching price. P/E divides the observed price by positive annual EPS. P/B uses book equity and available share counts from the filing. The earnings scenario applies the sector peer median when three eligible peers exist, or an explicitly marked 15× illustrative multiple. The range varies the multiple by 20% each way. A scenario remains an assumption-sensitive estimate.
- Lead/lag and correlation align observed daily changes and report the matched sample. Correlations remain exploratory. The settlement baseline uses a quote available at a 24-hour horizon, allowing up to six hours of prior quote age. Backfilled observations retain the time the engine first saw them.

## Forecast evaluation

1. Run `python -m sports_edge.research_cycle train` after collecting settlements, price history and headlines. The learning cycle saves dated validation statistics and forecasts, then republishes the dashboard.
2. The retrospective contract model uses one representative Kalshi contract per event where available and a chronological split. The same held-out outcomes score the candidate and the venue quote. Contracts with outcome information inside the split boundary are purged. The dashboard identifies the historical anchor and reports forecasts recorded live in a separate cohort.
3. Brier score and log loss both reward better probability forecasts when lower. The candidate must beat the baseline on both metrics before it can replace the venue quote. The news test compares a time-qualified headline-count feature to quote-only training on the same contracts. The dashboard links examples and labels small samples. Association does not establish a causal effect.
4. Equity models compare next-session ridge autoregression to an unchanged-price forecast in walk-forward evaluation. The sector forecast covers a fixed cohort of observed companies with matching sessions. Unadjusted closes carry venue corporate-action flags. The snapshot reports data freshness, coverage and forecast selection per series.
5. The OpenAI review uses current linked records and preserves proposals alongside earlier paper reviews. The published probability follows its validated model or venue baseline. [OpenAI Responses API](https://platform.openai.com/docs/api-reference/responses)

## Storage and automation

PostgreSQL uses `quant_research`, `news_research` and `prediction_research` for observations, plus `research_ops` for health and the published snapshot. RLS protects the tables. The API reads one precomputed snapshot. Stable source, data kind, key and observation time identify rows for repeatable backfills. A source transaction rolls back when fetching or normalization fails. Compressed JSONL persists locally when `--archive` is enabled. Replay streams decompression back into PostgreSQL.

```sh
python -m sports_edge.research replay /path/to/local/research-archive
python -m sports_edge.research publish
python -m unittest discover -s tests -p 'test_research*.py' -v
```

[GitHub Actions](.github/workflows/research-engine.yml) collects market quotes approximately hourly, headlines and recent market history every three hours, and reference datasets daily. The job uses a dedicated writer DSN in `RESEARCH_DATABASE_URL`. Manual `public-probe` checks Polymarket HTTP and WebSocket availability without database credentials. Manual `prediction-backfill` collects a larger 90-day research batch. GitHub schedules can be delayed. The default cloud size guard pauses collection above 420 MiB. Keep larger archives on local storage and use `--source`, `--limit`, and `--lookback-days` for staged backfills.

The [learning workflow](.github/workflows/research-learning.yml) trains on new settlements daily at 06:39 UTC, after the regular TWSE close and captures current forecasts at 00:19, 04:19, 08:19, 12:19, 16:19 and 20:19 UTC. Paper evidence reviews are scheduled for 04:37, 12:37 and 20:37 UTC. The four-hour capture cadence fits within the six-hour evaluation window. Provider schedules and write latency can still produce gaps. Daily learning also refreshes selected TWSE series and recent 2026 archive dates. Only the review step requires the encrypted `OPENAI_API_KEY` GitHub Actions secret. `learn`, `forecast`, `review` and `archive-2026` are also available for manual dispatch.

## Global reports and data access

Open [Reports](http://127.0.0.1:8766/research/reports) and [Insights](http://127.0.0.1:8766/research/insights). Reports put Ukraine first. World Bank data uses reference periods and the latest provider revisions. Central-bank policy rates, commercial borrowing and deposits, and the lending-minus-Treasury-bill risk premium are different series. Peer medians align reference periods. Country profiles outside the default list load on demand against the local research database.

The company view uses dated public consolidated statements. It displays quarterly and annual trends independently. Price scenarios use annual EPS and explicit multiple and growth assumptions. The cash-flow sensitivity requires annual operating cash flow, cash capex, share count and a current Treasury rate. Lease and purchase commitments retain the issuer's scope. Company-wide spending includes investment beyond AI. Verified issuer investor-relations snapshots supplement SEC CompanyFacts when it is unavailable.

The strategy compares venue prices, logit calibration and category shrinkage. Model and fee-adjusted threshold selection end before the final test. An archive can validate a probability without proving an executable quote, so simulation metrics are withheld when historical timing or edge is insufficient. The watchlist screens actual open quotes, spreads, close dates and linked evidence.

### Historical coverage

The [historical coverage report](https://polymarket-research-dashboard.vercel.app/research/reports#history-report) gives the observed time span, record count, distinct series or entities, frequency and storage location for each source. It ranks the 30 largest economies using GDP from the same reference year and counts how many indicators have ten consecutive annual observations. The country picker opens the available annual observations, monthly and daily series summaries, and source-qualified political timelines.

- World Bank data includes sector value added and growth, commercial banking, governance and socioeconomic indicators. Governance scores summarize measured perceptions. Political timelines combine structured terms of office with dated official records. Event tags preserve source and date precision.
- Official TWSE and BSE cash reports provide historical session prices in native currency. Both collectors accept a bounded end date through `RESEARCH_LISTING_HISTORY_END=YYYY-MM-DD`. Exchange data stays in the compressed local archive pending provider terms review.
- The World Bank Pink Sheet adds annual and monthly commodity prices and index history. PostgreSQL receives the public index series. The local archive retains the available prices, units, workbook revision dates and publication links.
- The U.S. BEA corporate-profit report uses quarterly industry estimates with inventory valuation adjustment, distributed by FRED. Its industrial breakdown is separate from listed-company filings and from World Bank sector value added.
- Venue history retains actual price buckets, provider limits and qualifying settlement timestamps. The live Polymarket chart groups observed quotes by UTC minute while the tab is open. The archived bucket width depends on the venue and the age of the quote.

```sh
python -m sports_edge.research refresh --source world-bank-country --country UKR \
  --lookback-days 25000 --limit 12000 --archive-only --archive /path/to/recorded-history
python -m sports_edge.research catalog-archive /path/to/recorded-history
python -m sports_edge.research publish
```

The archive catalog publishes only counts and date ranges. Programmatic filings coverage depends on the available regulator or issuer source and its access terms. Historical price and filing completeness is measured separately for each provider.

The [reports workflow](.github/workflows/research-reports.yml) refreshes central-bank and banking data on weekdays, World Bank and curated company metrics on Mondays, and the internal US price watchlist after regular weekday trading sessions. Its manual OpenAI probe checks the project model using the encrypted Actions secret. Public API responses omit raw keys and private US bar series. When served on loopback, the owner's company reports can use stored internal GetMarketHistory bars. The raw series stays in the internal PostgreSQL schema and the optional compressed local archive. [Provider data license](https://getmarkethistory.com/docs/terms)

## Quant research and paper portfolio

The paper portfolio screens the current universe and publishes an independent experimental probability for each reviewed contract. It shows the venue's Yes probability and the separate simulated entry decision. Review evidence, the historic risk controls and the virtual ledger are used for allocation. The independent model keeps the current quote out of its features. A dated prospective track records the first forecast 24–30 hours before scheduled close and scores it after the platform publishes an official outcome.

The [historical data and model report](web/downloads/research-data-history.md) lists collection checkpoints, company/report coverage and archived news sources.


[Zeta Hourly Paper Research](https://github.com/mcharniuk1-spec/polymarket/actions/workflows/research-zeta.yml) is scheduled at minute 23 UTC each hour with an idempotent retry at minute 49. The slots view measures actual publications and shows missing hours. A manual reporting-only run reconciles the existing ledger and updates display metrics without processing another slot. Each slot reads the existing Supabase observation history within a read-only transaction and collects fresh public prediction and news data. The dashboard identifies source outages and thin market or news samples. The workflow publishes a separate, bounded public snapshot and virtual ledger to the `zeta-state` branch. It checks the prior ledger digest and rejects duplicate slots. Breaking the news stream, paper ledger, or equity-directory refresh does not change the main research snapshot.

The [paper ledger](https://polymarket-research-dashboard.vercel.app/betting) starts with $100 in virtual cash and evaluates fixed $0.50 entries. It reports eligible and approved fractions against all unique in-scope contracts reviewed. Entry gates require a model that qualifies for use, timely source evidence, a valid quote and positive estimated edge after cost allowances. Budget, open exposure and related-event limits can lower the approved fraction. The simulator reconciles payouts against official venue settlements. No funding, wallet or venue execution is needed.

[Betting slots](https://polymarket-research-dashboard.vercel.app/betting/slots) show reviewed contracts, matching headlines, approvals, settlements and rolling hourly trends. The page measures news in three ways: unique source items, articles with a verifiable evidence clock, and articles matched to a contract. The model benchmark compares Brier score and log loss against the same-contract venue probability on chronologically held-out settlements. The prospective sample is kept separate. The news ablation tests whether time-qualified headlines improve the same baseline. The graph exposes the basis, sample and source of an association wherever available. Node size follows reported volume or liquidity within one venue and basis. Evidence links carry their own qualification.

The [evidence graph](https://polymarket-research-dashboard.vercel.app/betting/knowledge) is a bounded NetworkX node-link projection for Graphify. Public filing metadata and public platform profiles are independent cohorts. When supplied by the venue, marked position value describes public positions valued at observation time. A directory count measures publisher-listed securities, which can include share classes, funds and other security types. Price history, available listing dates and financial statements have their own coverage. The listing catalog is available at `/api/research?view=zeta-universe`. Country history and indicator definitions are available in [Global Reports](https://polymarket-research-dashboard.vercel.app/research/reports).

## History Lab

[History Lab](https://polymarket-history-lab.vercel.app/) is a separate static Vercel project. It publishes the verified IPO cohort, open issuer reports, observed minute windows, and chronological model comparisons. Site files are in `dashboards/history-lab/`. The public snapshot contains coverage, citations and validation metrics. It is generated for each release and runs without a database connection on Vercel.

```sh
PYTHONPATH=. python scripts/collect_history_lab.py ipo \
  --archive /path/to/ipo --summary /path/to/ipo-summary.json
PYTHONPATH=. python scripts/collect_history_lab.py filings \
  --archive /path/to/filings --summary /path/to/filings-summary.json
python -m sports_edge.research_minute_history \
  --archive /path/to/minute --summary /path/to/minute-summary.json
python -m sports_edge.research_history_lab \
  --minute-archive /path/to/minute --output /path/to/models.json
python scripts/build_history_lab_snapshot.py \
  --ipo /path/to/ipo-summary.json --filings /path/to/filings-summary.json \
  --minute /path/to/minute-summary.json --minute-archive /path/to/minute --models /path/to/models.json \
  --output dashboards/history-lab/data.json
```

The model runner uses the existing research database connection in a read-only transaction. Exact 60-second coverage is independent of venue and quote basis. The quote test requires consecutive available data, an earlier fitting period, and a later evaluation against an unchanged-price benchmark. Settlement validation continues to require independently verified outcomes.

The [minute evidence workflow](.github/workflows/history-lab-minute.yml) uses public venue endpoints. Its standard artifact contains coverage and aggregate validation statistics. Supply the optional public PEM certificate as base64 to receive an authenticated encrypted archive for local decryption. Retention in the existing research database depends on the configured size guard. Raw IPO bars remain on the device under provider terms. Primary sources include [Taiwan Stock Exchange](https://openapi.twse.com.tw/), [Companies House](https://download.companieshouse.gov.uk/en_accountsdata.html), [XBRL International’s ESEF filings archive](https://filings.xbrl.org/) and issuer investor-relations releases.

### Chronological paper coverage

The Paper Portfolio also shows a separate $100 chronological coverage experiment. It replays retained forecast batches and published hourly scans by their observable timestamps, then continues with anonymous public venue quotes and news. This track may simulate coverage entries without positive estimated edge. It uses variable $0.10–$0.50 stakes, a $10 reserve and a $5 cap per related event group. The goal is 50% of contracts per round and at least 350 positions overall. Constrained rounds record the shortfall.

The experiment never sends exchange orders. Payouts use official results as they become available. Open positions show the same-side bid, an explicitly indicative quote, or cost where a current quote is missing. The ML comparison freezes an event's first forecast and learns from the eventual official result. News and quantitative measurements enter with their observed availability clocks. No LLM inference or model fine-tuning is consumed by this hourly experiment.

The [coverage workflow](https://github.com/mcharniuk1-spec/polymarket/actions/workflows/research-paper-replay.yml) attempts the hour at :31 UTC and retries at :53. The separate public research receipt is at `/api/research?view=paper-replay`.
