"""시장한테 먼저 묻는다: 어떤 신호가 실제로 VOO 대비 초과수익을 예측했는가.
21거래일 간격마다 종목을 신호 값으로 줄 세우고, 상위 20퍼센트가 다음 기간에 VOO를 이겼는지, 순위 상관(IC)이 양수인지, 연도마다 같은 방향이었는지를 본다.
순수 계산 모듈이라 네트워크가 없고 오프라인 시험이 된다. 한계(결과를 읽을 때 반드시 같이 읽는다):
 - 생존편향: 지금 존재하는 종목만 있어서 망한 종목이 빠져 있다. 왜곡의 방향과 크기는 신호마다 다를 수 있어 상대 비교도 검증되지 않았다.
 - 거래비용, 세금, 체결 지연은 반영하지 않았다. 표본 기간이 짧으면(5년) 시장 국면 하나에 지배된다.
 - 여러 신호를 한꺼번에 시험했으므로 우연히 좋아 보이는 것이 섞인다(다중검정). 기준을 통과한 신호도 후보일 뿐 승인이 아니다."""
import math

SIGNALS = ("mom_12_1", "mom_6_1", "rev_1m", "low_vol", "near_high", "trend")
MIN_NAMES = 30            # 한 시점에 신호가 계산되는 종목이 이보다 적으면 그 시점은 쓰지 않는다


def _ret(px, i, j):
    """i일부터 j일까지 수익률. 데이터가 없으면 None."""
    if i < 0 or j >= len(px) or px[i] in (None, 0) or px[j] is None:
        return None
    return px[j] / px[i] - 1


def features(px, t):
    """t일 종가 기준 신호들. px는 수정종가 리스트. 계산 못 하는 신호는 None. 미래 값은 쓰지 않는다."""
    f = dict.fromkeys(SIGNALS)
    f["mom_12_1"] = _ret(px, t - 252, t - 21)             # 최근 1개월을 뺀 12개월 모멘텀
    f["mom_6_1"] = _ret(px, t - 126, t - 21)
    f["rev_1m"] = None if (r := _ret(px, t - 21, t)) is None else -r         # 단기 반전: 지난달 많이 떨어진 쪽이 높은 값
    if t - 60 >= 0 and all(x is not None and x > 0 for x in px[t - 60:t + 1]):
        rs = [px[k] / px[k - 1] - 1 for k in range(t - 59, t + 1)]
        m = sum(rs) / len(rs)
        f["low_vol"] = -math.sqrt(sum((x - m) ** 2 for x in rs) / (len(rs) - 1))  # 변동성이 낮을수록 높은 값
    if t - 252 >= 0 and all(x is not None for x in px[t - 252:t + 1]):
        f["near_high"] = px[t] / max(px[t - 252:t + 1])                          # 52주 고점 대비 위치
    if t - 200 >= 0 and all(x is not None for x in px[t - 199:t + 1]):
        f["trend"] = px[t] / (sum(px[t - 199:t + 1]) / 200) - 1                  # 200일선 위로 얼마나
    return f


def _rank(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    k = 0
    while k < len(order):
        end = k + 1
        while end < len(order) and v[order[end]] == v[order[k]]:
            end += 1
        for i in order[k:end]:
            r[i] = (k + end - 1) / 2
        k = end
    return r


def spearman(a, b):
    if len(a) != len(b):
        raise ValueError("rank arrays must have equal lengths")
    if len(a) < 3:
        return None
    ra, rb = _rank(a), _rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else None



def _tail_mean(names, feats, fw, signal, q, high=False):
    """Split the boundary weight equally across tied signals."""
    boundary = feats[names[-q] if high else names[q - 1]][signal]
    strict = [tk for tk in names if (feats[tk][signal] > boundary if high else feats[tk][signal] < boundary)]
    tied = [tk for tk in names if feats[tk][signal] == boundary]
    return (sum(fw[tk] for tk in strict)
            + (q - len(strict)) * sum(fw[tk] for tk in tied) / len(tied)) / q


def study(prices, dates, bench, horizon=21, step=21, start=260):
    """prices: {티커: 수정종가 리스트(dates와 같은 길이, 없으면 None)}, bench: 같은 길이의 VOO 수정종가.
    step일마다 리밸런스 시점 t를 잡고 신호로 줄 세운 뒤 t 종가에서 t+horizon 종가까지 VOO 대비 초과수익을 잰다.
    반환 {신호: {n_dates, ic_mean, ic_pos_share, top_excess_mean, top_minus_bottom, by_year: {연도: 상위 초과수익 평균}, same_sign_years}}"""
    res = {s: {"ic": [], "top": [], "spread": [], "year": {}} for s in SIGNALS}
    for t in range(start, len(dates) - horizon, step):
        b = _ret(bench, t, t + horizon)
        if b is None:
            continue
        fw, feats = {}, {}
        for tk, px in prices.items():
            r = _ret(px, t, t + horizon)
            if r is None:
                continue
            fw[tk] = r - b
            feats[tk] = features(px, t)
        for s in SIGNALS:
            names = [tk for tk in fw if feats[tk][s] is not None]
            if len(names) < MIN_NAMES:
                continue
            names.sort(key=lambda tk: (feats[tk][s], tk))
            q = max(1, len(names) // 5)
            top_x = _tail_mean(names, feats, fw, s, q, high=True)
            bot_x = _tail_mean(names, feats, fw, s, q)
            ic = spearman([feats[x][s] for x in names], [fw[x] for x in names])
            res[s]["top"].append(top_x)
            res[s]["spread"].append(top_x - bot_x)
            if ic is not None:
                res[s]["ic"].append(ic)
            res[s]["year"].setdefault(dates[t][:4], []).append(top_x)
    out = {}
    for s, r in res.items():
        if not r["top"]:
            out[s] = {"n_dates": 0}
            continue
        yrs = {y: sum(v) / len(v) for y, v in r["year"].items()}
        pos = sum(1 for v in yrs.values() if v > 0)
        out[s] = {"n_dates": len(r["top"]), "ic_mean": round(sum(r["ic"]) / len(r["ic"]), 4) if r["ic"] else None,
                  "ic_pos_share": round(sum(1 for x in r["ic"] if x > 0) / len(r["ic"]), 3) if r["ic"] else None,
                  "top_excess_mean": round(sum(r["top"]) / len(r["top"]), 4), "top_minus_bottom": round(sum(r["spread"]) / len(r["spread"]), 4),
                  "by_year": {y: round(v, 4) for y, v in sorted(yrs.items())}, "years_positive": f"{pos}/{len(yrs)}"}
    return out


def verdict(row, min_dates=36, min_ic=0.02):
    """후보 기준(낮은 문턱): 표본이 충분하고, 평균 IC가 양수이고 기준 이상이며, 상위 초과수익이 양수이고, 연도 절반 넘게 같은 방향. 통과해도 승인이 아니라 후보다."""
    if not row or row.get("n_dates", 0) < min_dates or row.get("ic_mean") is None:
        return "표본 부족"
    yp, yn = (int(x) for x in row["years_positive"].split("/"))
    ok = row["ic_mean"] >= min_ic and row["top_excess_mean"] > 0 and yp * 2 > yn
    return "후보" if ok else "근거 없음"
