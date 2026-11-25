"""금(원화) 눌림 깊이별 시험: 고점 대비 얼마 빠졌을 때 샀더니 이후 1년이 어땠는지 분포(중앙값 등)를 본다.
헷지 용도라 VOO를 이기느냐가 아니라 '눌림 깊이별 이후 수익 분포'와 '시장에 참여한 비율'을 본다. 임시 연구용(병합 안 함)."""
import statistics as st

from . import goldkrw

LOOK = 252
FWD = 252
DEPTHS = (0.05, 0.10, 0.15, 0.20, 0.25)


def _q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def _stat(rows):
    if not rows:
        return "표본 없음"
    r = [x[0] for x in rows]
    dd = [x[1] for x in rows]
    return (f"표본 {len(r)}일 | 이후1년 중앙값 {st.median(r) * 100:+.1f}% 하위25% {_q(r, .25) * 100:+.1f}% 상위25% {_q(r, .75) * 100:+.1f}% "
            f"이익 비율 {sum(1 for x in r if x > 0) / len(r) * 100:.0f}% | 이후 추가낙폭 중앙값 {st.median(dd) * 100:.1f}% 최악 {min(dd) * 100:.1f}%")


def study(dates, s, g):
    n = len(g)
    rows = []   # (날짜 인덱스, 고점대비 낙폭, 모멘텀, 1년 뒤 수익, 이후 1년 안 최악 낙폭, 주식 고점대비 낙폭)
    for i in range(LOOK, n - FWD):
        hi = max(g[i - LOOK + 1:i + 1])
        shi = max(s[i - LOOK + 1:i + 1])
        fwd = g[i + FWD] / g[i] - 1
        worst = min(x / g[i] - 1 for x in g[i + 1:i + FWD + 1])
        rows.append((i, g[i] / hi - 1, g[i] / g[i - LOOK] - 1, fwd, worst, s[i] / shi - 1))
    cut = next(k for k, d in enumerate(dates) if d >= goldkrw.CUT)
    out = [f"기간 {dates[LOOK]} ~ {dates[n - FWD - 1]}(1년 뒤 값이 있는 날만), 금은 원화 기준"]

    def block(title, sel):
        out.append(f"[{title}]")
        for name, f in sel:
            for tag, part in (("전체", rows), ("2016전", [r for r in rows if r[0] < cut]), ("2016후", [r for r in rows if r[0] >= cut])):
                out.append(f"  {name} {tag}: " + _stat([(r[3], r[4]) for r in part if f(r)]))
    sel = [("항상 보유(기준)", lambda r: True), ("모멘텀>0(지금 규칙)", lambda r: r[2] > 0), ("모멘텀<=0", lambda r: r[2] <= 0)]
    for d in DEPTHS:
        sel.append((f"고점대비 -{int(d * 100)}% 이상 눌림", lambda r, d=d: r[1] <= -d))
    block("금 신호별 이후 1년", sel)
    sel2 = [(f"주식(SPY)이 고점대비 -{int(d * 100)}% 이상 빠진 날 금", lambda r, d=d: r[5] <= -d) for d in (0.10, 0.20)]
    block("주식 급락 때 금(헷지 역할)", sel2)
    on = {d: sum(1 for r in rows if r[1] <= -d) / len(rows) for d in DEPTHS}
    out.append("눌림 신호가 켜져 있던 날 비율(시장 참여): " + ", ".join(f"-{int(d * 100)}% {v * 100:.0f}%" for d, v in on.items()) + f", 모멘텀>0 {sum(1 for r in rows if r[2] > 0) / len(rows) * 100:.0f}%")
    return out


def main(data_dir):
    stock, gold, fx = goldkrw.fetch_rows("SPY"), goldkrw.fetch_rows("GLD"), goldkrw.fetch_rows("KRW=X")
    dates, s, g = goldkrw.align(stock, gold, fx)
    return study(dates, s, g)
