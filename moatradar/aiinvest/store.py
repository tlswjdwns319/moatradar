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
        if old.get("fills", []) != led["fills"][:len(old.get("fills", []))]:      # fill_id만이 아니라 금액, 수량, 가격까지 전부 같아야 한다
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
                    "fills": len(led["fills"]), "rejects": len(led["rejects"]), "marks_missing": missing,
                    "receivables_krw": round(sum(r["amount_krw"] for r in led.get("receivables", []))),
                    "recent_trades": [{k: f.get(k) for k in ("fill_id", "date", "ticker", "market", "currency", "side", "shares", "price_krw", "amount_krw", "fee_krw",
                                                              "observed_at", "received_at", "effective_at", "recorded_at")} for f in reversed(led["fills"][-30:])]}
    return {"accounts": accts}


def append_history(root, date, summ):
    """일별 자산 기록(추가만, 같은 날짜는 마지막 값으로 갱신). UI 그래프용. 반환: 기록 목록."""
    p = os.path.join(root, "history.json")
    pts = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    pt = {"date": date, "accounts": {a: {"equity_krw": v["equity_krw"], "return_pct": v["return_pct"], "valuation_complete": not v.get("marks_missing")} for a, v in summ["accounts"].items()},
          "voo_return_pct": ((summ.get("benchmarks") or {}).get("VOO") or {}).get("return_pct")}
    if pts and pts[-1]["date"] == date:
        pts[-1] = pt
    else:
        pts.append(pt)
    os.makedirs(root, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(pts, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)
    return pts
