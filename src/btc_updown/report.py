"""Laporan markdown lengkap per akun (terinspirasi summary akun MT5).

Isi tiap akun: parameter strategi, ringkasan saldo/equity, statistik trading
(gross profit/loss, profit factor, expectancy, drawdown, streak, rata-rata
menang/kalah, UP vs DOWN), statistik harian, posisi terbuka, dan seluruh
riwayat trade dengan waktu entry & solved.
"""

from datetime import UTC, datetime, timedelta

from .config import Config
from .engine import PaperEngine

WIB_OFFSET = timedelta(hours=7)

REPORT_SCOPES: dict[str, str] = {
    "": "all",
    "all": "all",
    "semua": "all",
    "paper": "paper",
    "live": "live",
    "live+paper": "all",
    "paper+live": "all",
    "all+live": "all",
    "both": "all",
}

SCOPE_LABELS = {
    "all": "live + paper",
    "live": "live",
    "paper": "paper",
}


def account_kind(name: str) -> str:
    """Akun live memakai prefix ``LIVE `` (lihat cli.run_live)."""
    return "live" if str(name).upper().startswith("LIVE ") else "paper"


def spec_for_account(name: str, cfg: Config):
    """Cari StrategySpec di config untuk akun (live memakai prefix ``LIVE ``)."""
    base = str(name)
    if account_kind(name) == "live":
        base = base[5:]
    for spec in cfg.strategy_specs:
        if spec.name.lower() == base.lower():
            return spec
    return None


def normalize_scope(raw: str) -> str | None:
    return REPORT_SCOPES.get((raw or "").strip().lower())


def _fmt_ts(ts) -> str:
    if not ts:
        return "-"
    return (datetime.fromtimestamp(int(ts), UTC) + WIB_OFFSET).strftime("%Y-%m-%d %H:%M:%S")


def _fmt_ts_utc(ts) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(int(ts), UTC).strftime("%Y-%m-%d %H:%M:%S")


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _signed_money(value: float) -> str:
    return f"{'+' if value >= 0 else '-'}${abs(value):,.2f}"


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list], aligns: list[str] | None = None) -> str:
    aligns = aligns or ["---"] * len(headers)
    lines = [
        "| " + " | ".join(_cell(h) for h in headers) + " |",
        "| " + " | ".join(aligns) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_cell(c) for c in row) + " |")
    return "\n".join(lines)


def _pf(value: float) -> str:
    return "∞" if value == float("inf") else f"{value:.2f}"


