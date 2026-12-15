"""Unit test parsing Predict.fun (tanpa network)."""

import json
import unittest

from btc_updown.feeds.predictfun import (
    PredictOdds,
    aligned_start,
    apply_top_of_book,
    market_slug,
    parse_round,
)
from btc_updown.models import Market

ROUND = {
    "slug": "btc-updown-5m-1797339000",
    "title": "Bitcoin Up or Down",
    "status": "OPEN",
    "startsAt": "2026-12-15T12:50:00.000Z",
    "endsAt": "2026-12-15T12:55:00.000Z",
    "markets": [
        {
            "id": 5248262,
            "conditionId": "0xabc",
            "question": "Bitcoin Up or Down?",
            "status": "REGISTERED",
            "resolution": None,
            "outcomes": [
                {"name": "Up", "indexSet": 1, "positionId": "111",
                 "bestAsk": {"price": 0.32, "size": 10}, "bestBid": {"price": 0.29, "size": 5}},
                {"name": "Down", "indexSet": 2, "positionId": "222",
                 "bestAsk": {"price": 0.71, "size": 5}, "bestBid": {"price": 0.68, "size": 10}},
            ],
        }
    ],
}


class TestParseRound(unittest.TestCase):
    def test_fields(self):
        m = parse_round(ROUND)
        self.assertEqual(m.slug, "btc-updown-5m-1797339000")
        self.assertEqual(m.outcomes, ["Up", "Down"])
        self.assertEqual(m.token_ids, ["111", "222"])
        self.assertEqual(m.venue_id, "5248262")
        self.assertAlmostEqual(m.best_ask, 0.32)
        self.assertAlmostEqual(m.best_bid, 0.29)
        self.assertTrue(m.active)
        self.assertFalse(m.closed)
        self.assertIsNone(m.resolved_outcome)
        self.assertEqual(m.end_ts - m.start_ts, 300)

    def test_token_ids_prefer_onchain_id(self):
        raw = json.loads(json.dumps(ROUND))
        raw["markets"][0]["outcomes"][0]["onChainId"] = "999"
        self.assertEqual(parse_round(raw).token_ids[0], "999")

    def test_live_fields(self):
        raw = json.loads(json.dumps(ROUND))
        raw["markets"][0].update(
            feeRateBps=200, isNegRisk=True, isYieldBearing=False,
            decimalPrecision=3, tradingStatus="ACTIVE",
        )
        market = parse_round(raw)
        self.assertEqual(market.fee_rate_bps, 200)
        self.assertTrue(market.is_neg_risk)
        self.assertFalse(market.is_yield_bearing)
        self.assertEqual(market.decimal_precision, 3)
        self.assertEqual(market.trading_status, "ACTIVE")

    def test_resolved(self):
        raw = json.loads(json.dumps(ROUND))
        raw["status"] = "RESOLVED"
        raw["markets"][0]["status"] = "RESOLVED"
        raw["markets"][0]["resolution"] = {"name": "Down", "status": "WON"}
        self.assertEqual(parse_round(raw).resolved_outcome, "Down")

    def test_no_markets(self):
        self.assertIsNone(parse_round({"slug": "x", "markets": []}))


class TestSlug(unittest.TestCase):
    def test_align(self):
        self.assertEqual(aligned_start(1797339123), 1797339000)
        self.assertEqual(market_slug(1797339123), "btc-updown-5m-1797339000")


class TestTopOfBook(unittest.TestCase):
    def test_book_message(self):
        books = {}
        msg = {"type": "M", "topic": "predictTopOfBook/123",
               "data": {"marketId": 123, "bestAsk": [0.62, 1500], "bestBid": [0.61, 2000]}}
        self.assertFalse(apply_top_of_book(books, msg))
        self.assertEqual(books["123"], {"ask": 0.62, "bid": 0.61})

    def test_heartbeat_detected(self):
        self.assertTrue(apply_top_of_book({}, {"type": "M", "topic": "heartbeat", "data": 123}))

    def test_ignores_other_messages(self):
        books = {}
        self.assertFalse(apply_top_of_book(books, {"type": "R", "requestId": 1, "success": True}))
        self.assertFalse(apply_top_of_book(books, "bukan dict"))
        self.assertEqual(books, {})


class FakeStream:
    def top(self, market_id):
        return {"ask": 0.40, "bid": 0.35}


class FakeClient:
    api_key = "test"

    def quote(self, market_id):
        return {}


class TestEntryAsk(unittest.TestCase):
    def setUp(self):
        self.odds = PredictOdds(client=FakeClient(), prefer_ws=False)
        self.odds.stream = FakeStream()
        self.market = Market(slug="s", outcomes=["Up", "Down"], token_ids=["1", "2"], venue_id="9")

    def test_up_uses_yes_ask(self):
        self.assertEqual(self.odds.entry_ask(self.market, "Up"), (0.40, "yes-ask"))

    def test_down_is_one_minus_yes_bid(self):
        self.assertEqual(self.odds.entry_ask(self.market, "Down"), (0.65, "no-ask(1-yes-bid)"))


if __name__ == "__main__":
    unittest.main()
