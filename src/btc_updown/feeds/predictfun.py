"""Predict.fun (BNB Chain): market data + odds WebSocket.

Sumber:
- REST  : ``https://api.predict.fun/v1`` (butuh ``x-api-key`` dari .env)
- WS    : ``wss://ws.predict.fun/ws`` (topik ``predictTopOfBook/{marketId}``)

WebSocket adalah sumber odds utama; REST quote dipakai saat stream belum ada
atau basi. Harga order book di API adalah sisi Yes; sisi No diturunkan
``1 - harga Yes``.
"""

import json
import os
import threading
import time
from datetime import datetime

from ..models import DOWN, UP, Market
from .http import HttpError, get_json, request_json

try:  # pragma: no cover - tergantung environment
    from websockets.sync.client import connect as ws_connect

    WS_AVAILABLE = True
except ImportError:  # pragma: no cover
    ws_connect = None
    WS_AVAILABLE = False

API_URL = "https://api.predict.fun"
WS_URL = "wss://ws.predict.fun/ws"
SERIES_SLUG = "btc-updown-5m"
MARKET_INTERVAL_SECONDS = 300


# -- helpers ---------------------------------------------------------------
def aligned_start(ts: float | None = None) -> int:
    ts = int(ts if ts is not None else time.time())
    return ts - ts % MARKET_INTERVAL_SECONDS


def market_slug(ts: float | None = None) -> str:
    return f"btc-updown-5m-{aligned_start(ts)}"


def _ts(value: str | None) -> int:
    if not value:
        return 0
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def parse_round(round_data: dict) -> Market | None:
    """Ubah satu round Predict (category) menjadi Market."""
    markets = (round_data or {}).get("markets") or []
    if not markets:
        return None
    raw = markets[0]
    outcomes = raw.get("outcomes") or []
    names = [str(o.get("name")) for o in outcomes]
    # onChainId adalah tokenId yang dipakai order; positionId hanya dipakai redeem.
    position_ids = [str(o.get("onChainId") or o.get("positionId") or "") for o in outcomes]

    yes = next((o for o in outcomes if o.get("indexSet") == 1), outcomes[0] if outcomes else {})
    best_ask = (yes.get("bestAsk") or {}).get("price")
    best_bid = (yes.get("bestBid") or {}).get("price")
    best_ask = float(best_ask) if best_ask is not None else None
    best_bid = float(best_bid) if best_bid is not None else None

    yes_price = None
    if best_ask is not None and best_bid is not None:
        yes_price = (best_ask + best_bid) / 2
    elif best_ask is not None:
        yes_price = best_ask
    elif best_bid is not None:
        yes_price = best_bid
    prices: list[float] = []
    if yes_price is not None:
        prices = [round(yes_price, 6), round(1 - yes_price, 6)]

    resolution = raw.get("resolution") or {}
    resolved = None
    if str(raw.get("status") or "").upper() == "RESOLVED" and resolution.get("name"):
        resolved = str(resolution["name"])

    status = str(round_data.get("status") or "").upper()
    return Market(
        slug=str(round_data.get("slug") or ""),
        condition_id=str(raw.get("conditionId") or ""),
        question=str(raw.get("question") or round_data.get("title") or ""),
        outcomes=names,
        token_ids=position_ids,
        outcome_prices=prices,
        best_bid=best_bid,
        best_ask=best_ask,
        start_ts=_ts(round_data.get("startsAt")),
        end_ts=_ts(round_data.get("endsAt")),
        active=status == "OPEN",
        closed=status in ("RESOLVED", "CLOSED"),
        resolved_outcome=resolved,
        venue_id=str(raw.get("id") or ""),
        fee_rate_bps=int(raw.get("feeRateBps") or 0),
        is_neg_risk=bool(raw.get("isNegRisk")),
        is_yield_bearing=bool(raw.get("isYieldBearing")),
        decimal_precision=int(raw.get("decimalPrecision") or 2),
        trading_status=str(raw.get("tradingStatus") or ""),
    )


