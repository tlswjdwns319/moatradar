"""AI 한 줄 해설(재미나이). 판단은 코드가 하고 AI는 이미 계산된 사실을 디시식 말투로 풀어주기만 한다.

안전장치: 실패하면 None(해설 없이 발송), AI 답에 입력에 없던 숫자가 있으면 버린다.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

# 앞 모델이 안 되면(프리뷰 미지원, 한도 등) 다음 모델로 넘어간다. 키는 로그에 절대 안 찍는다.
# v5 엔진과 같은 순서(센 모델부터). 계정이 실제로 쓸 수 있는 모델 목록과 교집합만 시도한다.
PREFERRED = ["gemini-3.1-pro-preview", "gemini-pro-latest", "gemini-flash-latest", "gemini-2.5-flash", "gemini-3.5-flash"]
BASE = "https://generativelanguage.googleapis.com/v1beta"
_state = {"order": None, "dead": False}   # dead: 이번 실행에서 모든 모델이 실패하면 남은 해설 호출은 안 한다(한도와 비용 보호)
_NUM = re.compile(r"\d[\d,]*\.?\d*")

PROMPT = (
    "너는 디시인사이드 헤비 유저 말투의 냉소적인 주식 고수다. 무조건 반말, 상대는 게이라고 부른다.\n"
    "아래 사실만 보고 딱 한 문장, 공백 포함 50자 안쪽으로, 디시 댓글처럼 빡세게 조롱해라. 단 중학생도 알아듣게 이게 무슨 뜻인지(이기는 중인지, 지는 중인지, 규칙이 시켜서 산 건지, 아직 초반이라 의미 없는지) 쉬운 말로 한마디를 꼭 넣어라. 규칙: 사실에 없는 숫자를 절대 만들지 마라. "
    "매수나 매도를 권하지 마라. 이유를 추측해서 단정하지 마라. 로마숫자와 특수기호를 쓰지 마라. "
    "날짜와 숫자는 아예 쓰지 마라(기준분기 같은 말도 쓰지 마라). 영어를 섞지 마라. 완성된 한국어 문장으로만 답해라. 'AI로서' 같은 말 금지. 13F, 퍼센트, 월, 분기 같은 말은 숫자 없이 글자로만 써라. 아래 사실에 나온 숫자만 그대로 인용해도 된다.\n사실:\n{facts}"
)


def _nums(text):
    # 쉼표, 끝 마침표, 앞자리 0을 무시하고 비교한다(09월과 9월은 같은 숫자)
    out = set()
    for n in _NUM.findall(text):
        n = n.replace(",", "").rstrip(".")
        out.add(n.lstrip("0") or "0")
    return out


def _drop(model):
    _state["order"] = [m for m in (_state["order"] or []) if m != model]


def _log(msg):
    print(f"[ai] {msg}", file=sys.stderr)


def _available(key, opener):
    req = urllib.request.Request(f"{BASE}/models?pageSize=200", headers={"x-goog-api-key": key})
    with opener(req, timeout=30) as r:
        items = json.loads(r.read().decode("utf-8")).get("models", [])
    return {i["name"].split("/")[-1] for i in items if "generateContent" in i.get("supportedGenerationMethods", [])}


def _order(key, opener):
    if _state["order"] is None:
        try:
            names = _available(key, opener)
            order = [m for m in PREFERRED if m in names]
            if not order:  # 선호 목록이 하나도 없으면 flash 계열 아무거나
                order = sorted(n for n in names if "flash" in n and "image" not in n and "tts" not in n)[:3]
            _log(f"사용 가능 모델 {len(names)}개, 시도 순서 {order}")
        except Exception as e:
            _log(f"모델 목록 조회 실패 {type(e).__name__}, 기본 목록 사용")
            order = list(PREFERRED)
        _state["order"] = order
    return _state["order"]


def _drop(model):
    _state["order"] = [m for m in (_state["order"] or []) if m != model]


def _log(msg):
    print(f"[ai] {msg}", file=sys.stderr)


def comment(facts, opener=urllib.request.urlopen):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        _log("GEMINI_API_KEY 없음, 해설 생략")
        return None
    if not facts:
        return None
    if _state["dead"]:
        return None   # 이번 실행에서 이미 전부 실패했다. 같은 실패를 거래마다 반복하지 않는다
    body = json.dumps({"contents": [{"parts": [{"text": PROMPT.format(facts=facts)}]}],
                       "generationConfig": {"maxOutputTokens": 2048}}).encode("utf-8")
    for model in list(_order(key, opener)):
        req = urllib.request.Request(
            f"{BASE}/models/{model}:generateContent",
            data=body,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        text = None
        for attempt in (1, 2, 3):  # 503, 시간초과, 한도(flash만), 숫자 위반은 몇 번 더 시도
            try:
                with opener(req, timeout=40) as r:
                    data = json.loads(r.read().decode("utf-8"))
                c0 = data["candidates"][0]
                if c0.get("finishReason", "STOP") != "STOP":  # 중간에 잘린 답은 버린다
                    _log(f"{model} 답 잘림 {c0.get('finishReason')} (시도 {attempt})")
                    continue
                cand = "".join(x.get("text", "") for x in c0["content"]["parts"] if not x.get("thought")).strip()
            except urllib.error.HTTPError as e:
                _log(f"{model} HTTP {e.code} (시도 {attempt})")
                retry = e.code == 503 or (e.code == 429 and "flash" in model)
                if not retry or attempt == 3:
                    break
                time.sleep(20 if e.code == 429 else 3)
                continue
            except Exception as e:
                _log(f"{model} 실패 {type(e).__name__} (시도 {attempt})")
                if attempt == 3:
                    break
                continue
            extra = _nums(cand) - _nums(facts)
            words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", cand)} - {w.lower() for w in re.findall(r"[A-Za-z]{3,}", facts)}
            hangul = len(re.findall(r"[가-힣]", cand))
            if not cand or extra or words or hangul < 10 or "?" in cand:
                if words:
                    _log(f"{model} 답 버림(영어 섞임) (시도 {attempt})")
                    continue
                _log(f"{model} 답 버림(입력에 없는 숫자 {sorted(extra)}) (시도 {attempt})")
                continue
            text = cand
            break
        if text is None:
            _drop(model)
            continue
        return text
    _state["dead"] = True
    _log("모든 모델 실패, 이번 실행의 남은 해설은 건너뜀")
    return None
