"""Unit test queue command Telegram (tanpa network)."""

import json
import unittest

from btc_updown.notify.telegram import Telegram, _chunks


class TestTelegramQueue(unittest.TestCase):
    def test_poll_drains_queue(self):
        tg = Telegram("token")
        tg._queue.put(("1", "/status"))
        tg._queue.put(("2", "/help"))
        self.assertEqual(tg.poll(), [("1", "/status"), ("2", "/help")])
        self.assertEqual(tg.poll(), [])

    def test_set_commands_payload(self):
        tg = Telegram("token")
        calls = []

        def fake_call(method, payload, timeout=30):
            calls.append((method, payload))
            return {}

        tg._call = fake_call
        self.assertTrue(tg.set_commands([("help", "daftar"), ("/status", "status")]))
        self.assertEqual(calls[0][0], "setMyCommands")
        self.assertEqual(
            json.loads(calls[0][1]["commands"]),
            [
                {"command": "help", "description": "daftar"},
                {"command": "status", "description": "status"},
            ],
        )

    def test_send_without_token_is_noop(self):
        self.assertFalse(Telegram("").send("hi"))

    def test_send_document_posts_multipart(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        tg = Telegram("token", "123")
        with patch("btc_updown.notify.telegram.httpx.post") as post:
            post.return_value = SimpleNamespace(status_code=200)
            self.assertTrue(tg.send_document("report.md", "# isi", caption="laporan"))
        args, kwargs = post.call_args
        self.assertIn("sendDocument", args[0])
        self.assertEqual(kwargs["data"]["chat_id"], "123")
        self.assertEqual(kwargs["files"]["document"][0], "report.md")

    def test_send_document_without_token_is_noop(self):
        self.assertFalse(Telegram("").send_document("report.md", "isi"))

    def test_drain_advances_offset(self):
        tg = Telegram("token")
        calls = []

        def fake_call(method, payload, timeout=30):
            calls.append((method, payload))
            if payload.get("offset") == -1:
                return {"result": [{"update_id": 41}, {"update_id": 42}]}
            return {"result": []}

        tg._call = fake_call
        self.assertEqual(tg.drain(), 43)
        self.assertEqual(calls[-1], ("getUpdates", {"offset": 43, "timeout": 0}))


class TestChunks(unittest.TestCase):
    def test_short_message_is_one_chunk(self):
        self.assertEqual(list(_chunks("a\nb", 100)), ["a\nb"])

    def test_long_message_splits_on_line_boundaries(self):
        text = "\n".join(f"line {i} " + "x" * 30 for i in range(100))
        chunks = list(_chunks(text, 200))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertEqual("\n".join(chunks), text)

    def test_single_huge_line_is_hard_split(self):
        text = "x" * 450
        chunks = list(_chunks(text, 200))
        self.assertEqual([len(c) for c in chunks], [200, 200, 50])
        self.assertEqual("".join(chunks), text)


if __name__ == "__main__":
    unittest.main()
