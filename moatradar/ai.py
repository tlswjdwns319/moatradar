"""AI 한 줄 해설(재미나이). 판단은 코드가 하고 AI는 이미 계산된 사실을 디시식 말투로 풀어주기만 한다.

안전장치: 실패하면 None(해설 없이 발송), AI 답에 입력에 없던 숫자가 있으면 버린다.
"""
import json
import os
import re
import urllib.request

MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
_NUM = re.compile(r"\d[\d,]*\.?\d*")

PROMPT = (
    "너는 디시인사이드 헤비 유저 말투의 냉소적인 주식 고수다. 무조건 반말, 상대는 게이라고 부른다.\n"
    "아래 사실만 보고 한두 문장으로 짧게 해설해라. 규칙: 사실에 없는 숫자를 절대 만들지 마라. "
    "매수나 매도를 권하지 마라. 이유를 추측해서 단정하지 마라. 로마숫자와 특수기호를 쓰지 마라. "
    "'AI로서' 같은 말 금지.\n사실:\n{facts}"
)


def _nums(text):
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text)}


def comment(facts, opener=urllib.request.urlopen):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key or not facts:
        return None
    body = {"contents": [{"parts": [{"text": PROMPT.format(facts=facts)}]}]}
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with opener(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception:
        return None
    if not text or not _nums(text) <= _nums(facts):
        return None
    return text
