import json
import unittest
from datetime import date
from unittest.mock import patch
from urllib.error import HTTPError

from sports_edge import research_private_equity as equity


SAMPLE = {"symbol": "AAPL", "symbol_id": 41, "timestamp": "2026-07-14T04:00:00Z", "is_gap": False,
          "open": 325.5, "high": 333.9, "low": 322.1, "close": 332.0, "volume": 1234567.0}


def encoded(*rows):
    return "\n".join(json.dumps(row) for row in rows).encode()


class MarketHistoryEquityTest(unittest.TestCase):
    def test_parser_refuses_mixed_issuers_and_ignores_gap_and_other_symbols(self):
        headers = {"x-feed": "consolidated", "x-hours": "regular", "x-row-count": "3"}
        span = (date(2026, 7, 11), date(2026, 7, 15))
        records = equity._parse(encoded(SAMPLE, {**SAMPLE, "symbol": "AAPL~9"}, {**SAMPLE, "is_gap": True}), headers, "AAPL", *span)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["session_date"], "2026-07-14")
        self.assertEqual(records[0]["symbol_id"], 41)
        self.assertEqual(records[0]["close"], 332.0)
        with self.assertRaisesRegex(equity.MarketHistoryError, "issuer identifiers"):
            equity._parse(encoded(SAMPLE, {**SAMPLE, "symbol_id": 42, "timestamp": "2026-07-15T04:00:00Z"}),
                          {**headers, "x-row-count": "2"}, "AAPL", *span)
        with self.assertRaisesRegex(equity.MarketHistoryError, "consolidated regular-session"):
            equity._parse(encoded(SAMPLE), {"x-feed": "iex", "x-hours": "regular"}, "AAPL", *span)

    def test_short_preview_has_no_dates_and_long_range_yields_raw_private_rows(self):
        bars = [{"session_date": "2026-07-14", "symbol_id": 41, "close": 332.0}]
        with patch.object(equity, "_bars", return_value=bars) as fetch, patch.object(equity, "_equities", return_value=("AAPL",)):
            [daily] = list(equity.collect_equity(limit=1, lookback_days=130))
            self.assertFalse(fetch.call_args.kwargs["dated"])
            self.assertEqual(daily["data"]["distribution"], "private_internal_only")
            self.assertIsNone(daily["data"]["adjusted_close"])
            self.assertEqual(daily["data"]["price_basis"], "raw_unadjusted")
            self.assertEqual(daily["data"]["symbol_id"], 41)
            self.assertEqual(daily["data"]["value"], 332.0)
            self.assertEqual(daily["observed_at"], "2026-07-14")
            list(equity.collect_equity(limit=1, lookback_days=730))
            self.assertTrue(fetch.call_args.kwargs["dated"])
            with self.assertRaisesRegex(ValueError, "730"):
                list(equity.collect_equity(limit=1, lookback_days=731))
        with patch.dict(equity.os.environ, {"RESEARCH_PRIVATE_EQUITY_SYMBOLS": "BTC"}):
            with self.assertRaisesRegex(ValueError, "issuer focus"):
                list(equity.collect_equity(limit=1, lookback_days=1))

    def test_http_rate_limit_is_not_retried_and_preserves_provider_cooldown(self):
        response = HTTPError("https://getmarkethistory.com/", 429, "Too Many Requests", {"Retry-After": "120"}, None)
        with patch.object(equity, "build_opener") as make, patch.object(equity, "_pace_dated_request"):
            make.return_value.open.side_effect = response
            with self.assertRaises(equity.MarketHistoryError) as caught:
                equity._fetch("https://getmarkethistory.com/", dated=True)
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(caught.exception.retry_after, 120)
        make.return_value.open.assert_called_once()

    def test_rate_limiter_waits_between_consecutive_dated_requests(self):
        with patch.object(equity, "_next_dated_request", 0), patch.object(equity.time, "monotonic", side_effect=[100, 100, 105, 131]), patch.object(equity.time, "sleep") as wait:
            equity._pace_dated_request()
            equity._pace_dated_request()
        wait.assert_called_once_with(26)


if __name__ == "__main__":
    unittest.main()
