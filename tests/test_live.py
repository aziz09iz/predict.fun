"""Unit test lapisan live Predict dengan builder/klien tiruan (tanpa network)."""

import time
import unittest
from decimal import Decimal
from types import SimpleNamespace

from btc_updown.feeds.http import HttpError
from btc_updown.live import (
    LiveBroker,
    LiveEngine,
    LiveError,
    LiveLimits,
    fit_limit_amounts,
    from_wei,
    order_price,
    quantize_price,
    to_wei,
)
from btc_updown.models import Market

WEI = 10**18


class FakeBuilder:
    def __init__(self, signature="0xsig"):
        self.signature = signature
        self.balances = {"USDT": 50 * WEI}
        self.approvals_ok = True
        self.limit_orders = []
        self.typed = []
        self.redeemed = []

    def balance_of(self, token="USDT", address=None):
        return self.balances.get(token, 0)

    def get_all_approval_steps(self):
        return ["step"]

    def check_approvals(self, steps):
        return [SimpleNamespace(satisfied=self.approvals_ok) for _ in steps]

    def get_limit_order_amounts(self, data):
        price = data.price_per_share_wei
        shares = data.quantity_wei
        maker = price * shares // WEI
        return SimpleNamespace(
            price_per_share=price, maker_amount=maker, taker_amount=shares,
            last_price=price, slippage_bps=0, amount=shares, is_min_amount_out=False,
        )

    def build_order(self, strategy, data):
        self.limit_orders.append({"strategy": strategy, **vars(data)})
        return SimpleNamespace(strategy=strategy)

    def build_typed_data(self, order, *, is_neg_risk, is_yield_bearing):
        data = self.limit_orders[-1]
        message = {
            "salt": "1",
            "maker": "0xMAKER",
            "signer": "0xMAKER",
            "taker": "0x" + "0" * 40,
            "tokenId": str(data["token_id"]),
            "makerAmount": str(data["maker_amount"]),
            "takerAmount": str(data["taker_amount"]),
            "expiration": "4102444800",
            "nonce": "0",
            "feeRateBps": str(data["fee_rate_bps"]),
            "side": 0,
            "signatureType": 0,
        }
        self.typed.append(message)
        return SimpleNamespace(message=message)

    def build_typed_data_hash(self, typed):
        return "0xhash"

    def sign_typed_data_order(self, typed):
        return SimpleNamespace(signature=self.signature)

    def sign_predict_account_message(self, message):
        return "0xaccount-sig"

    def redeem_positions(self, condition_id, index_set, amount=None, **kwargs):
        self.redeemed.append((condition_id, index_set, kwargs))
        return SimpleNamespace(success=True, receipt=SimpleNamespace(transactionHash="0xTX"))


class FakeClient:
    def __init__(self):
        self.orders = []
        self.removed = []
        self.state = {"amountFilled": str(0), "status": "OPEN", "id": "oid-1",
                      "order": {"makerAmount": str(5 * WEI), "takerAmount": str(10 * WEI)}}
        self.fail_unauthorized_once = False
        self.positions_data = []

    def auth_message(self):
        return "login message"

    def login(self, signer, message, signature):
        return "jwt-token"

    def fetch_market(self, slug):
        return Market(
            slug=slug, condition_id="0xcond", outcomes=["Up", "Down"],
            token_ids=["11", "22"], venue_id="99", fee_rate_bps=200,
        )

    def create_order(self, payload, jwt):
        if self.fail_unauthorized_once:
            self.fail_unauthorized_once = False
            raise HttpError(401, "orders", "unauthorized")
        self.orders.append({"payload": payload, "jwt": jwt})
        return {"orderId": "oid-1", "orderHash": "0xhash"}

    def order_by_hash(self, order_hash, jwt):
        return dict(self.state)

    def remove_orders(self, ids, jwt):
        self.removed.append(ids)
        return {"removed": ids}

    def positions(self, address, first=100, include_lost=True):
        return self.positions_data


