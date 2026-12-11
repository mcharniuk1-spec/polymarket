import json

from sports_edge.research_replay_delivery import decision_report


NOW = "2026-12-11T12:00:00Z"
BEFORE = "2026-12-11T10:00:00Z"
FORECAST_AT = "2026-12-11T11:00:00Z"
AFTER = "2026-12-11T14:00:00Z"


def candidate(key, **overrides):
    return {"source": "kalshi", "key": key, "title": key, "category": "macroeconomics",
            "event_key": f"event-{key}", "close_at": AFTER, "quote_at": BEFORE, "forecast_at": FORECAST_AT,
            "quote": 0.60, "yes_ask": 0.62, "no_ask": 0.42, "probability": 0.75, **overrides}


def article(key, *, seen=BEFORE, **overrides):
    link = {"url": f"https://example.com/{key}", "title": f"Headline {key}", "publisher": "Publisher",
            "published_at": BEFORE, "available_at": seen, **overrides}
    return {"source": "public-rss", "domain": "news", "kind": "article", "observed_at": BEFORE,
            "first_seen_at": seen, "data": link}


def test_rank_prices_current_offers_and_never_promotes_a_watch_to_a_fill():
    ranked = [candidate("open"), candidate("runner", event_key=None, yes_ask=None, no_ask=None, quote=None,
                                           venue_probability=0.60, side="Yes", side_probability=0.75,
                                           entry_price=0.63, net_edge=0.12, status="paper",
                                           reason="eligible_assessment"),
              candidate("no_quote", quote_at=None, yes_ask=None, no_ask=None),
              candidate("future", quote_available_at=AFTER),
              candidate("fresh-but-halted", market_status="halted", yes_ask=None, no_ask=None,
                        side="yes", entry_price=0.63, net_edge=0.12)]
    publication = {"paper_only": True, "positions": [{"source": "kalshi", "key": "open", "status": "open",
                                                       "opened_at": BEFORE, "side": "no", "stake": 0.25,
                                                       "entry_price": 0.45}]}
    output = decision_report(publication, ranked, [], {}, {}, as_of=NOW)
    rows = {row["key"]: row for row in output["ranked"]["rows"]}
    assert output["ranked"]["open_count"] == 1
    assert rows["open"]["side"] == "yes"
    assert rows["open"]["paper_side"] == "no"
    assert rows["open"]["stake"] == 0.25
    assert rows["runner"]["status"] == "watch" and rows["runner"]["assessment_status"] == "paper"
    assert rows["runner"]["net_edge"] == 0.12
    assert rows["runner"]["reason"] == "eligible_assessment"
    assert rows["no_quote"]["reason"] == "no_known_quote_clock"
    assert rows["no_quote"]["quote"] is None
    assert rows["fresh-but-halted"]["net_edge"] is None
    assert "future" not in rows
    assert output["daily"]["market"]["reviewed"] == 3


def test_settled_uses_real_dollar_ledger_and_keeps_source_aliases():
    def position(key, status, stake, payout, pnl, **kwargs):
        return {"key": key, "source": "polymarket", "status": status, "opened_at": BEFORE,
                "stake": stake, "payout": payout, "realized_pnl": pnl,
                "resolved_at": FORECAST_AT, "evidence_url": f"https://example.com/{key}", **kwargs}

    valid = position("best", "won", 0.25, 0.50, 0.25, entry_price=0.5, entry_basis="quoted_ask",
                     quote_at=BEFORE, side_probability=0.67, edge=0.17, features={"news_count": 1},
                     features_available_at=BEFORE, coverage_experiment_only=True,
                     evidence=[article("known")["data"]], news_links=[article("known")["data"], article("future", seen=AFTER)["data"]])
    loss = position("worst", "lost", 0.25, 0.00, -0.25, side_probability=0.25, features={"news_count": 1},
                    features_available_at=FORECAST_AT, quote_at=FORECAST_AT)
    future = position("future", "lost", 0.25, 0.00, -0.25, settled_at=AFTER)
    incoherent = position("bad-number", "won", 0.25, 0.50, 0.50)
    legacy = {"key": "legacy", "source": "kalshi", "stake_cents": 10, "payout_cents": 10,
              "realized_pnl_cents": 0, "status": "void"}
    out = decision_report({"paper_only": True, "summary": {"settled": 7},
                           "positions": [valid, loss, future, incoherent], "legacy_positions": [legacy]},
                          [], [], {}, {}, as_of=NOW)["settled"]
    assert out["status"] == "partial"
    assert out["count"] == 3 and out["published_count"] == 7
    assert out["source"] == "replay_and_legacy" and out["flat"] == 1
    assert out["best"][0]["key"] == "best"
    assert out["worst"][0]["key"] == "worst"
    assert out["best"][0]["resolution_url"] == valid["evidence_url"]
    assert out["official_source_count"] == 2
    assert out["best"][0]["entry_price"] == 0.5 and out["best"][0]["entry_basis"] == "quoted_ask"
    assert out["best"][0]["features"] == {"news_count": 1}
    assert out["best"][0]["coverage_experiment_only"] is True
    assert [row["title"] for row in out["best"][0]["news_links"]] == ["Headline known"]
    assert out["best"][0]["evidence"][0]["title"] == "Headline known"
    assert out["worst"][0]["side_probability"] is None and not out["worst"][0]["features"]
    assert out["worst"][0]["quote_at"] is None