def _account_metrics(engine: PaperEngine, account: str) -> dict:
    st = engine.stats(account)
    rows = engine.trade_rows(account)
    settled = [r for r in rows if r["status"] in ("WON", "LOST")]
    pnls = [float(r["pnl"] or 0.0) for r in settled]

    win_pnls = [p for p in pnls if p > 0]
    loss_pnls = [p for p in pnls if p < 0]
    gross_profit = sum(win_pnls)
    gross_loss = -sum(loss_pnls)
    net = sum(pnls)
    n = len(settled)
    pf = float("inf") if gross_loss == 0 and gross_profit > 0 else (
        0.0 if gross_loss == 0 else gross_profit / gross_loss
    )

    # streak menang/kalah berurutan (count & total $)
    max_win_streak = max_loss_streak = 0
    max_win_sum = max_loss_sum = 0.0
    cur_wins = cur_losses = 0
    cur_win_sum = cur_loss_sum = 0.0
    for r in settled:
        won = r["status"] == "WON"
        p = float(r["pnl"] or 0.0)
        if won:
            cur_wins += 1
            cur_win_sum += p
            cur_losses, cur_loss_sum = 0, 0.0
            if cur_wins > max_win_streak:
                max_win_streak = cur_wins
            max_win_sum = max(max_win_sum, cur_win_sum)
        else:
            cur_losses += 1
            cur_loss_sum += p
            cur_wins, cur_win_sum = 0, 0.0
            if cur_losses > max_loss_streak:
                max_loss_streak = cur_losses
            max_loss_sum = min(max_loss_sum, cur_loss_sum)

    up = [r for r in settled if r["side"] == "Up"]
    down = [r for r in settled if r["side"] == "Down"]

    def _side_stats(items: list) -> dict:
        wins = sum(1 for r in items if r["status"] == "WON")
        return {
            "n": len(items),
            "wins": wins,
            "wr": (wins / len(items) * 100) if items else 0.0,
            "pnl": sum(float(r["pnl"] or 0.0) for r in items),
        }

    open_rows = [r for r in rows if r["status"] in PaperEngine.UNRESOLVED_STATUSES]
    total_fee = sum(float(r["fee"] or 0.0) for r in rows if r["status"] != "FAILED")
    total_payout = sum(float(r["payout"] or 0.0) for r in settled)
    total_payout_fee = sum(float(r["payout_fee"] or 0.0) for r in settled)
    total_stake = sum(float(r["stake"] or 0.0) for r in settled)
    avg_stake = (total_stake / n) if n else 0.0

    return {
        "rows": rows,
        "settled": settled,
        "n": n,
        "wins": st["wins"],
        "losses": st["losses"],
        "win_rate": st["win_rate"],
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "net_profit": net,
        "profit_factor": pf,
        "expectancy": (net / n) if n else 0.0,
        "avg_win": (gross_profit / len(win_pnls)) if win_pnls else 0.0,
        "avg_loss": (-gross_loss / len(loss_pnls)) if loss_pnls else 0.0,
        "largest_win": max(pnls) if pnls else 0.0,
        "largest_loss": min(pnls) if pnls else 0.0,
        "max_dd": st["max_dd"],
        "rel_dd": (st["max_dd"] / st["start_balance"] * 100) if st["start_balance"] else 0.0,
        "max_win_streak": max_win_streak,
        "max_win_streak_sum": max_win_sum,
        "max_loss_streak": max_loss_streak,
        "max_loss_streak_sum": max_loss_sum,
        "avg_odds": st["avg_odds"],
        "avg_stake": avg_stake,
        "total_fee": total_fee,
        "total_payout": total_payout,
        "total_payout_fee": total_payout_fee,
        "total_stake": total_stake,
        "up": _side_stats(up),
        "down": _side_stats(down),
        "open_rows": open_rows,
        "open_cost": sum(float(r["stake"] or 0.0) + float(r["fee"] or 0.0) for r in open_rows),
        "balance": st["balance"],
        "equity": st["equity"],
        "exposure": st["exposure"],
        "start_balance": st["start_balance"],
        "pnl": st["pnl"],
        "roi": st["roi"],
        "streak": st["streak"],
        "best": st["best"],
        "worst": st["worst"],
        "created_at": engine.account_created_at(account),
    }


def _strategy_lines(spec, label: str | None = None) -> list[str]:
    limit = "tanpa batas" if spec.max_price >= 1 else f"{spec.max_price:g}"
    lines = [
        f"- Nama: **{spec.name}**",
        f"- Label: {label or spec.mode}",
        f"- Mode: `{spec.mode}` · periode `{spec.period}` · mult `{spec.mult:g}` · "
        f"max odds `{limit}`",
        f"- Parameter: low `{spec.low:g}` · high `{spec.high:g}` · "
        f"rsi_period `{spec.rsi_period}` · pattern `{spec.pattern or '-'}` · "
        f"reverse `{spec.reverse}`",
        f"- Status: {'aktif' if spec.enabled else 'nonaktif'} · "
        f"paper_only `{spec.paper_only}` · entry frac "
        f"`{spec.entry_min_frac:g}`–`{spec.entry_max_frac:g}`",
    ]
    return lines


