"""Eksekusi order nyata di Predict.fun (BNB Chain) lewat SDK ``predict-sdk``.

Autentikasi Predict terdiri dari dua bagian:
- ``x-api-key`` (``PREDICTFUN_API_KEY``) untuk semua request mainnet.
- JWT untuk aksi atas nama wallet (order, baca order). JWT didapat dengan
  menandatangani message dari ``GET /v1/auth/message`` lalu ``POST /v1/auth``.
  JWT berlaku 24 jam; dibuat ulang otomatis saat kedaluwarsa/401.

Credential di ``.env``:
- ``LIVE_PRIVATE_KEY``: private key wallet penanda tangan (Privy wallet untuk
  akun Predict).
- ``PREDICT_ACCOUNT``: alamat Predict account (smart wallet) - opsional. Kalau
  kosong, wallet biasa dipakai langsung sebagai maker.
- ``PREDICTFUN_API_KEY``: API key Predict (REST + WebSocket).

Order dikirim sebagai LIMIT buy di ``max_price`` strategi. Kalau langsung
match, order terisi; sisanya tetap di book dan dilacak ``sync_resting``.

Hanya dipakai kalau ``live.enabled: true`` di config.yaml dan dijalankan dengan
flag ``--live``.
"""

import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal

from .engine import PaperEngine
from .feeds.http import HttpError
from .feeds.predictfun import PredictFunClient
from .models import Market

try:  # pragma: no cover - tergantung environment
    from eth_account import Account
    from eth_account.messages import encode_defunct
    from predict_sdk import (
        BuildOrderInput,
        ChainId,
        LimitHelperInput,
        OrderBuilder,
        OrderBuilderOptions,
        PredictSDKError,
        Side,
    )

    PREDICT_AVAILABLE = True
except ImportError:  # pragma: no cover
    Account = None
    encode_defunct = None
    BuildOrderInput = ChainId = LimitHelperInput = None
    OrderBuilder = OrderBuilderOptions = PredictSDKError = Side = None
    PREDICT_AVAILABLE = False

WEI = 10**18
DEFAULT_CHAIN_ID = 56  # BNB Mainnet

# Order Struct Predict (dipakai untuk membaca kembali order yang tersimpan).
SIDE_BUY = 0
INDEX_SET = {"Up": 1, "Down": 2}


class LiveError(ValueError):
    """Order/akun live gagal.

    Turunan ``ValueError`` supaya Bot dapat menanganinya lewat jalur yang sama
    dengan kegagalan entry paper (notifikasi error, bot tetap hidup).
    """

    kind = "error"


@dataclass
class LiveLimits:
    max_stake: float = 5.0
    max_daily_loss: float = 25.0
    max_open_positions: int = 2


# -- helpers ---------------------------------------------------------------
def to_wei(value: float) -> int:
    return int(Decimal(str(value)) * WEI)


def from_wei(value) -> float:
    try:
        return int(value) / WEI
    except (TypeError, ValueError):
        return 0.0


def quantize_price(price: float, precision: int = 2) -> Decimal:
    """Bulatkan harga ke bawah ke grid tick market (0.01 untuk precision 2)."""
    step = Decimal(1).scaleb(-int(precision or 2))
    return (Decimal(str(price)) / step).to_integral_value(rounding=ROUND_DOWN) * step


def fit_limit_amounts(amount: float, price: float, precision: int = 2) -> tuple[Decimal, Decimal]:
    """(harga, shares) LIMIT buy yang valid: harga di grid, shares 2 desimal.

    Nilai order (harga x shares) tidak boleh melebihi ``amount``.
    """
    price_d = quantize_price(price, precision)
    if not (0 < price_d < 1):
        raise LiveError(f"harga tidak valid: {price}")
    shares = (Decimal(str(amount)) / price_d).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if shares <= 0:
        raise LiveError(f"stake {amount} terlalu kecil untuk harga {price_d}")
    value = price_d * shares
    if value < 1:
        raise LiveError(
            f"nilai order {value:.2f} USDT di bawah minimum 1 USDT "
            f"(stake {amount}, harga {price_d}) - naikkan stake/max_stake"
        )
    return price_d, shares