def test_headlines_require_exact_prior_evidence_and_timing_is_separate():
    linked = article("linked", matched_terms=["federal", "rates"])
    timing_only = article("timing", seen=FORECAST_AT)
    later = article("future", seen=AFTER)
    date_only = article("date", seen="2026-12-11", time_precision="day")
    not_known_at_forecast = article("after-forecast", seen="2026-12-11T11:15:00Z")
    candidates = [candidate("rates", news_links=[linked["data"], linked["data"], later["data"],
                                                 not_known_at_forecast["data"]])]
    result = decision_report({}, candidates, [linked, timing_only, later, date_only, not_known_at_forecast],
                             {}, {}, as_of=NOW)
    assert result["ranked"]["rows"][0]["evidence_count"] == 1
    rows = result["top_news"]["rows"]
    assert [row["basis"] for row in rows] == ["linked_headline", "observed_timing", "observed_timing"]
    assert rows[0]["market_count"] == 1 and rows[0]["linked_markets"][0]["key"] == "rates"
    assert result["daily"]["news"]["available"] == 3
    assert result["daily"]["news"]["linked_articles"] == 1
    json.dumps(result, allow_nan=False)


def test_receipts_distinguish_archives_schedule_gaps_and_future_slots():
    publication = {"paper_only": True, "rounds": [
        {"as_of": BEFORE, "kind": "stored forecast batch", "reviewed": 3},
        {"as_of": FORECAST_AT, "kind": "hourly public collection", "reviewed": 4, "reported_news": 40, "matched_news": 2,
         "run_url": "https://github.com/o/r/actions/runs/01"},
        {"as_of": AFTER, "kind": "hourly public collection", "reviewed": 100}]}
    bare = decision_report(publication, [], [], {}, {}, as_of=NOW)
    assert bare["receipts"]["status"] == "archive_only"
    assert bare["receipts"]["missing"]["count"] is None
    assert bare["receipts"]["observed"]["count"] == 1
    assert bare["receipts"]["observed"]["rows"][0]["reported_news"] == 40
    assert bare["receipts"]["observed"]["rows"][0]["matched_news"] == 2
    assert bare["receipts"]["retrospective"]["count"] == 1
    assert bare["daily"]["market"]["reviewed"] == 7
    configured = {"missing": [{"date": "2026-12-11", "hour": 9, "workflow": "hourly"},
                              {"date": "2026-12-11", "hour": AFTER, "workflow": "hourly"}],
                  "retrospective": [{"date": "2026-12-10", "status": "retrospective", "prediction": 30}],
                  "runs": [{"created_at": BEFORE, "url": "https://github.com/o/r/actions/runs/01"}]}
    audit = decision_report(publication, [], [], {"daily": {"status": "ready", "available": 3}},
                            configured, as_of=NOW)
    assert audit["receipts"]["missing"]["count"] == 1
    assert audit["receipts"]["missing"]["rows"][0]["workflow"] == "hourly"
    assert audit["receipts"]["missing"]["rows"][0]["as_of"] == "2026-12-11T09:00:00+00:00"
    assert audit["receipts"]["retrospective"]["rows"][0]["prediction"] == 30
    assert audit["receipts"]["runs"]["count"] == 1
    assert audit["daily"]["quantitative"]["available"] == 3
