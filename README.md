# Global Prediction Research Engine

A research dashboard and PostgreSQL pipeline for answering three questions. What is changing in the economy and financial markets? Which public reports and news explain the context? How have prediction-market prices moved alongside those changes?

The active scope is macroeconomics, politics, stocks and trade. The engine consumes public information for research, backtesting and paper trading. Its collectors run without OpenAI API or Monid.

## Dashboard

- **Quantitative & Trading** shows daily breadth, sector and regional moves, equity and commodity trends, benchmarks, volatility, moving averages, a Treasury curve, public disclosures and company valuations. Equity and trading coverage focuses on North America, Europe and Asia. Economic coverage is worldwide.
- **News Analysis** shows global and regional headlines with publication time, publisher, country, entities and related public filings. A link identifies a match in the available evidence. It does not establish motive or causation.
- **Prediction Analysis** shows Polymarket and Kalshi contracts, implied probabilities, observed history, venue and topic concentration, related headlines, and time-aligned correlations and lead/lag estimates. The public Polymarket stream displays midpoint, spread and last trade for active outcomes where available. The separate historical baseline reports Brier score and log loss only after 30 comparable pre-settlement quotes.
- **Paper research** remains available at `/paper`. The research dashboard opens at `/` and `/research`.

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

The same helper accepts `cli migrate`, `cli refresh` and `cli publish`. A deployment should provision a separate role for dashboard reads. Its required database permissions are `USAGE` on `research_ops` and `SELECT` with a row-level policy on `research_ops.dashboard`.

## Data, sources and coverage

| Domain | Implemented sources | Coverage boundary |
| --- | --- | --- |
| Equity universe | Nasdaq Trader, S&P 500 membership, EU/EEA listed-company directory, JPX, HKEX and TWSE | Provider directories overlap. A listing proves inclusion in that directory, independently of price or filing coverage. |
| Prices and fundamentals | TWSE session closes, FRED benchmarks, optional Yahoo Finance watchlist/benchmarks, SEC CompanyFacts annual filings for focused issuers and a [curated set of issuer statements](config/issuer-annual-statements.json) | Watchlist and annual filing support are bounded. Set `SEC_USER_AGENT` with a legitimate organization and contact address. The optional Yahoo adapter requires provider permission and `RESEARCH_ALLOW_YAHOO=1`. |
| Economic and commodities | FRED rates, currencies, market indices, energy, metals and agriculture. World Bank country indicators across regions. | The supported start date is series-specific. World Bank and FRED latest revisions may differ from data first released at the time. |
| News | Public publisher and official RSS/Atom feeds across North America, South America, Europe, Asia, Africa and Oceania, plus headline search feeds for AP and Reuters | The archive stores feed metadata and available excerpts. Coverage depends on feed retention and publication rights. |
| Market forecasts | Polymarket Gamma keyset and public price history, Kalshi public market data and verified settlements | Collection is bounded by topic tags, catalog access and the run's limits. Availability and status are tracked per source. |
| People and public records | US House transaction filing index and SEC Form 4 ingestion | The House source provides filing metadata. Report dates and trade dates are distinct. Private holdings and undisclosed activity remain unknown. |

Use [the source registry](config/research-sources.json) and `python -m sports_edge.research sources` for current identifiers. The first launch provides a source-by-source coverage table. Headlines use publisher links. FRED links identify the original series. Filing links lead to the relevant accession.

Public alternatives for due diligence include [SEC Forms 3, 4 and 5](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets), [US House Financial Disclosure](https://disclosures-clerk.house.gov/FinancialDisclosure), [Senate eFD](https://efdsearch.senate.gov/search/) and [SEC Form 13F](https://www.sec.gov/rules-regulations/staff-guidance/frequently-asked-questions-about-form-13f). Quarterly institutional holdings and transaction-date portfolios are distinct. [Quiver Quantitative](https://api.quiverquant.com/pricing/), [InsiderCat](https://www.insidercat.com/api-mcp), [OpenInsider](http://openinsider.com/), [Capitol Trades](https://www.capitoltrades.com/), [Unusual Whales](https://unusualwhales.com/public-api), [Signal8](https://signal8.ai/developer/docs) and [Autopilot](https://start.joinautopilot.com/strategies) are reference products. The engine uses primary reports where feasible. Programmatic access and redistribution rights vary across these products.

## Methods

- Equity breadth compares eligible recent sessions by sector or region. Returns use adjusted closes when available, while valuation uses the observed native-currency close. Volatility, 20/50/200-session averages and longer return windows require sufficient observations. Rates and market-implied probability changes use percentage points.
- Company valuation uses fiscal-year diluted EPS filed before the matching price. P/E divides the observed price by positive annual EPS. P/B uses book equity and available share counts from the filing. The earnings scenario applies the sector peer median when three eligible peers exist, or an explicitly marked 15× illustrative multiple. The range varies the multiple by 20% each way. A scenario remains an assumption-sensitive estimate.
- Lead/lag and correlation align observed daily changes and report the matched sample. Correlations remain exploratory. The settlement baseline uses a quote available at a 24-hour horizon, allowing up to six hours of prior quote age. Backfilled observations retain the time the engine first saw them.

## Storage and automation

PostgreSQL uses `quant_research`, `news_research` and `prediction_research` for observations, plus `research_ops` for health and the published snapshot. RLS protects the tables. The API reads one precomputed snapshot. Stable source, data kind, key and observation time identify rows for repeatable backfills. A source transaction rolls back when fetching or normalization fails. Compressed JSONL persists locally when `--archive` is enabled. Replay streams decompression back into PostgreSQL.

```sh
python -m sports_edge.research replay /path/to/local/research-archive
python -m sports_edge.research publish
python -m unittest discover -s tests -p 'test_research*.py' -v
```

[GitHub Actions](.github/workflows/research-engine.yml) collects market quotes approximately every 15 minutes, headlines and recent market history every three hours, and reference datasets daily. The job uses a dedicated writer DSN in `RESEARCH_DATABASE_URL`. Manual `public-probe` checks Polymarket HTTP and WebSocket availability without database credentials. Manual `prediction-backfill` collects a larger 90-day research batch. GitHub schedules can be delayed. The default cloud size guard pauses collection above 420 MiB. Keep larger archives on local storage and use `--source`, `--limit`, and `--lookback-days` for staged backfills.
