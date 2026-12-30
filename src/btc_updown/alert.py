"""Kirim alert Telegram saat unit systemd gagal (dipanggil lewat OnFailure=).

Contoh unit: ``deploy/btc-updown-alert@.service``.
"""

import sys

from .config import load_config
from .notify.telegram import Telegram


def message(unit: str) -> str:
    return (
        "🚨 <b>Service berhenti</b>\n"
        f"<code>{unit}</code>\n"
        f"Cek: <code>systemctl status {unit}</code>"
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    unit = args[0] if args else "service"
    cfg = load_config()
    tg = Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id)
    ok = tg.send(message(unit)) if tg.enabled else False
    print("alert terkirim" if ok else "telegram tidak dikonfigurasi")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