def order_price(order: dict) -> float:
    """Harga per share dari order tervalidasi (makerAmount/takerAmount)."""
    try:
        maker = int(order.get("makerAmount") or 0)
        taker = int(order.get("takerAmount") or 0)
    except (TypeError, ValueError):
        return 0.0
    if maker <= 0 or taker <= 0:
        return 0.0
    return maker / taker


def rejected_reason(body: str) -> str:
    return str(body or "").strip()[:200] or "order ditolak"


# -- auth ------------------------------------------------------------------
class PredictAuth:
    """Kelola JWT: tanda tangan message login, cache, refresh saat 401."""

    def __init__(self, client, builder=None, signer: str = "", predict_account: str | None = None,
                 private_key: str = "", ttl: int = 23 * 3600):
        self.client = client
        self.builder = builder
        self.signer = signer
        self.predict_account = predict_account
        self.private_key = private_key
        self.ttl = ttl
        self.token = ""
        self.expires = 0.0

    def _sign_message(self, message: str) -> str:
        if self.predict_account:
            if self.builder is None:
                raise LiveError("SDK Predict tidak tersedia untuk menandatangani akun Predict")
            return self.builder.sign_predict_account_message(message)
        if Account is None:
            raise LiveError("eth-account belum terpasang")
        signed = Account.sign_message(encode_defunct(text=message), private_key=self.private_key)
        return signed.signature.to_0x_hex()

    def jwt(self, force: bool = False) -> str:
        if self.token and not force and time.time() < self.expires:
            return self.token
        message = self.client.auth_message()
        if not message:
            raise LiveError("message login Predict kosong")
        signature = self._sign_message(message)
        token = self.client.login(self.signer, message, signature)
        if not token:
            raise LiveError("login Predict gagal: token kosong")
        self.token = token
        self.expires = time.time() + self.ttl
        return token