def apply_top_of_book(books: dict[str, dict], msg: dict) -> bool:
    """Update state dari satu pesan WS.

    Return True kalau pesan itu heartbeat (harus di-echo oleh koneksi).
    """
    if not isinstance(msg, dict):
        return False
    if msg.get("topic") == "heartbeat":
        return True
    if msg.get("type") != "M":
        return False
    topic = str(msg.get("topic") or "")
    if not topic.startswith("predictTopOfBook/"):
        return False
    data = msg.get("data") or {}
    market_id = str(data.get("marketId") or topic.split("/", 1)[-1])
    book = {}
    ask, bid = data.get("bestAsk"), data.get("bestBid")
    if isinstance(ask, list) and ask:
        book["ask"] = float(ask[0])
    if isinstance(bid, list) and bid:
        book["bid"] = float(bid[0])
    if book:
        book["ts"] = time.time()
        books[market_id] = book
    return False


def walk_levels(levels, stake: float) -> tuple[float, float, float] | None:
    """(harga rata-rata, nilai terisi, shares) dari menyusuri ``levels`` berurut.

    ``levels`` = daftar (harga, size) dari termurah. Return None kalau tidak ada yang terisi.
    """
    remaining, spent, shares = stake, 0.0, 0.0
    for price, size in levels:
        cost = price * size
        take = min(cost, remaining)
        if take <= 0:
            break
        spent += take
        shares += take / price
        remaining -= take
        if remaining <= 1e-9:
            break
    if shares <= 0 or spent <= 0:
        return None
    return spent / shares, spent, shares


# -- REST client -----------------------------------------------------------
class PredictFunClient:
    def __init__(self, api_key: str | None = None, base_url: str = API_URL, timeout: float = 20):
        self.api_key = (
            api_key if api_key is not None else os.environ.get("PREDICTFUN_API_KEY", "")
        ).strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _headers(self, jwt: str | None = None) -> dict:
        headers = {"x-api-key": self.api_key}
        if jwt:
            headers["Authorization"] = f"Bearer {jwt}"
        return headers

    def _get(self, path: str, params: dict | None = None, jwt: str | None = None) -> dict:
        if not self.api_key:
            raise RuntimeError("PREDICTFUN_API_KEY belum diisi (.env)")
        return get_json(
            self.base_url + path,
            params,
            headers=self._headers(jwt),
            timeout=self.timeout,
        )

    def _post(self, path: str, payload: dict, jwt: str | None = None) -> dict:
        if not self.api_key:
            raise RuntimeError("PREDICTFUN_API_KEY belum diisi (.env)")
        return request_json(
            "POST",
            self.base_url + path,
            payload=payload,
            headers=self._headers(jwt),
            timeout=self.timeout,
        )

    def rounds(self, status: str = "ACTIVE", first: int = 2) -> list[dict]:
        resp = self._get(
            f"/v1/series/{SERIES_SLUG}/rounds", {"status": status, "first": first}
        )
        return (resp or {}).get("data", [])

    def fetch_market(self, slug: str) -> Market | None:
        """Market berdasarkan slug round (aktif maupun sudah selesai)."""
        try:
            resp = self._get(f"/v1/categories/{slug}")
        except HttpError as exc:
            if exc.status == 404:
                return None
            raise
        data = (resp or {}).get("data")
        return parse_round(data) if data else None

    def quote(self, market_id: str) -> dict:
        resp = self._get(f"/v1/markets/{market_id}/quote")
        return (resp or {}).get("data") or {}

    def orderbook(self, market_id: str) -> dict:
        """Kedalaman order book (asks/bids) satu market."""
        resp = self._get(f"/v1/markets/{market_id}/orderbook")
        return (resp or {}).get("data") or {}

    def timeseries(
        self, market_id: str, from_ts: int, to_ts: int, resolution: str = "1m"
    ) -> list[dict]:
        resp = self._get(
            f"/v1/markets/{market_id}/timeseries",
            {
                "metric": "chance",
                "from": int(from_ts),
                "to": int(to_ts),
                "resolution": resolution,
            },
        )
        return ((resp or {}).get("data") or {}).get("series", [])

    # -- akun & order (butuh JWT) -------------------------------------------
    def auth_message(self) -> str:
        resp = self._get("/v1/auth/message")
        return str(((resp or {}).get("data") or {}).get("message") or "")

    def login(self, signer: str, message: str, signature: str) -> str:
        resp = self._post("/v1/auth", {"signer": signer, "message": message, "signature": signature})
        return str(((resp or {}).get("data") or {}).get("token") or "")

    def create_order(self, payload: dict, jwt: str) -> dict:
        resp = self._post("/v1/orders", payload, jwt=jwt)
        return (resp or {}).get("data") or {}

    def order_by_hash(self, order_hash: str, jwt: str) -> dict:
        resp = self._get(f"/v1/orders/{order_hash}", jwt=jwt)
        return (resp or {}).get("data") or {}

    def remove_orders(self, ids: list[str], jwt: str) -> dict:
        resp = self._post("/v1/orders/remove", {"data": {"ids": ids}}, jwt=jwt)
        return resp or {}


