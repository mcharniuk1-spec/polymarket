# 2026-12-04 Global Research Engine

## Scope and evidence

The owner requested a quantitative and trading section, global news and a prediction-market section, with a PostgreSQL dataset, Supabase, compressed local archives and GitHub automation. The current request superseded the OpenAI API and Monid instructions in the historical December packet. The legacy workflow remains available for paper research.

The review used the December lead report, the ingestion, context, model, persistence, dashboard, quality, market API, macro, equities, news and storage lanes, and the completeness critic. Code checks covered the previous dashboard entry points, migrations, data source classification, workflow history and tracked remote baseline. The primary inherited problems were overwritten or incompatible legacy tables, small offset-based discovery, fixtures leaking into the live view, synthetic histories, inactive schedulers and missing settlement labels. The new path uses separate schemas and consumes measured data with source-specific health. It preserves paper research under `/paper` and avoids requiring the legacy database schema.

## Implementation

- Separate research schemas for quantitative data, news and prediction markets, with an operations schema for coverage and the precomputed dashboard. Upserts retain observation identity and first availability. Source batches are transactional. Local archives are gzip JSONL and support streaming replay.
- Public collector registry for source-specific policies, timestamps, categories and provenance. The watchlist includes annual SEC filing support and comparisons with recent same-currency prices, with an explicit assumptions-based valuation range.
- Bounded read-only dashboard delivery, with three chapters, a venue websocket for verified active Polymarket outcome IDs, evidence-linked news and an evaluation cutoff independent of settlement hindsight.
- GitHub Actions uses a separate login with SELECT, INSERT and UPDATE only on the five research tables. The owner explicitly approved storing that login in the repository's encrypted Actions secrets. The database administrator password stays in the local credentials file.

## Verified during implementation

- The target Supabase project in `quant` was healthy, and verification used the project pooler with the official CA. Migration succeeded against local PostgreSQL and the remote project.
- The first remote run stored Kalshi, FRED, exchange bars, six regional news feeds and the House filing index. Separate live collector checks enumerated Nasdaq Trader, S&P membership, EU/EEA, JPX, HKEX and TWSE listings and verified Kalshi settlements.
- Focused tests cover collectors, point-in-time evaluation, market scope and expiry, delimited files, statement facts, adjusted returns, freshness and join precision. Browser QA covered desktop and mobile layouts, navigation, empty and offline states, and simulated Polymarket updates.
- The pre-change legacy suite had seven failures and one error around the old cron/readiness expectations. It is separate from the new research engine checks.

## Known limits

The current source register covers specified directories and feeds. Comprehensive historical exchange prices, foreign statement histories, public-record portfolio reconstruction and some commercial feeds require more work or source rights. Provider directory memberships overlap. House indexing is filing metadata. SEC access requires the operator's identifying contact and can be refused by the provider. A quote stream can only subscribe after a real Polymarket outcome ID has been collected. Early tests from the device timed out on Gamma and CLOB. The GitHub runner subsequently verified public Polymarket discovery, historical prices and a market-stream message. The baseline does not publish accuracy scores until enough real pre-settlement quotes exist.

## Release readback

- The cloud refresh verified fresh Polymarket and Kalshi observations and recorded Polymarket history. The supplied Supabase target served the local dashboard. [Ingestion run](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47342236536)
- The public probe reached current Gamma data, historical prices and the market WebSocket using an active outcome. [Public probe](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47342617847)
- The issuer fallback persisted seven audited annual statements with filing provenance, including fiscal-year EPS and dated matching closes. The SEC endpoints returned HTTP 403 even with the public project issue tracker as contact, so automatic SEC filings and Form 4 ingestion remain degraded. [Filing verification run](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47342242123)
- Expanded backfill stored 90,000 FRED observations and 90,000 World Bank observations in their source transactions. Counts are batch rows and can include rows already present from smaller runs.
- The dashboard remains locally reachable with the remote dataset. The existing Vercel project was paused during release verification.