# -- broker ----------------------------------------------------------------
class LiveBroker:
    """Wrapper Predict: auth JWT, saldo/approval, order LIMIT buy."""

    def __init__(
        self,
        limits: LiveLimits | None = None,
        client=None,
        builder=None,
        markets=None,
        private_key: str | None = None,
        predict_account: str | None = None,
    ):
        self.limits = limits or LiveLimits()
        self.client = client or PredictFunClient()
        self.private_key = (
            private_key if private_key is not None else os.environ.get("LIVE_PRIVATE_KEY", "")
        ).strip()
        account_env = (
            predict_account if predict_account is not None else os.environ.get("PREDICT_ACCOUNT", "")
        )
        self.predict_account = (account_env or "").strip() or None
        self.builder = builder if builder is not None else self._build_builder()
        self.markets = markets if markets is not None else self.client
        self.signer = self._signer_address()
        self.address = self.predict_account or self.signer
        self.auth = PredictAuth(
            self.client,
            self.builder,
            signer=self.address,
            predict_account=self.predict_account,
            private_key=self.private_key,
        )
        self._markets: dict[str, Market] = {}

    def _signer_address(self) -> str:
        if self.predict_account:
            return self.predict_account
        if Account is None or not self.private_key:
            return "?"
        return Account.from_key(self.private_key).address

    def _build_builder(self):
        if not PREDICT_AVAILABLE:
            raise LiveError("predict-sdk belum terpasang (pip install predict-sdk)")
        if not self.private_key:
            raise LiveError("LIVE_PRIVATE_KEY belum diisi di .env")
        try:
            return OrderBuilder.make(
                ChainId(DEFAULT_CHAIN_ID),
                self.private_key,
                OrderBuilderOptions(predict_account=self.predict_account),
            )
        except PredictSDKError as exc:
            raise LiveError(f"gagal membuat order builder: {exc}") from None

    def jwt(self, force: bool = False) -> str:
        return self.auth.jwt(force)

    # -- account -----------------------------------------------------------
    def collateral_balance(self) -> float:
        """Saldo USDT wallet (wei 18 desimal) lewat RPC di SDK."""
        try:
            return from_wei(self.builder.balance_of("USDT", self.address))
        except Exception as exc:  # noqa: BLE001 - RPC bisa gagal; laporkan sebagai 0
            raise LiveError(f"saldo tidak bisa dibaca: {exc}") from None

    def approvals(self) -> list:
        if self.builder is None:
            return []
        try:
            steps = self.builder.get_all_approval_steps()
            return self.builder.check_approvals(steps)
        except Exception:  # noqa: BLE001 - RPC/approval opsional untuk preflight
            return []

    def preflight(self) -> dict:
        balance = self.collateral_balance()
        checks = self.approvals()
        ready_approvals = all(getattr(c, "satisfied", False) for c in checks) if checks else None
        return {
            "address": self.address,
            "signer": self.signer,
            "predict_account": self.predict_account,
            "collateral_usdc": balance,
            "approvals_ok": ready_approvals,
            "ready": balance >= self.limits.max_stake and ready_approvals is not False,
            "max_stake": self.limits.max_stake,
        }

    # -- market ------------------------------------------------------------
    def market(self, market_slug: str) -> Market:
        market = self._markets.get(market_slug)
        if market is None:
            market = self.markets.fetch_market(market_slug)
            if market is None:
                raise LiveError(f"market {market_slug} tidak ditemukan")
            self._markets[market_slug] = market
        return market

    def token_for(self, market_slug: str, side: str) -> str:
        token = self.market(market_slug).token_for(side)
        if not token:
            raise LiveError(f"token sisi {side} tidak tersedia")
        return token

    # -- order -------------------------------------------------------------
    def buy(self, market: Market, token_id: str, amount: float, price: float) -> dict:
        """Pasang LIMIT buy di ``price`` (cap strategi); match kalau book di bawahnya.

        Return info order: hash, id, harga, shares, dan nilai USDT.
        """
        if amount > self.limits.max_stake:
            raise LiveError(f"stake {amount} melebihi batas live {self.limits.max_stake}")
        price_d, shares = fit_limit_amounts(amount, price, market.decimal_precision)
        try:
            amounts = self.builder.get_limit_order_amounts(
                LimitHelperInput(
                    side=Side.BUY,
                    price_per_share_wei=to_wei(float(price_d)),
                    quantity_wei=to_wei(float(shares)),
                )
            )
        except PredictSDKError as exc:
            raise LiveError(f"amount order tidak valid: {exc}") from None
        fee_bps = market.fee_rate_bps or 200
        try:
            order = self.builder.build_order(
                "LIMIT",
                BuildOrderInput(
                    side=Side.BUY,
                    token_id=token_id,
                    maker_amount=amounts.maker_amount,
                    taker_amount=amounts.taker_amount,
                    fee_rate_bps=fee_bps,
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                ),
            )
            typed = self.builder.build_typed_data(
                order, is_neg_risk=market.is_neg_risk, is_yield_bearing=market.is_yield_bearing
            )
            order_hash = self.builder.build_typed_data_hash(typed)
            signed = self.builder.sign_typed_data_order(typed)
        except PredictSDKError as exc:
            raise LiveError(f"gagal menyiapkan order: {exc}") from None

        message = dict(typed.message)
        message["side"] = int(message.get("side", SIDE_BUY))
        message["signatureType"] = int(message.get("signatureType", 0))
        payload = {
            "data": {
                "order": {**message, "hash": order_hash, "signature": signed.signature},
                "pricePerShare": str(amounts.price_per_share),
                "strategy": "LIMIT",
            }
        }
        try:
            resp = self.client.create_order(payload, self.jwt())
        except HttpError as exc:
            if exc.status == 401:
                resp = self.client.create_order(payload, self.jwt(force=True))
            elif exc.status == 400:
                raise LiveError(f"order ditolak: {rejected_reason(exc.body)}") from None
            else:
                raise LiveError(f"order gagal: {exc}") from None
        return {
            "order_id": str(resp.get("orderId") or ""),
            "order_hash": str(resp.get("orderHash") or order_hash),
            "price": float(price_d),
            "shares": float(shares),
            "value": float(price_d * shares),
        }

    def order_state(self, order_hash: str) -> dict:
        data = self.client.order_by_hash(order_hash, self.jwt())
        order = data.get("order") or {}
        return {
            "matched": from_wei(data.get("amountFilled") or 0),
            "price": order_price(order),
            "status": str(data.get("status") or "").upper(),
            "order_id": str(data.get("id") or ""),
        }

    def cancel_order(self, order_hash: str) -> dict:
        state = self.order_state(order_hash)
        order_id = state.get("order_id")
        if not order_id:
            raise LiveError(f"order {order_hash[:10]} tidak ditemukan")
        return self.client.remove_orders([order_id], self.jwt())