# -- WebSocket odds stream --------------------------------------------------
class PredictBookStream:
    """Thread WebSocket top-of-book untuk satu market aktif."""

    def __init__(self, api_key: str, url: str = WS_URL):
        self.api_key = api_key
        self.url = url
        self._lock = threading.Lock()
        self._books: dict[str, dict] = {}
        self._market_id: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn = None
        self._conn_lock = threading.Lock()

    def set_market(self, market_id: str) -> None:
        market_id = str(market_id)
        with self._lock:
            if market_id == self._market_id:
                return
            self._market_id = market_id
        self._restart()

    def top(self, market_id: str) -> dict:
        with self._lock:
            return dict(self._books.get(str(market_id)) or {})

    def _restart(self) -> None:
        self._stop.set()
        with self._conn_lock:
            conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._stop = threading.Event()
        with self._lock:
            market_id = self._market_id
        if not market_id or ws_connect is None:
            return
        self._thread = threading.Thread(target=self._run, name="predict-topofbook-ws", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            with self._lock:
                market_id = self._market_id
            if not market_id:
                return
            try:
                with ws_connect(
                    self.url,
                    additional_headers={"x-api-key": self.api_key},
                    open_timeout=10,
                    close_timeout=2,
                    max_size=2**22,
                ) as ws:
                    with self._conn_lock:
                        self._conn = ws
                    ws.send(
                        json.dumps(
                            {
                                "method": "subscribe",
                                "requestId": 1,
                                "params": [f"predictTopOfBook/{market_id}"],
                            }
                        )
                    )
                    backoff = 1
                    for raw in ws:
                        if self._stop.is_set():
                            break
                        try:
                            msg = json.loads(raw)
                        except (TypeError, json.JSONDecodeError):
                            continue
                        with self._lock:
                            heartbeat = apply_top_of_book(self._books, msg)
                        if heartbeat:
                            try:
                                ws.send(
                                    json.dumps({"method": "heartbeat", "data": msg.get("data")})
                                )
                            except Exception:  # noqa: BLE001 - koneksi mungkin tertutup
                                break
            except Exception:  # noqa: BLE001 - reconnect
                pass
            finally:
                with self._conn_lock:
                    self._conn = None
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, 30)

    def stop(self) -> None:
        self._stop.set()
        with self._conn_lock:
            conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)