def _account_section(
    engine: PaperEngine,
    account: str,
    spec,
    label: str | None,
    m: dict,
) -> list[str]:
    kind = account_kind(account)
    lines: list[str] = []
    lines.append(f"## Akun: {_cell(account)}")
    lines.append("")
    if spec is not None:
        lines.append(f"- Jenis: **{kind}** · status **{'aktif' if spec.enabled else 'nonaktif'}**")
    else:
        lines.append(f"- Jenis: **{kind}** · strategi tidak ditemukan di config saat ini")
    lines.append(f"- Dibuat: {_fmt_ts(m['created_at'])} WIB ({_fmt_ts_utc(m['created_at'])} UTC)")
    if spec is not None:
        lines.extend(_strategy_lines(spec, label))
    lines.append("")

    lines.append("### Ringkasan Akun")
    lines.append("")
    lines.append(
        _table(
            ["Metrik", "Nilai"],
            [
                ["Modal awal", _money(m["start_balance"])],
                ["Saldo (cash)", _money(m["balance"])],
                ["Equity (saldo + exposure)", _money(m["equity"])],
                ["Exposure / modal di posisi terbuka", _money(m["exposure"])],
                ["Biaya entry posisi terbuka", _money(m["open_cost"] - m["exposure"])],
                [
                    "PnL akun (saldo − modal)",
                    f"{_signed_money(m['pnl'])} ({m['roi'] * 100:+.2f}%)",
                ],
                ["PnL trade selesai", _signed_money(m["net_profit"])],
                ["Posisi terbuka", len(m["open_rows"])],
            ],
            ["---", "---:"],
        )
    )
    lines.append("")

    lines.append("### Statistik Trading")
    lines.append("")
    lines.append(
        _table(
            ["Metrik", "Nilai"],
            [
                ["Total trade selesai", m["n"]],
                ["Menang", f"{m['wins']} ({m['win_rate'] * 100:.1f}%)"],
                [
                    "Kalah",
                    f"{m['losses']} ({(100 - m['win_rate'] * 100) if m['n'] else 0:.1f}%)",
                ],
                ["Gross profit", _money(m["gross_profit"])],
                ["Gross loss", _money(m["gross_loss"])],
                ["Net profit (trade selesai)", _signed_money(m["net_profit"])],
                ["Profit factor", _pf(m["profit_factor"])],
                ["Expectancy / trade", _signed_money(m["expectancy"])],
                ["Rata-rata menang", _signed_money(m["avg_win"])],
                ["Rata-rata kalah", _signed_money(m["avg_loss"])],
                ["Menang terbesar", _signed_money(m["largest_win"])],
                ["Kalah terbesar", _signed_money(m["largest_loss"])],
                ["Max drawdown", f"{_money(m['max_dd'])} ({m['rel_dd']:.2f}%)"],
                [
                    "Streak menang terpanjang",
                    f"{m['max_win_streak']} trade ({_signed_money(m['max_win_streak_sum'])})",
                ],
                [
                    "Streak kalah terpanjang",
                    f"{m['max_loss_streak']} trade ({_signed_money(m['max_loss_streak_sum'])})",
                ],
                ["Rata-rata odds", f"{m['avg_odds']:.3f}"],
                ["Rata-rata stake", _money(m["avg_stake"])],
                ["Total stake (selesai)", _money(m["total_stake"])],
                ["Total fee taker (entry)", _money(m["total_fee"])],
                ["Total fee settle", _money(m["total_payout_fee"])],
                ["Total payout", _money(m["total_payout"])],
                [
                    "UP trades",
                    f"{m['up']['n']} · WR {m['up']['wr']:.1f}% · "
                    f"PnL {_signed_money(m['up']['pnl'])}",
                ],
                [
                    "DOWN trades",
                    f"{m['down']['n']} · WR {m['down']['wr']:.1f}% · "
                    f"PnL {_signed_money(m['down']['pnl'])}",
                ],
            ],
            ["---", "---:"],
        )
    )
    lines.append("")

    lines.append("### Statistik Harian (UTC)")
    lines.append("")
    daily = engine.daily_stats(3650, account=account)
    if daily:
        daily_rows = []
        for row in daily:
            wr = (row["wins"] / row["n"] * 100) if row["n"] else 0.0
            daily_rows.append(
                [
                    row["day"],
                    row["n"],
                    row["wins"],
                    row["losses"],
                    f"{wr:.1f}%",
                    _signed_money(row["pnl"]),
                ]
            )
        daily_rows.append(
            [
                "**Total**",
                f"**{m['n']}**",
                f"**{m['wins']}**",
                f"**{m['losses']}**",
                f"**{m['win_rate'] * 100:.1f}%**",
                f"**{_signed_money(m['net_profit'])}**",
            ]
        )
        lines.append(
            _table(
                ["Tanggal", "Trade", "W", "L", "WR", "PnL"],
                daily_rows,
                ["---", "---:", "---:", "---:", "---:", "---:"],
            )
        )
    else:
        lines.append("Belum ada trade yang selesai.")
    lines.append("")

    lines.append(f"### Posisi Terbuka ({len(m['open_rows'])})")
    lines.append("")
    if m["open_rows"]:
        rows = []
        for p in m["open_rows"]:
            rows.append(
                [
                    f"#{p['id']}",
                    _fmt_ts(p["entry_ts"]),
                    _fmt_ts(p["exit_ts"]),
                    p["side"],
                    f"{p['odds']:.3f}",
                    _money(float(p["stake"] or 0.0)),
                    f"{float(p['shares'] or 0.0):.4f}",
                    _money(float(p["fee"] or 0.0)),
                    p["status"],
                    p["market_slug"],
                ]
            )
        lines.append(
            _table(
                [
                    "ID", "Entry (WIB)", "Solved (WIB)", "Side", "Odds",
                    "Stake", "Shares", "Fee", "Status", "Market",
                ],
                rows,
            )
        )
    else:
        lines.append("Tidak ada posisi terbuka.")
    lines.append("")

    lines.append(f"### Riwayat Trade ({len(m['rows'])})")
    lines.append("")
    if m["rows"]:
        rows = []
        for p in m["rows"]:
            pnl = "-" if p["pnl"] is None else _signed_money(float(p["pnl"]))
            payout = "-" if p["payout"] is None else _money(float(p["payout"]))
            rows.append(
                [
                    f"#{p['id']}",
                    _fmt_ts(p["entry_ts"]),
                    _fmt_ts(p["exit_ts"]),
                    p["side"],
                    f"{p['odds']:.3f}",
                    _money(float(p["stake"] or 0.0)),
                    f"{float(p['shares'] or 0.0):.4f}",
                    _money(float(p["fee"] or 0.0)),
                    payout,
                    pnl,
                    p["status"],
                    p["settle_src"] or "-",
                    p["market_slug"],
                ]
            )
        lines.append(
            _table(
                [
                    "ID", "Entry (WIB)", "Solved (WIB)", "Side", "Odds", "Stake",
                    "Shares", "Fee", "Payout", "PnL", "Status", "Source", "Market",
                ],
                rows,
            )
        )
    else:
        lines.append("Belum ada trade.")
    lines.append("")
    return lines


