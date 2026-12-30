"""Notifikasi dan command Telegram (tanpa dependency).

Command dibaca lewat thread long-polling (`getUpdates` timeout 20s) supaya
respons hampir instan, lalu diproses oleh loop utama dari queue.
"""

import html
import json
import queue
import threading
import time

import httpx

from ..feeds.http import post_form

API = "https://api.telegram.org/bot{token}/{method}"
MAX_MESSAGE = 4000


def _sanitize(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


def _chunks(text: str, limit: int = MAX_MESSAGE):
    """Pecah pesan per baris supaya tag HTML tidak terpotong di tengah."""
    if len(text) <= limit:
        yield text
        return
    buffer: list[str] = []
    size = 0
    for line in text.split("\n"):
        if size + len(line) + 1 > limit and buffer:
            yield "\n".join(buffer)
            buffer, size = [], 0
        if len(line) + 1 > limit:  # baris tunggal kepanjangan: potong paksa
            if buffer:
                yield "\n".join(buffer)
                buffer, size = [], 0
            for i in range(0, len(line), limit):
                yield line[i : i + limit]
            continue
        buffer.append(line)
        size += len(line) + 1
    if buffer:
        yield "\n".join(buffer)


class Telegram:
    def __init__(self, token: str, chat_id: str = ""):
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.offset = 0
        self.wake_event: threading.Event | None = None  # di-set loop utama (opsional)
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        # (chat_id, callback_data, message_id, callback_query_id)
        self._callbacks: queue.Queue[tuple[str, str, int, str]] = queue.Queue()
        self._listener: threading.Thread | None = None
        self._listener_stop = threading.Event()

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _call(self, method: str, payload: dict, timeout: float = 30) -> dict | None:
        if not self.enabled:
            return None
        try:
            return post_form(API.format(token=self.token, method=method), payload, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - jangan pernah bocorkan token
            raise RuntimeError(_sanitize(str(exc), self.token)) from None

    # -- outbound ----------------------------------------------------------
    def discover_chat_id(self) -> str | None:
        """Ambil chat id dari pesan terakhir yang masuk ke bot."""
        if not self.enabled or self.chat_id:
            return self.chat_id or None
        resp = self._call("getUpdates", {"timeout": 0, "limit": 50}) or {}
        for upd in reversed(resp.get("result", [])):
            chat = (upd.get("message") or {}).get("chat") or {}
            if chat.get("id") is not None:
                self.chat_id = str(chat["id"])
                return self.chat_id
        return None

    @staticmethod
    def _markup_payload(reply_markup: dict | None) -> str | None:
        if reply_markup is None:
            return None
        return json.dumps(reply_markup, separators=(",", ":"))

    def send(self, text: str, reply_markup: dict | None = None) -> bool:
        """Kirim pesan HTML ke chat. Return False kalau tidak terkirim.

        ``reply_markup`` (opsional) adalah dict inline keyboard Telegram;
        ditempel di chunk terakhir supaya tombol tidak berulang.
        """
        if not self.enabled:
            return False
        if not self.chat_id and not self.discover_chat_id():
            return False
        chunks = list(_chunks(text))
        markup = self._markup_payload(reply_markup)
        for i, chunk in enumerate(chunks):
            payload = {
                "chat_id": self.chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
            if markup is not None and i == len(chunks) - 1:
                payload["reply_markup"] = markup
            self._call("sendMessage", payload)
        return True

    def edit(self, text: str, message_id: int, reply_markup: dict | None = None) -> bool:
        """Edit pesan yang sudah ada (untuk navigasi tombol inline)."""
        if not self.enabled or not self.chat_id:
            return False
        if len(text) > MAX_MESSAGE:
            return False
        payload = {
            "chat_id": self.chat_id,
            "message_id": int(message_id),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        markup = self._markup_payload(reply_markup)
        if markup is not None:
            payload["reply_markup"] = markup
        resp = self._call("editMessageText", payload) or {}
        if resp.get("ok") is False:
            # Klik tombol yang sama dua kali: konten tidak berubah, bukan error.
            return "message is not modified" in str(resp.get("description", "")).lower()
        return True

    def send_document(self, filename: str, content: str, caption: str = "") -> bool:
        """Kirim file teks (mis. laporan .md) ke chat. Return False kalau gagal."""
        if not self.enabled:
            return False
        if not self.chat_id and not self.discover_chat_id():
            return False
        payload = {"chat_id": self.chat_id}
        if caption:
            payload.update({"caption": caption, "parse_mode": "HTML"})
        try:
            resp = httpx.post(
                API.format(token=self.token, method="sendDocument"),
                data=payload,
                files={"document": (filename, content.encode("utf-8"), "text/markdown")},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001 - jangan pernah bocorkan token
            raise RuntimeError(_sanitize(str(exc), self.token)) from None
        return resp.status_code == 200

    def answer_callback(self, callback_id: str, text: str = "") -> bool:
        """Hentikan spinner tombol inline (opsional dengan notifikasi singkat)."""
        if not self.enabled or not callback_id:
            return False
        payload: dict = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text
        self._call("answerCallbackQuery", payload)
        return True

    def set_commands(self, commands: list[tuple[str, str]]) -> bool:
        """Daftarkan menu command di UI Telegram."""
        if not self.enabled:
            return False
        payload = json.dumps(
            [{"command": c.lstrip("/"), "description": d} for c, d in commands]
        )
        self._call("setMyCommands", {"commands": payload})
        return True

    # -- inbound -----------------------------------------------------------
    def drain(self) -> int:
        """Lewati update lama supaya command lama tidak diputar ulang saat start."""
        if not self.enabled:
            return 0
        resp = self._call("getUpdates", {"offset": -1, "timeout": 0}) or {}
        results = resp.get("result", [])
        if results:
            self.offset = max(int(u.get("update_id", 0)) for u in results) + 1
            # Konfirmasi ke Telegram agar update itu tidak dikirim lagi.
            self._call("getUpdates", {"offset": self.offset, "timeout": 0})
        return self.offset

    def start_listener(self, timeout: int = 20) -> bool:
        """Mulai long-polling command di background thread."""
        if not self.enabled:
            return False
        if self._listener is not None and self._listener.is_alive():
            return False
        self._listener_stop.clear()
        self._listener = threading.Thread(
            target=self._listen, args=(timeout,), name="telegram-poll", daemon=True
        )
        self._listener.start()
        return True

    def stop_listener(self) -> None:
        self._listener_stop.set()

    def _listen(self, timeout: int) -> None:
        while not self._listener_stop.is_set():
            try:
                resp = self._call(
                    "getUpdates", {"offset": self.offset, "timeout": timeout}, timeout=timeout + 15
                ) or {}
            except RuntimeError:
                time.sleep(3)  # jaringan bermasalah: coba lagi nanti
                continue
            for upd in resp.get("result", []):
                self.offset = max(self.offset, int(upd.get("update_id", 0)) + 1)
                cb = upd.get("callback_query")
                if cb:
                    data = (cb.get("data") or "").strip()
                    msg = cb.get("message") or {}
                    chat = msg.get("chat") or {}
                    if data and chat.get("id") is not None and msg.get("message_id") is not None:
                        self._callbacks.put(
                            (str(chat["id"]), data, int(msg["message_id"]), str(cb.get("id") or ""))
                        )
                        if self.wake_event is not None:
                            self.wake_event.set()
                    continue
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip()
                chat = msg.get("chat") or {}
                if text and chat.get("id") is not None:
                    self._queue.put((str(chat["id"]), text))
                    if self.wake_event is not None:
                        self.wake_event.set()

    def poll(self) -> list[tuple[str, str]]:
        """Ambil command yang sudah masuk queue (non-blocking)."""
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                return out

    def poll_callbacks(self) -> list[tuple[str, str, int, str]]:
        """Ambil update tombol inline: (chat_id, data, message_id, callback_id)."""
        out = []
        while True:
            try:
                out.append(self._callbacks.get_nowait())
            except queue.Empty:
                return out


def esc(value) -> str:
    return html.escape(str(value), quote=False)
