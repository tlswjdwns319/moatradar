"""Optional pinned app launcher. Uses the existing bot only inside Actions."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def api(method, body, opener=urllib.request.urlopen):
    token = os.environ.get("MOATRADAR_TG_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Existing Telegram bot token is not configured")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with opener(request, timeout=30) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as error:
        # Do not propagate the credential-bearing request URL into logs.
        raise RuntimeError(f"Telegram {method} failed: HTTP {error.code}") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram {method} was rejected")
    return result["result"]


def publish(data_dir="data", app_url=None, call=api):
    from .paper import VERSION
    app_url = app_url or os.environ.get("PAPER_APP_URL", "").strip()
    if not app_url:
        return {"status": "APP_URL_NOT_CONFIGURED", "sent": False}
    parsed = urllib.parse.urlparse(app_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("A deployed HTTPS app URL is required")
    chat = os.environ.get("MOATRADAR_TG_CHAT_ID", "").strip()
    if not chat:
        raise RuntimeError("Existing Telegram destination is not configured")
    base = Path(data_dir) / "paper" / VERSION
    summary = json.loads((base / "summary.json").read_text(encoding="utf-8"))
    state_path = base / "telegram_launcher.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    info = call("getChat", {"chat_id": chat})
    button = {"text": "모의투자 계좌 열기"}
    button["web_app" if info["type"] == "private" else "url"] = {"url": app_url} if info["type"] == "private" else app_url
    text = (f"MoatRadar 모의투자\n실제 돈 사용 안 함\n"
            f"가상 총자산 ${summary['equity']:,.2f} | 수익률 {summary['return']:+.2%}\n"
            f"관측 {summary['sessions']}회 | 전체 계좌와 거래 내역은 아래에서 확인")
    payload = {"chat_id": chat, "text": text, "reply_markup": {"inline_keyboard": [[button]]},
               "disable_web_page_preview": True}
    previous = json.dumps([text, button], sort_keys=True)
    if state.get("content") != previous:
        if state.get("message_id"):
            call("editMessageText", {**payload, "message_id": state["message_id"]})
        else:
            message = call("sendMessage", {**payload, "disable_notification": True})
            state["message_id"] = message["message_id"]
        state["content"] = previous
        state_path.write_text(json.dumps(state), encoding="utf-8")
    if not state.get("pinned"):
        call("pinChatMessage", {"chat_id": chat, "message_id": state["message_id"], "disable_notification": True})
        state["pinned"] = True
        state_path.write_text(json.dumps(state), encoding="utf-8")
    if info["type"] == "private" and state.get("menu_url") != app_url:
        call("setChatMenuButton", {"chat_id": chat, "menu_button": {"type": "web_app", "text": "모의계좌", "web_app": {"url": app_url}}})
        state["menu_url"] = app_url
        state_path.write_text(json.dumps(state), encoding="utf-8")
    return {"status": "PINNED_APP_LAUNCHER", "sent": True}


if __name__ == "__main__":
    print(json.dumps(publish(), ensure_ascii=True))
