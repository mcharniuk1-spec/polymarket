# Prediction learning and global news coverage

Date: 2026-12-04, Europe/Sofia. Changes: e4ad70d and f8322ea.

## Work delivered

- Added point-in-time contract training, chronological event-purged holdouts, venue and news comparisons, probability calibration, prospective capture and a company and sector walk-forward evaluator.
- Added the 2026 cited event archive, timestamped GDELT headline samples, expanded feeds across six continents and official TWSE historical prices. The dashboard reports availability and validation windows.
- Enabled OpenAI Responses on the loopback dashboard. Markets and articles are drawn from the published snapshot. The dashboard can open a selected contract's chart from the response. A scheduled paper review has an eight-hour shared database limit and must find at least two distinct timely headlines that match the market's subject and event. Reviews and recorded forecasts are separate research records.

## Evidence from Supabase and the dashboard

- At 14:11 UTC, the Kalshi cohort contained 218 events. The chronological split had 158 training events, 5 purged events and 55 held-out events. The candidate Brier score was 0.036459 versus 0.035735 for the venue. Log loss was 0.135078 versus 0.141143. The venue remains the source of the published estimate. Politics qualified for topic metrics and the venue led on both metrics in that cohort of 31. The 23 macro and one stocks/trade outcomes fell below the topic threshold.
- The first news rule matched generic words and names across unrelated events. The regression fixtures cover generic time words and person mentions without the contract action. The stricter retest used 97 training cases and 28 price-comparable held-out cases with timestamped news coverage. Zero of the 28 had a headline that passed the event-level rule. The experiment could not validate a news contribution.
- TWSE yielded 4,821 daily observations for 13 issuers over 371 exchange dates, from 2025-06-02 through 2026-12-04. The exchange reported zero trades on the two issuer-days with missing OHLC data. For 13 companies and three fixed sector cohorts, the combined 1,435 walk-forward predictions had MAE 2.1117 percentage points versus 2.0841 for the zero-return baseline. The three-company Financials cohort had MAE 1.7222 versus 1.7493 and a model next-session estimate of +0.8054%. Taiwan is the qualified equity-history scope in this release.
- The 2026 event archive contained 2,696 unique original publisher URLs across 338 calendar days through 2026-12-04. It records date-only events. One bounded GDELT backfill added 5,478 headline records with conservative availability timestamps. The December dashboard at the 14:11 UTC sample showed 350, 623, 1,827 and 3,495 daily distinct links. The current day was still in progress. This coverage describes the indexed sources.
- A real local automated OpenAI run saved four early paper reviews with 1,789 provider tokens. The dashboard labels the initial rule used for these reviews. A later real browser session displayed a response with linked markets, dashboard chart links and source articles. The local process uses the previously supplied local key. The GitHub secret list lacks OPENAI_API_KEY pending authorization for this credential destination.
- The isolated PostgreSQL restore verified 268,693 rows across five research tables. The portable compressed dump contains the four research schemas, including forecast, review, training and source records. Data and credentials are outside Git.

## Checks and automation

- Three parallel workers covered modeling, news and venue data, and dashboard verification. An independent replay matched the first Kalshi result and review identified two release fixes, explicit local key opt-in and reporting an upstream error separately from an empty collection.
- 49 focused test cases passed. The full suite had 123 cases with 7 failures and 1 error. The same eight failure cases were reproduced on 8137ccc, mainly legacy deployment and proof artifacts. The browser displayed the current model statistics and returned working research links.
- The active workflow sets hourly quote ingestion, three-hour RSS refresh, one daily learning cycle after regular TWSE close, forecasts every four hours and OpenAI review windows every eight hours. Manual GitHub jobs exercised [forecast capture](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47351402526), [daily learning](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47351407975) and [Polymarket HTTP and WebSocket](https://github.com/mcharniuk1-spec/polymarket/actions/runs/47351396642). The latest forecast job refreshed both venues and recorded 93 additional forecasts. At 14:14 UTC, the database held 1,134 timestamped forecasts across 1,035 venue contracts, with 610 Kalshi and 524 Polymarket entries. The workflow was active. Its GitHub event history contained zero scheduled runs as of this verification.
- Prospective scores require 30 newly settled forecasts with an eligible quote 24 to 30 hours before settlement. Zero cases qualified at this release checkpoint. A separate Polymarket settlement cohort, wider regional company price history, stronger archival news evidence and the remaining dates in December are open coverage items.

## Final GitHub readback

The daily profile succeeded in 3m32s. It fetched 1,200 Kalshi settlements, one eligible additional historical example, 65 TWSE rows, 59 cited event rows and 240 GDELT rows before republishing results. Source collectors report batch sizes that can include upserts.

At 14:16 UTC the final contract split was 163 training, one purged and 55 held-out events. Brier was 0.043888 for the candidate and 0.041815 for the venue. Log loss was 0.151146 and 0.153990. The news comparison had 98 training events and 31 price-comparable held-out events with zero qualifying matched headlines. The strict live review found zero markets with two independent qualifying articles and returned without a provider call. The scheduled event history remained empty.
