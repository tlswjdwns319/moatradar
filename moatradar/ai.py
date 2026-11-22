"""AI 한 줄 해설(재미나이). 판단은 코드가 하고 AI는 이미 계산된 사실을 디시식 말투로 풀어주기만 한다.

안전장치: 실패하면 None(해설 없이 발송), AI 답에 입력에 없던 숫자가 있으면 버린다.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

# 앞 모델이 안 되면(프리뷰 미지원, 한도 등) 다음 모델로 넘어간다. 키는 로그에 절대 안 찍는다.
MODELS = [m.strip() for m in os.environ.get("GEMINI_MODELS", "gemini-2.5-flash,gemini-2.0-flash,gemini-2.5-flash-lite").split(",") if m.strip()]
_NUM = re.compile(r"\d[\d,]*\.?\d*")

PROMPT = (
    "너는 디시인사이드 헤비 유저 말투의 냉소적인 주식 고수다. 무조건 반말, 상대는 게이라고 부른다.\n"
    "아래 사실만 보고 한두 문장으로 짧게 해설해라. 규칙: 사실에 없는 숫자를 절대 만들지 마라. "
    "매수나 매도를 권하지 마라. 이유를 추측해서 단정하지 마라. 로마숫자와 특수기호를 쓰지 마라. "
    "'AI로서' 같은 말 금지. 13F, 퍼센트 같은 말은 숫자 없이 글자로만 써라. 아래 사실에 나온 숫자만 그대로 인용해도 된다.\n사실:\n{facts}"
)


def _nums(text):
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text)}


def _log(msg):
    print(f"[ai] {msg}", file=sys.stderr)


def comment(facts, opener=urllib.request.urlopen):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        _log("GEMINI_API_KEY 없음, 해설 생략")
        return None
    if not facts:
        return None
    body = json.dumps({"contents": [{"parts": [{"text": PROMPT.format(facts=facts)}]}]}).encode("utf-8")
    for model in MODELS:
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=body,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            with opener(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except urllib.error.HTTPError as e:
            _log(f"{model} HTTP {e.code}")
            continue
        except Exception as e:
            _log(f"{model} 실패 {type(e).__name__}")
            continue
        extra = _nums(text) - _nums(facts)
        if not text or extra:
            _log(f"{model} 답 버림(입력에 없는 숫자 {sorted(extra)})")
            continue
        return text
    return None
