"""Konfigurasi bot.

- ``config.yaml``: semua setting bot (bisa diubah dari Telegram).
- ``.env`` / environment: hanya rahasia & identitas (Telegram, akun live).
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .strategy import DEFAULT_STRATEGIES, EntryFilters, StrategySpec

DEFAULT_CONFIG_PATH = Path.cwd() / "config.yaml"
DEFAULT_ENV_FILE = Path.cwd() / ".env"

NOTIFY_LEVELS = ("all", "trades", "settle", "errors", "off")
SKIP_ALERT_MODES = ("digest", "each", "off")


# -- .env (rahasia) ---------------------------------------------------------
def load_env(path: str | Path | None = None) -> None:
    """Parser .env sederhana (KEY=VALUE). Nilai yang sudah ada tidak ditimpa."""
    p = Path(path) if path else DEFAULT_ENV_FILE
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# -- coercion --------------------------------------------------------------
def _as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_choice(value, default: str, choices) -> str:
    if isinstance(value, bool):
        value = "on" if value else "off"
    text = str(value if value is not None else default).strip().lower()
    return text if text in choices else default


def _float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _opt_float(value) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _hours_utc(value) -> tuple[int, ...]:
    """Normalisasi daftar jam UTC (list YAML atau string dipisah koma)."""
    if value is None:
        return ()
    if isinstance(value, str):
        items = [x.strip() for x in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        return ()
    hours = set()
    for item in items:
        try:
            hour = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= hour <= 23:
            hours.add(hour)
    return tuple(sorted(hours))


# -- model -----------------------------------------------------------------
@dataclass
class Config:
    # Rahasia (hanya dari .env / environment)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Akun paper
    start_balance: float = 1000.0
    stake: float = 10.0
    fee_model: str = "predict"  # predict | taker | bps
    fee_rate: float = 0.02  # taker fee (Predict BTC 5m: 0.02)
    fee_bps: float = 0.0  # hanya untuk fee_model "bps"
    settle_fee_bps: float = 0.0  # Predict tidak memungut fee saat settle
    slippage_bps: float = 0.0  # entry sudah di harga ask
    latency_seconds: float = 0.0  # jeda buatan sebelum order (simulasi reaksi)
    use_depth: bool = False  # isi order dengan menyusuri kedalaman order book
    db_path: str = "data/paper.db"

    # Perekam quote (bid/ask asli untuk backtest; lihat quotes.py)
    quotes_enabled: bool = False
    quotes_db_path: str = "data/quotes.db"
    quotes_sample_seconds: float = 15.0  # rekam selama N detik pertama setelah candle 1m tutup
    quotes_levels: int = 5  # level order book yang disimpan (0 = hanya top of book)

    # Strategi (satu akun paper per strategi)
    strategy_specs: tuple[StrategySpec, ...] = DEFAULT_STRATEGIES

    # Trading
    entry_filters: EntryFilters = EntryFilters()
    entry_cutoff_seconds: int = 30
    settle_fallback_seconds: int = 600
    paper_fallback: bool = True  # akun paper boleh settle pakai spot kalau market telat
    paper_latency_seconds: float = 0.0  # simulasi jeda taker sebelum paper fill

    # Market data
    price_provider: str = "binance"
    prefer_websocket: bool = True
    ws_stale_seconds: float = 90.0

    # Runtime
    poll_seconds: float = 5.0
    candle_limit: int = 120

    # Notifikasi
    notify_level: str = "all"  # all | trades | errors | off
    skip_alerts: str = "digest"  # digest | each | off
    daily_summary: bool = True
    daily_summary_hour: int = 0  # UTC

    # Live (opsional; credential hanya di .env)
    live_enabled: bool = False
    live_max_stake: float = 5.0
    live_max_daily_loss: float = 25.0
    live_max_open_positions: int = 2
    live_auto_redeem: bool = False
    live_reconcile_seconds: int = 600  # 0 = mati; cek on-chain vs ledger terjadwal


def parse_strategy_dict(item: dict) -> StrategySpec:
    return StrategySpec(
        name=str(item.get("name") or "strategy"),
        period=_int(item.get("period"), 20),
        mult=_float(item.get("mult"), 2.0),
        mode=str(item.get("mode") or "breakout"),
        max_price=_float(item.get("max_price"), 0.60),
        low=_float(item.get("low"), 30.0),
        high=_float(item.get("high"), 70.0),
        rsi_period=_int(item.get("rsi_period"), 14),
        min_odds=_float(item.get("min_odds"), 0.0),
        min_price=_float(item.get("min_price"), 0.0),
        entry_min_seconds=_int(item.get("entry_min_seconds"), 0),
        entry_max_seconds=_int(item.get("entry_max_seconds"), 0),
        enabled=_as_bool(item.get("enabled"), True),
        paper_only=_as_bool(item.get("paper_only"), False),
        pattern=str(item.get("pattern") or ""),
        entry_min_frac=_float(item.get("entry_min_frac"), 0.0),
        entry_max_frac=_float(item.get("entry_max_frac"), 1.0),
        reverse=_as_bool(item.get("reverse"), False),
    )


def load_config(path: str | Path | None = None, env_path: str | Path | None = None) -> Config:
    """Baca config.yaml + rahasia dari .env."""
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    data = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        data = {}

    paper = data.get("paper") or {}
    trading = data.get("trading") or {}
    market = data.get("market") or {}
    runtime = data.get("runtime") or {}
    notif = data.get("notifications") or {}
    live = data.get("live") or {}
    quotes = data.get("quotes") or {}

    raw_specs = data.get("strategies")
    specs = [
        parse_strategy_dict(item)
        for item in (raw_specs or [])
        if isinstance(item, dict)
    ]

    cfg = Config(
        start_balance=_float(paper.get("start_balance"), 1000.0),
        stake=_float(paper.get("stake"), 10.0),
        fee_model=_as_choice(paper.get("fee_model"), "predict", ("predict", "taker", "bps")),
        fee_rate=_float(paper.get("fee_rate"), 0.02),
        fee_bps=_float(paper.get("fee_bps"), 0.0),
        settle_fee_bps=_float(paper.get("settle_fee_bps"), 0.0),
        slippage_bps=_float(paper.get("slippage_bps"), 0.0),
        latency_seconds=_float(paper.get("latency_seconds"), 0.0),
        use_depth=_as_bool(paper.get("use_depth"), False),
        db_path=str(paper.get("db_path") or "data/paper.db"),
        quotes_enabled=_as_bool(quotes.get("enabled"), False),
        quotes_db_path=str(quotes.get("db_path") or "data/quotes.db"),
        quotes_sample_seconds=_float(quotes.get("sample_seconds"), 15.0),
        quotes_levels=_int(quotes.get("levels"), 5),
        # `strategies: []` eksplisit berarti kosong; key yang tidak ada = default.
        strategy_specs=tuple(specs) if raw_specs is not None else DEFAULT_STRATEGIES,
        entry_filters=EntryFilters(
            min_price=_float(trading.get("min_entry_price"), 0.0),
            skip_price_min=_opt_float(trading.get("skip_price_min")),
            skip_price_max=_opt_float(trading.get("skip_price_max")),
            blocked_hours_utc=_hours_utc(trading.get("blocked_hours_utc")),
            pattern_bb_pos_min=_opt_float(trading.get("pattern_bb_pos_min")),
            pattern_bb_pos_max=_opt_float(trading.get("pattern_bb_pos_max")),
        ),
        entry_cutoff_seconds=_int(trading.get("entry_cutoff_seconds"), 30),
        settle_fallback_seconds=_int(trading.get("settle_fallback_seconds"), 600),
        paper_fallback=_as_bool(trading.get("paper_fallback"), True),
        paper_latency_seconds=_float(trading.get("paper_latency_seconds"), 0.0),
        price_provider=str(market.get("price_provider") or "binance").lower(),
        prefer_websocket=_as_bool(market.get("prefer_websocket"), True),
        ws_stale_seconds=_float(market.get("ws_stale_seconds"), 90.0),
        poll_seconds=_float(runtime.get("poll_seconds"), 5.0),
        candle_limit=_int(runtime.get("candle_limit"), 120),
        notify_level=_as_choice(notif.get("level"), "all", NOTIFY_LEVELS),
        skip_alerts=_as_choice(notif.get("skip_alerts"), "digest", SKIP_ALERT_MODES),
        daily_summary=_as_bool(notif.get("daily_summary"), True),
        daily_summary_hour=_int(notif.get("daily_summary_hour"), 0),
        live_enabled=_as_bool(live.get("enabled"), False),
        live_max_stake=_float(live.get("max_stake"), 5.0),
        live_max_daily_loss=_float(live.get("max_daily_loss"), 25.0),
        live_max_open_positions=_int(live.get("max_open_positions"), 2),
        live_auto_redeem=_as_bool(live.get("auto_redeem"), False),
        live_reconcile_seconds=_int(live.get("reconcile_seconds"), 600),
    )
    return apply_env(cfg, env_path)


def apply_env(cfg: Config, env_path: str | Path | None = None) -> Config:
    """Isi rahasia dari .env / environment (tidak pernah dari config.yaml)."""
    load_env(env_path)
    cfg.telegram_bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    cfg.telegram_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    return cfg


# -- update YAML tanpa menghapus komentar ------------------------------------
def _fmt_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def update_env_value(path: str | Path, key: str, value: str) -> None:
    """Set satu ``KEY=VALUE`` di .env tanpa menyentuh komentar/baris lain."""
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    for i, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}\s*=", line):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def update_yaml_scalar(path: str | Path, dotted_key: str, value) -> None:
    """Set satu scalar YAML (mis. ``runtime.poll_seconds``) di file.

    Hanya baris terkait yang diubah, jadi komentar dan struktur lain tetap.
    """
    p = Path(path)
    section, _, key = dotted_key.partition(".")
    if not key:
        section, key = "", section
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    formatted = _fmt_scalar(value)

    if not section:
        for i, line in enumerate(lines):
            if re.match(rf"^{re.escape(key)}\s*:", line):
                lines[i] = f"{key}: {formatted}"
                break
        else:
            lines.append(f"{key}: {formatted}")
    else:
        sec_idx = next(
            (i for i, line in enumerate(lines) if re.match(rf"^{re.escape(section)}\s*:", line)),
            None,
        )
        if sec_idx is None:
            lines += ["", f"{section}:", f"  {key}: {formatted}"]
        else:
            end = len(lines)
            for j in range(sec_idx + 1, len(lines)):
                line = lines[j]
                if line.strip() and not line.startswith((" ", "\t")):
                    end = j
                    break
            for j in range(sec_idx + 1, end):
                match = re.match(rf"^(\s*){re.escape(key)}\s*:\s*(.*?)(\s+#.*)?$", lines[j])
                if match:
                    indent, comment = match.group(1), match.group(3) or ""
                    lines[j] = f"{indent}{key}: {formatted}{comment}"
                    break
            else:
                lines.insert(end, f"  {key}: {formatted}")

    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def update_strategy_enabled(path: str | Path, name: str, enabled: bool) -> None:
    """Set ``enabled`` pada satu item di daftar ``strategies`` config.yaml."""
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines()
    value = "true" if enabled else "false"

    sec = next((i for i, line in enumerate(lines) if re.match(r"^strategies\s*:", line)), None)
    if sec is None:
        raise ValueError("section strategies tidak ditemukan di config.yaml")

    end = len(lines)
    for j in range(sec + 1, len(lines)):
        if lines[j].strip() and not lines[j].startswith((" ", "\t")):
            end = j
            break

    item_start = None
    for j in range(sec + 1, end):
        match = re.match(r"^\s*-\s*name\s*:\s*(.+?)\s*$", lines[j])
        if match and match.group(1).strip("\"'") == name:
            item_start = j
            break
    if item_start is None:
        raise ValueError(f"strategi {name!r} tidak ditemukan di config.yaml")

    item_end = end
    for j in range(item_start + 1, end):
        if re.match(r"^\s*-\s*", lines[j]):
            item_end = j
            break

    for j in range(item_start, item_end):
        match = re.match(r"^(\s*)enabled\s*:", lines[j])
        if match:
            comment = ""
            tail = lines[j].split("#", 1)
            if len(tail) == 2:
                comment = "  #" + tail[1]
            lines[j] = f"{match.group(1)}enabled: {value}{comment}"
            break
    else:
        indent = re.match(r"^(\s*)", lines[item_start]).group(1) + "  "
        lines.insert(item_start + 1, f"{indent}enabled: {value}")

    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
