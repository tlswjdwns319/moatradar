"""AI 계좌 체결 알림. 체결 ID(fill_id)를 영속 파일에 적어 같은 체결은 두 번 알리지 않는다.
처음 실행할 때는 이미 있는 체결을 알리지 않고 기록만 한다(과거 백필 폭주 방지). 발송이 실패하면 기록하지 않아 다음 실행에서 다시 시도한다."""
import json
import os
import math
from datetime import datetime, timedelta, timezone

from . import store

STATE = "notified.json"
LABEL = {"gpt": "GPT", "claude": "Claude", "joint": "공동투자"}


GRADES = {"A+", "A0", "B+", "B0", "C+", "C0", "D", "F"}
KST = timezone(timedelta(hours=9))
SITE = "https://moatradar.pages.dev/app"


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


def money(v, signed=False):
    return (f"{v:+,.0f}원" if signed else f"{v:,.0f}원") if number(v) else "미기록"


def instant(v):
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return t if t.tzinfo is not None else None
    except (ValueError, AttributeError, TypeError):
        return None


def grade_lines(f, ratings):
    account = f.get("account")
    key = f"{f.get('market')}:{f.get('ticker')}"
    cutoff = instant(f.get("effective_at"))
    ratings = ratings if isinstance(ratings, dict) else {}
    account_rows = ratings.get(account)
    account_rows = account_rows if isinstance(account_rows, dict) else {}
    row = account_rows.get(key)
    row = row if isinstance(row, dict) else {}
    result = []
    for author in (("gpt", "claude") if account == "joint" else (account,)):
        r = row.get(author)
        at = instant(r.get("at")) if isinstance(r, dict) else None
        r = r if cutoff and at and at <= cutoff else {}
        def grade(field):
            value = r.get(field)
            return value if isinstance(value, str) and value in GRADES else "미평가"
        prefix = LABEL.get(author, str(author)) + " " if account == "joint" else ""
        result.extend([f"⭐ {prefix}매수 등급: {grade('buy_grade')}",
                       f"🛡️ {prefix}보유 등급: {grade('hold_grade')}"])
    return result


FIXED_NAMES = {"VOO": "뱅가드 S&P500 ETF", "069500.KS": "KODEX 200", "229200.KS": "KODEX 코스닥150"}


def label_ticker(ticker, names=None):
    t = ticker or "미기록"
    n = (names or {}).get(ticker) or FIXED_NAMES.get(ticker)
    return f"{n} ({t})" if n else t


def fmt(f, ratings=None, names=None):
    side = f.get("side")
    title = {"buy": "🟢 SONAR | 모의 매수 체결", "sell": "🔴 SONAR | 모의 매도 체결"}.get(side, "⚪ SONAR | 모의 체결")
    account = f.get("account")
    label = LABEL.get(account, account or "미확인")
    flag = {"KR": "🇰🇷", "US": "🇺🇸"}.get(f.get("market"), "🌐")
    t = instant(f.get("effective_at"))
    when = t.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST") if t else str(f.get("date") or "미기록") + " (시각 미기록)"
    shares = f.get("shares")
    qty = f"{shares:.10f}".rstrip("0").rstrip(".") + "주" if number(shares) else "미기록"
    lines = [title, "━━━━━━━━━━━━━━", f"{'🤝' if account == 'joint' else '🤖'} 계좌: {label}",
             f"{flag} 종목: {label_ticker(f.get('ticker'), names)}", "", *grade_lines(f, ratings), "",
             "💵 체결 단가(원화): " + money(f.get("price_krw")),
             "📦 수량: " + qty, "💰 체결 금액: " + money(f.get("amount_krw")),
             "🧾 수수료: " + money(f.get("fee_krw"))]
    if side == "sell":
        realized, gross, fee = (f.get(k) for k in ("realized_krw", "amount_krw", "fee_krw"))
        lines.append("📈 실현 손익: " + money(realized, signed=True))
        if all(number(v) for v in (realized, gross, fee)):
            cost = gross - fee - realized
            if cost > 0:
                lines.append(f"📊 실현 수익률: {realized / cost * 100:+.2f}%")
    lines.extend(["🕒 " + when, "━━━━━━━━━━━━━━", "📱 " + SITE])
    return "\n".join(lines)


def load_names(authored="ai", root="data/ai"):
    """티커 -> 종목명. 분석 파일 satellite thesis의 앞부분('종목명: ...' 또는 '티커(회사명): ...')에서 읽는다."""
    names = {}
    base = os.path.join(authored, "analysis")
    try:
        for acc in os.listdir(base):
            for fn in sorted(os.listdir(os.path.join(base, acc))):
                if not fn.endswith(".json"):
                    continue
                try:
                    a = json.load(open(os.path.join(base, acc, fn), encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                for sat in a.get("satellite", []) if isinstance(a, dict) else []:
                    head = str(sat.get("thesis", "")).split(":")[0].strip()
                    t = sat.get("ticker")
                    if t and head and len(head) <= 40:
                        names[t] = head
    except OSError:
        pass
    # Explicit display metadata wins over free-form analysis prose.
    try:
        with open(os.path.join(root, "symbol_names.json"), encoding="utf-8") as fh:
            catalog = json.load(fh)
        if isinstance(catalog, dict):
            names.update({k: v for k, v in catalog.items() if isinstance(v, str) and v.strip()})
    except (OSError, ValueError):
        pass
    return names


def load_ratings(root):
    try:
        with open(os.path.join(root, "community.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        return data.get("ratings", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def notify_new_fills(root, sender, accounts=("gpt", "claude", "joint")):
    path = os.path.join(root, STATE)
    first = not os.path.exists(path)
    try:
        seen = set(json.load(open(path, encoding="utf-8"))["fill_ids"]) if not first else set()
    except (OSError, ValueError, KeyError, TypeError):
        seen, first = set(), False
    sent = 0
    ratings = load_ratings(root)
    names = load_names(root=root)
    for a in accounts:
        for f in store.load_ledger(root, a).get("fills", []):
            fid = f.get("fill_id")
            if not fid or fid in seen:
                continue
            if not first:
                try:
                    sender(fmt(dict(f, account=a), ratings, names))
                    sent += 1
                except Exception as ex:
                    print(f"[ainotify] 발송 실패 {type(ex).__name__}, 다음 실행에서 재시도")
                    continue
            seen.add(fid)
    os.makedirs(root, exist_ok=True)
    json.dump({"fill_ids": sorted(seen)}, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return sent


def main():
    from .. import notify
    root = os.environ.get("AIROOT", "data/ai")
    print("체결 알림", notify_new_fills(root, notify.send_alert), "건")
    return 0