class LiveEngine(PaperEngine):
    """Ledger akun live: order nyata lewat LiveBroker, dicatat dari fill aktual."""

    live = True  # dipakai Bot: menunggu resolusi resmi, tidak pakai fallback spot

    def __init__(
        self,
        broker: LiveBroker,
        db_path: str,
        start_balance: float,
        account: str,
        limits: LiveLimits | None = None,
        auto_redeem: bool = False,
    ):
        super().__init__(db_path, start_balance, account)
        self.broker = broker
        self.limits = limits or broker.limits
        self.auto_redeem = auto_redeem

    def entry_stake(self, stake: float) -> float:
        """Stake live tidak boleh melebihi batas akun."""
        return min(stake, self.limits.max_stake)

    def redeem(self, market, dry_run: bool = False) -> dict | None:
        """Redeem posisi menang on-chain lewat SDK (butuh BNB gas).

        Posisi yang kalah tidak di-redeem karena payout-nya nol.
        """
        if not self.auto_redeem:
            return None
        pos = self.position_for(market.slug)
        if pos is None or pos["status"] != "WON":
            return None
        outcome = market.resolved_outcome or pos["side"]
        index_set = INDEX_SET.get(outcome)
        if index_set is None or not market.condition_id:
            raise ValueError(f"data redeem {market.slug} tidak lengkap")
        if dry_run:
            return {"status": "dry-run", "market": market.slug, "index_set": index_set}
        try:
            result = self.broker.builder.redeem_positions(
                market.condition_id,
                index_set,
                is_neg_risk=market.is_neg_risk,
                is_yield_bearing=market.is_yield_bearing,
            )
        except Exception as exc:  # noqa: BLE001 - laporkan error SDK apa adanya
            text = str(exc).lower()
            if "no position" in text or "nothing" in text or "balance" in text:
                return {"status": "nothing-to-redeem", "market": market.slug,
                        "reason": str(exc)[:120]}
            raise
        if getattr(result, "success", False) is False:
            cause = getattr(result, "cause", None)
            return {"status": "failed", "market": market.slug, "reason": str(cause)[:120]}
        receipt = getattr(result, "receipt", None)
        tx = getattr(receipt, "transactionHash", None) or ""
        return {"status": "sent", "market": market.slug, "tx": str(tx)[:300]}

    def reconcile(self) -> dict:
        """Bandingkan shares posisi on-chain (API positions) vs ledger OPEN."""
        mismatches = []
        checked = 0
        try:
            onchain = self.broker.client.positions(self.broker.address)
        except Exception as exc:  # noqa: BLE001 - laporkan, jangan crash
            return {"checked": 0, "mismatches": [], "error": str(exc)[:120],
                    "usdt_onchain": self._balance_or_zero(), "cash_ledger": self.balance()}
        by_market: dict[tuple[str, int], float] = {}
        for item in onchain:
            market = item.get("market") or {}
            outcome = item.get("outcome") or {}
            slug = str(market.get("slug") or "")
            index_set = int(outcome.get("indexSet") or 0)
            by_market[(slug, index_set)] = by_market.get((slug, index_set), 0.0) + from_wei(
                item.get("amount") or 0
            )
        rows = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND status = 'OPEN' ORDER BY id",
            (self.account,),
        ).fetchall()
        for pos in rows:
            index_set = INDEX_SET.get(pos["side"])
            if index_set is None:
                continue
            ledger = float(pos["shares"])
            real = by_market.get((pos["market_slug"], index_set), 0.0)
            checked += 1
            if abs(real - ledger) > 0.01:
                mismatches.append(
                    {"market": pos["market_slug"], "side": pos["side"],
                     "ledger": ledger, "onchain": real}
                )
        return {
            "checked": checked,
            "mismatches": mismatches,
            "usdt_onchain": self._balance_or_zero(),
            "cash_ledger": self.balance(),
        }

    def _balance_or_zero(self) -> float:
        try:
            return self.broker.collateral_balance()
        except Exception:  # noqa: BLE001
            return 0.0

    def guard(self, stake: float) -> None:
        if stake > self.limits.max_stake:
            raise ValueError(f"stake {stake} > batas live {self.limits.max_stake}")
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM positions WHERE account = ? AND status IN "
            "('OPEN', 'RESTING', 'UNVERIFIED', 'PENDING')",
            (self.account,),
        ).fetchone()
        if row["n"] >= self.limits.max_open_positions:
            raise ValueError("jumlah posisi open menyentuh batas live")
        today_pnl = sum(row["pnl"] for row in self.daily_stats(1))
        if today_pnl <= -self.limits.max_daily_loss:
            raise ValueError(
                f"batas rugi harian tercapai ({today_pnl:+.2f} <= -{self.limits.max_daily_loss})"
            )

    def _insert_intent(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None,
        btc_price: float | None,
        bb: tuple[float, float, float] | None,
    ) -> int:
        """Catat niat order (PENDING) SEBELUM order dikirim.

        Ini mencegah order kedua kalau proses crash setelah order terkirim:
        baris PENDING sudah ada sehingga market dianggap sudah ditradingkan.
        """
        bb_close, bb_mid, bb_upper, bb_lower = bb if bb else (None, None, None, None)
        values = (
            side, odds, stake, int(time.time()),
            candle_ts, btc_price, bb_close, bb_mid, bb_upper, bb_lower,
        )
        row = self.position_for(market_slug)
        if row is not None:
            self.db.execute(
                """UPDATE positions SET side = ?, odds = ?, stake = ?, shares = 0, fee = 0,
                   entry_ts = ?, candle_ts = ?, btc_price = ?, bb_close = ?, bb_mid = ?,
                   bb_upper = ?, bb_lower = ?, status = 'PENDING' WHERE id = ?""",
                (*values, row["id"]),
            )
            self.db.commit()
            return int(row["id"])
        cur = self.db.execute(
            """INSERT INTO positions
               (account, market_slug, side, odds, stake, shares, fee, entry_ts, candle_ts,
                btc_price, bb_close, bb_mid, bb_upper, bb_lower, status)
               VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""",
            (self.account, market_slug, *values),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def _set_status(self, pid: int, status: str) -> None:
        self.db.execute("UPDATE positions SET status = ? WHERE id = ?", (status, pid))
        self.db.commit()

    def _apply_fill(self, pid: int, spent: float, shares: float, fee: float = 0.0) -> None:
        effective_odds = spent / shares
        self.db.execute(
            "UPDATE positions SET odds = ?, stake = ?, shares = ?, fee = ?, status = 'OPEN' WHERE id = ?",
            (effective_odds, spent, shares, fee, pid),
        )
        self.db.execute(
            "UPDATE accounts SET balance = balance - ? WHERE name = ?", (spent + fee, self.account)
        )
        self.db.commit()

    @staticmethod
    def _fee(fee_rate: float | None, fee_model: str, shares: float, price: float) -> float:
        if not fee_rate:
            return 0.0
        base = min(price, 1 - price) if fee_model == "predict" else price * (1 - price)
        return round(shares * fee_rate * base, 6)

    def open_position(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None = None,
        btc_price: float | None = None,
        bb: tuple[float, float, float] | None = None,
        **kwargs,
    ) -> int | None:
        existing = self.position_for(market_slug)
        if existing is not None and existing["status"] != "FAILED":
            return None
        stake = self.entry_stake(stake)
        self.guard(stake)
        token = kwargs.get("token") or self.broker.token_for(market_slug, side)
        market = kwargs.get("market") or self.broker.market(market_slug)
        cap = min(float(kwargs.get("max_price") or odds), 0.99)

        pid = self._insert_intent(market_slug, side, odds, stake, candle_ts, btc_price, bb)
        try:
            info = self.broker.buy(market, token, stake, cap)
        except Exception:
            self._set_status(pid, "FAILED")
            raise
        # Order LIMIT sudah ada di book; fill dilacak sync_resting berikutnya.
        self.db.execute(
            "UPDATE positions SET status = 'RESTING', order_id = ?, odds = ? WHERE id = ?",
            (info["order_hash"], info["price"], pid),
        )
        self.db.commit()
        return pid

    def sync_resting(self, cutoff_seconds: int = 30, fee_rate: float | None = None,
                     fee_model: str = "predict", **kwargs) -> list[dict]:
        """Lacak LIMIT buy: catat fill, batalkan sisa, atau buang saat cutoff."""
        rows = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND status = 'RESTING' "
            "AND order_id IS NOT NULL ORDER BY id",
            (self.account,),
        ).fetchall()
        events: list[dict] = []
        now = time.time()
        for pos in rows:
            slug = pos["market_slug"]
            suffix = slug.rsplit("-", 1)[-1]
            deadline = int(suffix) + 300 - cutoff_seconds if suffix.isdigit() else None
            try:
                state = self.broker.order_state(pos["order_id"])
            except Exception as exc:  # noqa: BLE001 - order bisa sudah tidak ada
                events.append({"type": "error", "market": slug, "error": str(exc)[:120]})
                continue
            matched, price = state["matched"], state["price"]
            expired = deadline is not None and now >= deadline
            terminal = state["status"] in (
                "CANCELED", "CANCELLED", "EXPIRED", "FILLED", "MATCHED",
            )
            if matched > 0 and price > 0:
                try:  # sisa order tidak dilanjutkan
                    self.broker.cancel_order(pos["order_id"])
                except Exception:  # noqa: BLE001 - mungkin sudah selesai
                    pass
                try:  # angka terakhir setelah cancel
                    latest = self.broker.order_state(pos["order_id"])
                    if latest["matched"] > matched:
                        matched, price = latest["matched"], latest["price"]
                except Exception:  # noqa: BLE001
                    pass
                spent = matched * price
                fee = self._fee(fee_rate, fee_model, matched, price)
                self._apply_fill(pos["id"], spent, matched, fee=fee)
                events.append(
                    {"type": "filled", "market": slug, "shares": matched, "spent": spent}
                )
            elif expired or terminal:
                if expired:
                    try:
                        self.broker.cancel_order(pos["order_id"])
                    except Exception:  # noqa: BLE001
                        pass
                self._set_status(pos["id"], "FAILED")
                events.append({"type": "cancelled", "market": slug})
        return events