def build_report(
    cfg: Config,
    runtimes: list,
    scope: str = "all",
    now: float | None = None,
    spec_label=None,
) -> tuple[str, str, str] | None:
    """Bangun laporan markdown.

    Return ``(filename, content, caption)`` atau ``None`` kalau tidak ada akun
    yang cocok dengan cakupan (mis. ``live`` tapi belum ada akun live).
    """
    kind = normalize_scope(scope)
    if kind is None:
        kind = "all"
    # Kumpulkan akun dari runtime proses ini + semua akun di ledger DB yang sama
    # (live & paper berbagi data/paper.db), supaya /report live tetap jalan
    # walau proses yang berjalan hanya akun paper, dan sebaliknya.
    known: dict[str, tuple[PaperEngine, object | None]] = {}
    for rt in runtimes:
        known[rt.engine.account] = (rt.engine, rt.spec)
    reader = runtimes[0].engine if runtimes else None
    if reader is not None:
        try:
            db_accounts = reader.accounts()
        except Exception:  # noqa: BLE001 - DB bisa saja sudah tutup
            db_accounts = []
        for name in db_accounts:
            if name not in known:
                known[name] = (reader, spec_for_account(name, cfg))

    selected = [
        (account, engine, spec)
        for account, (engine, spec) in known.items()
        if kind == "all" or account_kind(account) == kind
    ]
    if not selected:
        return None

    now = now if now is not None else datetime.now(UTC).timestamp()
    now_dt = datetime.fromtimestamp(now, UTC)
    scope_label = SCOPE_LABELS.get(kind, kind)
    filename = f"report-{kind if kind != 'all' else 'live+paper'}-{now_dt.strftime('%Y%m%d-%H%M%S')}.md"

    entries = []
    for account, engine, spec in selected:
        m = _account_metrics(engine, account)
        label = spec_label(spec) if (spec is not None and spec_label is not None) else None
        entries.append((account, engine, spec, m, label))

    total_start = sum(m["start_balance"] for *_head, m, _l in entries)
    total_balance = sum(m["balance"] for *_head, m, _l in entries)
    total_equity = sum(m["equity"] for *_head, m, _l in entries)
    total_exposure = sum(m["exposure"] for *_head, m, _l in entries)
    total_pnl = sum(m["pnl"] for *_head, m, _l in entries)
    total_realized = sum(m["net_profit"] for *_head, m, _l in entries)
    total_n = sum(m["n"] for *_head, m, _l in entries)
    total_wins = sum(m["wins"] for *_head, m, _l in entries)
    total_losses = sum(m["losses"] for *_head, m, _l in entries)
    total_gross_profit = sum(m["gross_profit"] for *_head, m, _l in entries)
    total_gross_loss = sum(m["gross_loss"] for *_head, m, _l in entries)
    total_pf = (
        float("inf")
        if total_gross_loss == 0 and total_gross_profit > 0
        else (0.0 if total_gross_loss == 0 else total_gross_profit / total_gross_loss)
    )
    total_open = sum(len(m["open_rows"]) for *_head, m, _l in entries)
    total_dd = sum(m["max_dd"] for *_head, m, _l in entries)
    total_fee = sum(m["total_fee"] for *_head, m, _l in entries)
    roi = (total_pnl / total_start * 100) if total_start else 0.0

    lines: list[str] = []
    lines.append("# Laporan Akun BTC Up/Down 5m")
    lines.append("")
    lines.append(f"- Dibuat: **{_fmt_ts(now)} WIB** ({_fmt_ts_utc(now)} UTC)")
    lines.append(f"- Cakupan: **{scope_label}** ({len(entries)} akun)")
    lines.append(f"- Sumber data: ledger `{cfg.db_path}`")
    lines.append(
        "- **PnL bersih**: `pnl = payout − payout_fee − stake − fee` "
        "(fee taker entry sudah dipotong, fee settle juga). "
        "PnL akun = `saldo − modal awal`."
    )
    lines.append("")

    lines.append("## Ringkasan Gabungan")
    lines.append("")
    lines.append(
        _table(
            ["Metrik", "Nilai"],
            [
                ["Akun", len(entries)],
                ["Modal awal", _money(total_start)],
                ["Saldo (cash)", _money(total_balance)],
                ["Equity (saldo + exposure)", _money(total_equity)],
                ["Exposure / modal di posisi terbuka", _money(total_exposure)],
                ["PnL bersih (saldo − modal)", _signed_money(total_pnl)],
                ["ROI", f"{roi:+.2f}%"],
                ["PnL trade selesai", _signed_money(total_realized)],
                ["Trade selesai", total_n],
                ["Menang / kalah", f"{total_wins} / {total_losses}"],
                [
                    "Win rate",
                    f"{(total_wins / total_n * 100) if total_n else 0:.1f}%",
                ],
                ["Profit factor", _pf(total_pf)],
                ["Σ Max drawdown akun", _money(total_dd)],
                ["Total fee taker (entry)", _money(total_fee)],
                ["Posisi terbuka", total_open],
            ],
            ["---", "---:"],
        )
    )
    lines.append("")

    lines.append("### Ranking Akun")
    lines.append("")
    ranked = sorted(entries, key=lambda item: item[3]["pnl"], reverse=True)
    rank_rows = []
    for i, (account, _engine, _spec, m, _label) in enumerate(ranked, 1):
        rank_rows.append(
            [
                i,
                account,
                account_kind(account),
                _money(m["balance"]),
                _money(m["equity"]),
                _signed_money(m["pnl"]),
                f"{m['roi'] * 100:+.2f}%",
                m["n"],
                f"{m['win_rate'] * 100:.1f}%",
                _pf(m["profit_factor"]),
                _money(m["max_dd"]),
            ]
        )
    lines.append(
        _table(
            [
                "#", "Akun", "Jenis", "Saldo", "Equity", "PnL", "ROI",
                "Trade", "WR", "PF", "Max DD",
            ],
            rank_rows,
            ["---:", "---", "---", "---:", "---:", "---:", "---:", "---:", "---:", "---:", "---:"],
        )
    )
    lines.append("")

    for account, engine, spec, m, label in entries:
        lines.extend(_account_section(engine, account, spec, label, m))

    caption = (
        f"📄 <b>Laporan {scope_label}</b> · {len(entries)} akun\n"
        f"💰 Equity {_money(total_equity)} · PnL {_signed_money(total_pnl)} ({roi:+.2f}%)"
    )
    return filename, "\n".join(lines).rstrip() + "\n", caption
