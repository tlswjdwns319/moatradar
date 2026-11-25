"""AI 계좌 파일 입출력. data/ai/ 아래만 쓴다. 결정은 data/ai/decisions/<account>/*.json, 장부는 data/ai/ledgers/<account>.json."""
import json
import os

from . import ledger as L

ACCOUNTS = ("gpt", "claude", "joint")


def load_ledger(root, account):
    p = os.path.join(root, "ledgers", account + ".json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    return L.new_ledger(account)


def save_ledger(root, led):
    os.makedirs(os.path.join(root, "ledgers"), exist_ok=True)
    p = os.path.join(root, "ledgers", led["account_id"] + ".json")
    if os.path.exists(p):                                # 장부는 추가만 된다. 시드 변경, 체결 기록 감소(리셋, 되돌리기)는 거부한다.
        old = json.load(open(p, encoding="utf-8"))
        if old.get("seed_krw") != led.get("seed_krw") or len(led.get("fills", [])) < len(old.get("fills", [])):
            raise ValueError("장부 리셋 또는 되돌리기 시도 거부: " + led["account_id"])
        if [f["fill_id"] for f in old.get("fills", [])] != [f["fill_id"] for f in led["fills"][:len(old.get("fills", []))]]:
            raise ValueError("기존 체결 기록 변경 거부: " + led["account_id"])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(led, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)


def load_decisions(root, account):
    d = os.path.join(root, "decisions", account)
    out = []
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.endswith(".json"):
                out.append(json.load(open(os.path.join(d, n), encoding="utf-8")))
    return out


def summary(ledgers, marks):
    """UI용 요약. 종목마다 market, currency를 붙여 국기 배지와 통화 표기에 쓴다. 평가액은 원화."""
    accts = {}
    for a, led in ledgers.items():
        eq, missing = L.equity_krw(led, marks)
        accts[a] = {"equity_krw": round(eq), "return_pct": round((eq / led["seed_krw"] - 1) * 100, 2), "cash_krw": round(led["cash_krw"]),
                    "positions": [{"ticker": t, "market": p["market"], "currency": p["currency"], "shares": p["shares"],
                                   "avg_cost_krw": round(p["avg_cost_krw"], 2), "value_krw": round(p["shares"] * marks.get(t, p["avg_cost_krw"]))}
                                  for t, p in sorted(led["positions"].items())],
                    "fills": len(led["fills"]), "rejects": len(led["rejects"]), "marks_missing": missing}
    return {"accounts": accts}
