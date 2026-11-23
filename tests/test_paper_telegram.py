import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from moatradar import paper, paper_telegram


class TelegramLauncherTests(unittest.TestCase):
    def test_unconfigured_does_not_send(self):
        with patch.dict(os.environ, {"PAPER_APP_URL": ""}):
            self.assertFalse(paper_telegram.publish(call=lambda *args: self.fail("should not send"))["sent"])

    def test_private_app_is_pinned_once_and_uses_web_app(self):
        calls = []
        def call(method, body):
            calls.append((method, body))
            return {"type": "private"} if method == "getChat" else {"message_id": 7} if method == "sendMessage" else True
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"MOATRADAR_TG_CHAT_ID": "synthetic"}):
            base = Path(temp) / "paper" / paper.VERSION
            base.mkdir(parents=True)
            (base / "summary.json").write_text(json.dumps(paper.summary(paper.new_account())))
            paper_telegram.publish(temp, "https://example.com/paper", call)
            paper_telegram.publish(temp, "https://example.com/paper", call)
        self.assertEqual(sum(m == "sendMessage" for m, _ in calls), 1)
        self.assertEqual(sum(m == "pinChatMessage" for m, _ in calls), 1)
        payload = next(b for m, b in calls if m == "sendMessage")
        self.assertIn("web_app", payload["reply_markup"]["inline_keyboard"][0][0])

    def test_group_uses_normal_link_not_private_only_web_app(self):
        calls = []
        def call(method, body):
            calls.append((method, body))
            return {"type": "supergroup"} if method == "getChat" else {"message_id": 7} if method == "sendMessage" else True
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"MOATRADAR_TG_CHAT_ID": "synthetic"}):
            base = Path(temp) / "paper" / paper.VERSION
            base.mkdir(parents=True)
            (base / "summary.json").write_text(json.dumps(paper.summary(paper.new_account())))
            paper_telegram.publish(temp, "https://example.com/paper", call)
        button = next(b for m, b in calls if m == "sendMessage")["reply_markup"]["inline_keyboard"][0][0]
        self.assertIn("url", button)
        self.assertFalse(any(m == "setChatMenuButton" for m, _ in calls))

    def test_non_https_url_is_rejected_before_api(self):
        with self.assertRaises(ValueError):
            paper_telegram.publish(app_url="http://example.com", call=lambda *args: self.fail("should not send"))