class TestHelpers(unittest.TestCase):
    def test_quantize_price_floors_to_market_precision(self):
        self.assertEqual(quantize_price(0.599, 2), Decimal("0.59"))
        self.assertEqual(quantize_price(0.599, 3), Decimal("0.599"))
        self.assertEqual(quantize_price(0.6, 2), Decimal("0.6"))

    def test_fit_limit_amounts_respects_stake(self):
        price, shares = fit_limit_amounts(5.0, 0.55, 2)
        self.assertEqual(str(price), "0.55")
        self.assertEqual(str(shares), "9.09")
        self.assertLessEqual(float(price * shares), 5.0)

    def test_fit_rejects_below_minimum_value(self):
        with self.assertRaises(LiveError):
            fit_limit_amounts(1.0, 0.55, 2)

    def test_fit_rejects_invalid_price(self):
        with self.assertRaises(LiveError):
            fit_limit_amounts(5.0, 1.0, 2)

    def test_wei_roundtrip(self):
        self.assertEqual(to_wei(1.5), 15 * 10**17)
        self.assertAlmostEqual(from_wei(str(15 * 10**17)), 1.5)
        self.assertEqual(from_wei(None), 0.0)

    def test_order_price(self):
        self.assertAlmostEqual(
            order_price({"makerAmount": str(5 * WEI), "takerAmount": str(10 * WEI)}), 0.5
        )
        self.assertEqual(order_price({}), 0.0)


class TestOrderSigning(unittest.TestCase):
    def test_order_hash_matches_predict_doc_vector(self):
        """Vektor resmi docs.predict.fun/resources/order-signing."""
        from eth_account import Account
        from predict_sdk import (
            BuildOrderInput, ChainId, OrderBuilder, OrderBuilderOptions, Side,
        )

        builder = OrderBuilder.make(
            ChainId.BNB_MAINNET,
            Account.create(),
            OrderBuilderOptions(generate_salt=lambda: "123456789"),
        )
        order = builder.build_order(
            "LIMIT",
            BuildOrderInput(
                side=Side.BUY,
                token_id="1000000000000000000",
                maker_amount="4000000000000000000",
                taker_amount="10000000000000000000",
                fee_rate_bps="200",
                maker="0x1111111111111111111111111111111111111111",
                signer="0x1111111111111111111111111111111111111111",
            ),
        )
        typed = builder.build_typed_data(order, is_neg_risk=False, is_yield_bearing=False)
        self.assertEqual(
            builder.build_typed_data_hash(typed),
            "0xe6a0edf257e9904e5fd4a1b8fdc3dd092e8789c4fa596ff6275097515ee4fd34",
        )


class TestPredictAuth(unittest.TestCase):
    def test_jwt_is_cached(self):
        broker = LiveBroker(
            LiveLimits(), client=FakeClient(), builder=FakeBuilder(),
            private_key="0x" + "11" * 32,
        )
        calls = []
        broker.client.login = lambda *a: calls.append(a) or "jwt"
        broker.auth.token = ""
        first = broker.jwt()
        second = broker.jwt()
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)

    def test_jwt_uses_predict_account_signature(self):
        broker = LiveBroker(
            LiveLimits(), client=FakeClient(), builder=FakeBuilder(),
            private_key="0x" + "11" * 32, predict_account="0xACCOUNT",
        )
        captured = {}
        broker.client.login = lambda signer, message, sig: captured.update(
            signer=signer, sig=sig
        ) or "jwt"
        broker.jwt()
        self.assertEqual(captured["signer"], "0xACCOUNT")
        self.assertEqual(captured["sig"], "0xaccount-sig")