class PredictOdds:
    """Odds provider: WebSocket top-of-book utama, REST quote fallback."""

    def __init__(
        self,
        client: PredictFunClient | None = None,
        prefer_ws: bool = True,
        stale_seconds: float = 90.0,
    ):
        self.client = client or PredictFunClient()
        self.stale_seconds = stale_seconds
        self.stream = (
            PredictBookStream(self.client.api_key)
            if (prefer_ws and WS_AVAILABLE and self.client.api_key)
            else None
        )
        self._book_cache: dict[str, tuple[float, dict]] = {}

    @property
    def websocket_active(self) -> bool:
        return self.stream is not None

    def update_market(self, market: Market) -> None:
        if self.stream is not None and market.venue_id:
            self.stream.set_market(market.venue_id)

    def _top(self, market: Market) -> dict:
        if self.stream is not None and market.venue_id:
            top = self.stream.top(market.venue_id)
            # Abaikan top-of-book WS yang basi: lebih baik quote REST terbaru.
            if top and time.time() - float(top.get("ts") or 0) <= self.stale_seconds:
                return {**top, "src": "ws"}
        if not market.venue_id:
            return {}
        try:
            quote = self.client.quote(market.venue_id)
        except (HttpError, OSError, RuntimeError):
            return {}
        ask = (quote.get("bestAsk") or {}).get("price")
        bid = (quote.get("bestBid") or {}).get("price")
        top = {"src": "rest"}
        if ask is not None:
            top["ask"] = float(ask)
        if bid is not None:
            top["bid"] = float(bid)
        return top

    def entry_ask(self, market: Market, side: str) -> tuple[float | None, str]:
        """Harga entry: ask Yes untuk Up, 1 - bid Yes untuk Down."""
        top = self._top(market)
        ask, bid = top.get("ask"), top.get("bid")
        if side == UP:
            if ask is not None:
                return ask, "yes-ask"
            price = market.price_for(UP)
            if price is not None:
                return price, "market-mid"
        else:
            if bid is not None:
                return round(1 - bid, 6), "no-ask(1-yes-bid)"
            price = market.price_for(DOWN)
            if price is not None:
                return price, "market-mid"
        return None, "none"

    def order_book(self, market: Market, ttl: float = 2.0) -> dict:
        """Order book penuh (REST) dengan cache singkat per market."""
        if not market.venue_id:
            return {}
        now = time.time()
        cached = self._book_cache.get(market.venue_id)
        if cached and now - cached[0] < ttl:
            return cached[1]
        try:
            book = self.client.orderbook(market.venue_id)
        except (HttpError, OSError, RuntimeError):
            return {}
        self._book_cache[market.venue_id] = (now, book)
        return book

    @staticmethod
    def _levels(raw) -> list[tuple[float, float]]:
        levels = []
        for level in raw or []:
            try:
                if isinstance(level, dict):
                    price, size = level.get("price"), level.get("size")
                else:
                    price, size = level[0], level[1]
                price, size = float(price), float(size)
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            if 0 < price < 1 and size > 0:
                levels.append((price, size))
        return sorted(levels, key=lambda x: x[0])

    def fill_plan(
        self, market: Market, side: str, stake: float
    ) -> tuple[float, float, float] | None:
        """(harga rata-rata, nilai terisi, shares) dengan menyusuri order book.

        Up memakan ask Yes; Down memakan bid Yes dengan harga ``1 - bid``.
        Return None kalau book tidak tersedia (pemanggil pakai harga top).
        """
        book = self.order_book(market)
        if not book or stake <= 0:
            return None
        if side == UP:
            levels = self._levels(book.get("asks"))
        else:
            levels = self._levels(
                [(round(1 - float(p), 6), s) for p, s in self._levels(book.get("bids"))]
            )
        return walk_levels(levels, stake)

    def book_snapshot(self, market: Market, levels: int = 5) -> dict:
        """Snapshot untuk perekam quote: top-of-book (sumber sama dengan entry)
        plus ``levels`` level order book REST teratas.

        Semua harga adalah harga token Yes (UP). Order book diambil langsung
        (bukan dari cache ``order_book``) supaya tidak mengganggu cache entry.
        """
        top = self._top(market)
        snap: dict = {
            "bid": top.get("bid"),
            "ask": top.get("ask"),
            "src": top.get("src", "none"),
            "bids": [],
            "asks": [],
            "bid_size": None,
            "ask_size": None,
        }
        if levels > 0 and market.venue_id:
            try:
                book = self.client.orderbook(market.venue_id)
            except (HttpError, OSError, RuntimeError):
                book = {}
            snap["asks"] = self._levels(book.get("asks"))[:levels]
            snap["bids"] = self._levels(book.get("bids"))[-levels:]
            if snap["asks"]:
                snap["ask_size"] = snap["asks"][0][1]
            if snap["bids"]:
                snap["bid_size"] = snap["bids"][-1][1]
        return snap

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