class TestLiveBroker(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.builder = FakeBuilder()
        self.broker = LiveBroker(
            LiveLimits(max_stake=5), client=self.client, builder=self.builder,
            private_key="0x" + "11" * 32,
        )

    def test_preflight(self):
        info = self.broker.preflight()
        self.assertAlmostEqual(info["collateral_usdc"], 50.0)
        self.assertTrue(info["approvals_ok"])
        self.assertTrue(info["ready"])

    def test_preflight_not_ready_without_approval(self):
        self.builder.approvals_ok = False
        self.assertFalse(self.broker.preflight()["ready"])

    def test_buy_sends_signed_limit_order(self):
        market = self.client.fetch_market("m1")
        info = self.broker.buy(market, "11", 5.0, 0.55)
        self.assertEqual(info["order_hash"], "0xhash")
        sent = self.client.orders[-1]
        order = sent["payload"]["data"]["order"]
        self.assertEqual(order["tokenId"], "11")
        self.assertEqual(order["signature"], "0xsig")
        self.assertEqual(order["hash"], "0xhash")
        self.assertEqual(sent["payload"]["data"]["strategy"], "LIMIT")
        self.assertEqual(sent["payload"]["data"]["pricePerShare"], str(55 * 10**16))

    def test_buy_respects_max_stake(self):
        with self.assertRaises(LiveError):
            self.broker.buy(self.client.fetch_market("m1"), "11", 6.0, 0.5)

    def test_buy_retries_after_401(self):
        self.client.fail_unauthorized_once = True
        info = self.broker.buy(self.client.fetch_market("m1"), "11", 5.0, 0.55)
        self.assertEqual(info["order_hash"], "0xhash")
        self.assertEqual(len(self.client.orders), 1)

    def test_buy_rejection_raises_live_error(self):
        def reject(payload, jwt):
            raise HttpError(400, "orders", '{"error": "create_order_min_order_value_not_met"}')

        self.client.create_order = reject
        with self.assertRaises(LiveError):
            self.broker.buy(self.client.fetch_market("m1"), "11", 5.0, 0.55)

    def test_order_state_maps_wei(self):
        state = self.broker.order_state("0xhash")
        self.assertEqual(state["matched"], 0.0)
        self.assertAlmostEqual(state["price"], 0.5)
        self.assertEqual(state["status"], "OPEN")
        self.assertEqual(state["order_id"], "oid-1")

    def test_cancel_resolves_order_id(self):
        self.broker.cancel_order("0xhash")
        self.assertEqual(self.client.removed, [["oid-1"]])

    def test_token_for(self):
        self.assertEqual(self.broker.token_for("m1", "Up"), "11")
        self.assertEqual(self.broker.token_for("m1", "Down"), "22")


class TestLiveEngine(unittest.TestCase):
    def make(self, limits=None, auto_redeem=False):
        client = FakeClient()
        builder = FakeBuilder()
        limits = limits or LiveLimits(max_stake=5)
        broker = LiveBroker(limits, client=client, builder=builder, private_key="0x" + "11" * 32)
        engine = LiveEngine(broker, ":memory:", 100.0, "L", limits, auto_redeem=auto_redeem)
        return client, builder, engine

    def test_entry_stake_is_capped(self):
        _c, _b, engine = self.make(limits=LiveLimits(max_stake=1))
        self.assertEqual(engine.entry_stake(10.0), 1.0)
        self.assertEqual(engine.entry_stake(0.5), 0.5)

    def test_open_position_places_resting_limit(self):
        client, _b, engine = self.make()
        pid = engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        self.assertIsNotNone(pid)
        pos = engine.position_for("m1")
        self.assertEqual(pos["status"], "RESTING")
        self.assertEqual(pos["order_id"], "0xhash")

    def test_no_second_position_same_market(self):
        client, _b, engine = self.make()
        engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        self.assertIsNone(
            engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        )

    def test_resting_fill_recorded(self):
        client, _b, engine = self.make()
        engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        client.state = {
            "amountFilled": str(9 * WEI), "status": "OPEN", "id": "oid-1",
            "order": {"makerAmount": str(5 * WEI), "takerAmount": str(10 * WEI)},
        }
        events = engine.sync_resting(fee_rate=0.02, fee_model="predict")
        self.assertEqual(events[0]["type"], "filled")
        pos = engine.position_for("m1")
        self.assertEqual(pos["status"], "OPEN")
        self.assertAlmostEqual(pos["shares"], 9.0)
        self.assertAlmostEqual(pos["odds"], 0.5)
        expected_fee = 9.0 * 0.02 * 0.5
        self.assertAlmostEqual(pos["fee"], expected_fee, places=6)
        self.assertEqual(client.removed, [["oid-1"]])

    def test_resting_cancelled_at_cutoff(self):
        client, _b, engine = self.make()
        slug = f"btc-updown-5m-{int(time.time()) - 400}"
        engine.open_position(slug, "Up", 0.55, 5.0, token="11", market=client.fetch_market(slug))
        events = engine.sync_resting(cutoff_seconds=30)
        self.assertEqual(events[0]["type"], "cancelled")
        self.assertEqual(engine.position_for(slug)["status"], "FAILED")

    def test_failed_order_marks_failed(self):
        client, builder, engine = self.make()

        def boom(order, *, is_neg_risk, is_yield_bearing):
            raise RuntimeError("exchange down")

        builder.build_typed_data = boom
        with self.assertRaises(RuntimeError):
            engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        self.assertEqual(engine.position_for("m1")["status"], "FAILED")

    def test_max_open_positions(self):
        client, _b, engine = self.make(limits=LiveLimits(max_stake=5, max_open_positions=1))
        engine.open_position("m1", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m1"))
        with self.assertRaises(ValueError):
            engine.open_position("m2", "Up", 0.55, 5.0, token="11", market=client.fetch_market("m2"))

    def fill(self, client, engine):
        client.state = {
            "amountFilled": str(10 * WEI), "status": "OPEN", "id": "oid-1",
            "order": {"makerAmount": str(5 * WEI), "takerAmount": str(10 * WEI)},
        }
        engine.sync_resting()

    def test_daily_loss_limit_blocks(self):
        client, _b, engine = self.make(limits=LiveLimits(max_stake=5, max_daily_loss=3))
        engine.open_position("m1", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m1"))
        self.fill(client, engine)
        engine.settle("m1", "Down")
        self.assertLessEqual(engine.daily_stats(1)[0]["pnl"], -5)
        with self.assertRaises(ValueError):
            engine.open_position("m2", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m2"))

    def test_redeem_disabled_by_default(self):
        client, _b, engine = self.make()
        self.assertIsNone(engine.redeem(client.fetch_market("m1")))

    def test_redeem_winning_position(self):
        client, builder, engine = self.make(auto_redeem=True)
        engine.open_position("m1", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m1"))
        self.fill(client, engine)
        engine.settle("m1", "Up")
        market = client.fetch_market("m1")
        market.resolved_outcome = "Up"
        market.is_neg_risk = False
        market.is_yield_bearing = False
        out = engine.redeem(market)
        self.assertEqual(out["status"], "sent")
        self.assertEqual(builder.redeemed[0][:2], ("0xcond", 1))

    def test_redeem_skips_lost_position(self):
        client, builder, engine = self.make(auto_redeem=True)
        engine.open_position("m1", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m1"))
        self.fill(client, engine)
        engine.settle("m1", "Down")
        market = client.fetch_market("m1")
        market.resolved_outcome = "Down"
        self.assertIsNone(engine.redeem(market))
        self.assertEqual(builder.redeemed, [])

    def test_reconcile_matches_positions(self):
        client, _b, engine = self.make()
        engine.open_position("m1", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m1"))
        client.state["amountFilled"] = str(10 * WEI)
        engine.sync_resting()
        client.positions_data = [
            {"market": {"slug": "m1"}, "outcome": {"indexSet": 1}, "amount": str(10 * WEI)},
        ]
        info = engine.reconcile()
        self.assertEqual(info["checked"], 1)
        self.assertEqual(info["mismatches"], [])

    def test_reconcile_detects_mismatch(self):
        client, _b, engine = self.make()
        engine.open_position("m1", "Up", 0.5, 5.0, token="11", market=client.fetch_market("m1"))
        client.state["amountFilled"] = str(10 * WEI)
        engine.sync_resting()
        client.positions_data = [
            {"market": {"slug": "m1"}, "outcome": {"indexSet": 1}, "amount": str(7 * WEI)},
        ]
        info = engine.reconcile()
        self.assertEqual(len(info["mismatches"]), 1)
        self.assertAlmostEqual(info["mismatches"][0]["onchain"], 7.0)


if __name__ == "__main__":
    unittest.main()
