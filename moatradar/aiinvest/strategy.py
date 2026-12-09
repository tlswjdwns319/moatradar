"""계좌별 자가학습: 지난 판단의 결과로 후보 순위 가중치를 조금씩 고친다. 모델 재훈련이 아니라 이 엔진이 쓰는 순위 규칙 자체가 개선된다.
폐루프: 일지(journal)의 만기 결과 -> 관측(특징, 비용 차감 초과수익) -> 시간순 검증을 통과한 가중치만 섀도 -> 새 관측으로 재확인되면 활성 -> 다음 진입 배분에 반영 -> 나빠지면 롤백.
원칙
- 계좌별(gpt, claude, joint) 상태가 따로다. 다른 계좌의 관측은 읽지 않는다.
- 특징은 일지가 가리키는 판단 시점의 시세 증거(baseline.source_id) 하나에서만 뽑는다. 판단 이후 데이터는 특징에 못 들어간다(시점 누출 차단). 시세 증거에 실제로 있는 값만 쓴다.
- 결과는 만기에 도달한 것만, 같은 기간 벤치마크 대비 초과수익에서 왕복 비용(수수료와 슬리피지)을 뺀 값이다. 한 일지 항목은 한 번만 센다.
- 표본이 MIN_SAMPLES 미만이면 가중치를 바꾸지 않는다(균등 유지, 순위 보정 없음). 짧은 기간 부진으로 자동 폐기하지 않는다(롤백은 새 관측 ROLLBACK_MIN개 이상에서 이전 버전보다 확실히 나쁠 때만).
- 학습 대상은 후보 순위 가중치뿐이다. 안전 한도, 서명, 장부, 주문 조건은 학습하지 않는다. 순위는 이미 승인된 분석 안에서 하루 분할 진입의 배분만 최대 30퍼센트 기울이고, 하루 총량은 그대로다."""
import hashlib
import json
import math
import os
from datetime import date, datetime, timedelta, timezone

from . import evidence as E, journal as J, ledger as LG

SCHEMA = 1
# 특징 레지스트리: 새 특징은 여기에 추가한다. id는 안정된 식별자(상태 파일과 export가 쓴다), version은 계산식이 바뀌면 올린다.
# 결측 규칙은 모두 omit(값이 없으면 그 특징을 뺀다, 추정하지 않음). direction은 학습 전 사전 방향(1이면 클수록 좋다고 가정)이 아니라 학습이 정한다.
REGISTRY = {
    "momentum_12m": {"label": "12개월 모멘텀", "unit": "비율", "source": "price", "version": 1},
    "momentum_1m": {"label": "1개월 모멘텀", "unit": "비율", "source": "price", "version": 1},
    "drawdown_from_high": {"label": "고점 대비 낙폭", "unit": "비율", "source": "price", "version": 1},
    "range_position": {"label": "52주 가격 범위 위치", "unit": "0~1", "source": "price", "version": 1},
    "op_margin": {"label": "영업이익률", "unit": "비율", "source": "financial", "version": 1},
    "fcf_margin": {"label": "FCF 마진(영업현금흐름 - 설비투자) / 매출", "unit": "비율", "source": "financial", "version": 1},
    "liabilities_to_equity": {"label": "부채총계 / 자본(SEC 연간만, DART는 정의가 달라 제외)", "unit": "배", "source": "financial", "version": 1},
}
FEATURES = tuple(REGISTRY)
PRICE_FEATURES = tuple(f for f, m in REGISTRY.items() if m["source"] == "price")     # 새 계좌의 v0 가중치는 가격 특징 균등. 재무 특징은 새 검증 버전에서만 반영된다.
MIN_SAMPLES = 30          # 이 개수 미만이면 가중치 업데이트 없음
TRAIN_FRAC = 0.6          # 시간순 앞쪽 60퍼센트로 학습, 뒤쪽 40퍼센트로 검증(walk-forward)
VALID_MIN = 10
CREATE_MARGIN_PP = 0.5    # 검증 구간에서 챌린저가 챔피언보다 상위 절반 평균 초과수익이 이만큼 높아야 섀도로 올림
PROMOTE_MARGIN_PP = 1.0   # 섀도가 새 관측에서 챔피언보다 이만큼 높고 양수여야 활성화
ROLLBACK_MARGIN_PP = 1.0  # 활성 버전이 새 관측에서 직전 버전보다 이만큼 나쁘면 롤백
SHADOW_MIN = 10           # 섀도 확인과 롤백 판단에 필요한 새 관측 수
K_SHRINK = 30.0           # 축소추정 강도: 표본 n의 신뢰 n/(n+K)
GAIN = 2.0
W_MIN, W_MAX = 0.05, 0.6
TILT_MAX = 0.3            # 순위가 하루 분할 진입 배분을 기울이는 최대 폭(위아래 30퍼센트). 하루 총량은 불변.
PASSED_HORIZON_DAYS = 90  # 안 산 종목(passed)의 가상 성과를 학습에 쓰는 기준 기간. 실제 장부와 분리된 가상 성과다.
COST_PP = (LG.FEE + LG.SLIPPAGE) * 2 * 100       # 왕복 비용(퍼센트포인트). 이 만큼을 못 넘기면 벤치마크를 이긴 게 아니다.


def feature_vector(item):
    """시세 증거 항목 하나에서 특징을 뽑는다. 없는 값이 있으면 그 특징은 빠진다(추정하지 않음)."""
    d = (item or {}).get("data") or {}
    out = {}
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    if num(d.get("ret_12m")):
        out["momentum_12m"] = float(d["ret_12m"])
    if num(d.get("ret_1m")):
        out["momentum_1m"] = float(d["ret_1m"])
    if num(d.get("last_close")) and num(d.get("high52")) and d["high52"] > 0:
        out["drawdown_from_high"] = d["last_close"] / d["high52"] - 1
        if num(d.get("low52")) and d["high52"] > d["low52"]:
            out["range_position"] = (d["last_close"] - d["low52"]) / (d["high52"] - d["low52"])
    return out


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _day(x):
    return str(x or "")[:10]


def financial_features(known, ticker, as_of):
    """as_of(YYYY-MM-DD) 시점에 이미 공개되어 있던 가장 최근 연간 재무에서 특징을 뽑는다. 반환 (특징, 근거 source_id 목록).
    시점 규칙: 증거 수집일(fetched_at), 결산일(period_end), SEC 제출일(provenance.filed)이 모두 as_of 이하여야 한다. 혼합 기간(mixed_periods)과 결측 값은 쓰지 않는다."""
    best = None
    for sid, i in known.items():
        d = i.get("data") or {}
        if i.get("kind") != "financial" or i.get("ticker") != ticker or _day(i.get("fetched_at")) > as_of:
            continue
        if d.get("years") and d.get("last_year") is not None and _day(d.get("period_end")) and _day(d["period_end"]) <= as_of:        # DART 연간
            y = d["years"].get(str(d["last_year"])) or {}
            row = {"rev": y.get("rev"), "op": y.get("op"), "cfo": y.get("cfo"), "capex": y.get("capex"), "liab": None, "eq": None}
            key = _day(d["period_end"])
        elif _num(d.get("revenue")) and d.get("period_end") and _day(d["period_end"]) <= as_of and d.get("mixed_periods") is False:        # SEC 연간(10-K)
            filed = [_day(v.get("filed")) for v in (d.get("provenance") or {}).values() if isinstance(v, dict) and v.get("filed")]
            if not filed or max(filed) > as_of:
                continue
            row = {"rev": d.get("revenue"), "op": d.get("operating_income"), "cfo": d.get("cfo"), "capex": d.get("capex"), "liab": d.get("liabilities"), "eq": d.get("equity")}
            key = _day(d["period_end"])
        else:
            continue
        if best is None or key > best[0]:
            best = (key, row, sid)
    if not best:
        return {}, []
    _, r, sid = best
    out = {}
    if _num(r["rev"]) and r["rev"] > 0:
        if _num(r["op"]):
            out["op_margin"] = r["op"] / r["rev"]
        if _num(r["cfo"]) and _num(r["capex"]):
            out["fcf_margin"] = (r["cfo"] - abs(r["capex"])) / r["rev"]
    if _num(r["liab"]) and _num(r["eq"]) and r["eq"] > 0:
        out["liabilities_to_equity"] = r["liab"] / r["eq"]
    return out, ([sid] if out else [])


def _entries_for(ai_root, account):
    """계좌의 학습용 일지 항목. gpt와 claude는 자기 계좌에 자기가 쓴 것만. joint는 두 AI가 같은 종목, 날짜, 종류로 각자 joint 항목을 쓰고 기준(baseline)과 방향이 같을 때만
    합의된 한 항목으로 센다(한쪽만 쓰거나 서로 다르면 제외). author=joint 같은 가짜 신원은 허용하지 않는다."""
    seen, rows = set(), []
    for _, e in J.load_entries(ai_root):
        if e.get("entry_id") in seen:
            continue
        seen.add(e.get("entry_id"))
        rows.append(e)
    if account != "joint":
        return [e for e in rows if e.get("account_id") == account and e.get("author") == account]
    groups = {}
    for e in rows:
        if e.get("account_id") == "joint" and e.get("author") in ("gpt", "claude") and isinstance(e.get("baseline"), dict):
            groups.setdefault((e.get("ticker"), e.get("made_at"), e.get("kind")), {}).setdefault(e["author"], e)
    out = []
    for (t, m, k), g in sorted(groups.items(), key=lambda kv: str(kv[0])):
        a, b = g.get("gpt"), g.get("claude")
        if not (a and b) or a["baseline"].get("source_id") != b["baseline"].get("source_id") or a["baseline"].get("close") != b["baseline"].get("close") or a.get("expects") != b.get("expects") or a.get("horizon_days") != b.get("horizon_days"):
            continue
        out.append(dict(b, entry_id=f"joint-{t}-{m}-{k}", author="joint-consensus"))
    return out


def _source_matches(item, ticker, ref, made_at):
    """일지의 baseline/benchmark가 가리키는 증거가 실제로 그 종목의 그 날짜 종가이고 판단 시점 이전에 수집됐는지."""
    d = (item or {}).get("data") or {}
    return (item or {}).get("ticker") == ticker and d.get("last_date") == ref["date"] and _num(d.get("last_close")) and abs(d["last_close"] / ref["close"] - 1) < 1e-6 and _day(item.get("fetched_at")) <= made_at


def observations(ai_root, data_root, account, today, known=None):
    """계좌의 일지에서 학습 관측을 만든다. 반환 (관측 목록(만기 순), 건너뜀 수). 같은 entry_id는 한 번만."""
    known = known if known is not None else E.known_ids(data_root)
    obs, skipped = [], 0
    for e in _entries_for(ai_root, account):
        ev = dict(e, author=e["author"] if e["author"] != "joint-consensus" else "claude")                  # 검증기는 gpt/claude 작성자만 안다(합의 항목은 claude 사본으로 검증)
        if J.validate_entry(ev, known) or _ccy(e["ticker"]) != _ccy(e["benchmark"]["ticker"]):                # 통화가 다른 기준과의 비교는 환율 효과가 섞이므로 학습에 쓰지 않는다
            skipped += 1
            continue
        if not (_source_matches(known.get(e["baseline"]["source_id"]), e["ticker"], e["baseline"], e["made_at"]) and _source_matches(known.get(e["benchmark"]["source_id"]), e["benchmark"]["ticker"], e["benchmark"], e["made_at"])):
            skipped += 1                                                                                      # baseline, benchmark 근거가 실제 종가, 날짜, 수집 시각과 안 맞으면 쓰지 않는다
            continue
        probe = dict(ev, kind="hypothesis", horizon_days=PASSED_HORIZON_DAYS, expects="outperform") if e["kind"] == "passed" else ev
        ticker_cl, bench_cl = J.closes_from_evidence(data_root, e["ticker"]), J.closes_from_evidence(data_root, e["benchmark"]["ticker"])
        r = J.score_entry(probe, ticker_cl, bench_cl, today)
        feats = feature_vector(known.get(e["baseline"]["source_id"]))
        ff, fsrc = financial_features(known, e["ticker"], e["made_at"])
        feats.update(ff)
        if r.get("status") != "scored" or len(feats) < 2 or r["as_of"] not in bench_cl:                       # 종목과 기준의 평가일이 같은 날이어야 한다(다르면 같은 기간 비교가 아님)
            skipped += 1
            continue
        ex = (ticker_cl[r["as_of"]] / e["baseline"]["close"] - 1) * 100 - (bench_cl[r["as_of"]] / e["benchmark"]["close"] - 1) * 100
        obs.append({"id": e["entry_id"], "ticker": e["ticker"], "kind": e["kind"], "made_at": e["made_at"], "matured_at": r["as_of"], "features": feats, "evidence_ids": [e["baseline"]["source_id"]] + fsrc,
                    "excess_pp": round(ex, 2), "net_pp": round(ex - COST_PP, 4)})
    # 같은 종목을 같은 날 판단한 기록(가설과 제외 등)은 사실상 한 관측이라 하나만 센다(가설 우선). 상관된 중복이 표본 수를 부풀리지 않게 한다.
    best = {}
    for o in obs:
        k = (o["ticker"], o["made_at"])
        if k not in best or (o["kind"] == "hypothesis" and best[k]["kind"] != "hypothesis"):
            best[k] = o
    # 날짜가 달라도 같은 종목의 평가 기간이 겹치면(매일 반복한 제외 기록 등) 같은 가격 흐름을 다시 세는 것이라 하나만 센다.
    # 만기 순으로 고르므로 새 관측이 늘어도 먼저 센 관측은 그대로다.
    kept, last_end = [], {}
    for o in sorted(best.values(), key=lambda o: (o["matured_at"], o["made_at"], o["id"])):
        if o["made_at"] >= last_end.get(o["ticker"], ""):
            kept.append(o)
            last_end[o["ticker"]] = o["matured_at"]
    skipped += len(obs) - len(kept)
    obs = sorted(kept, key=lambda o: (o["matured_at"], o["id"]))
    return obs, skipped


_MUTABLE = ("hash", "status", "activated_at", "retired_at")        # 수명주기 필드: 상태가 바뀌어도 버전 신원(가중치, 정규화, 부모, 학습 통계)의 해시는 그대로여야 한다


def _ccy(ticker):
    return "KRW" if str(ticker).upper().endswith((".KS", ".KQ")) else "USD"


def _version_hash(v):
    body = {k: x for k, x in v.items() if k not in _MUTABLE}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def new_state(account):
    v0 = {"version": "v0", "weights": {f: round(1 / len(PRICE_FEATURES), 6) for f in PRICE_FEATURES}, "direction": {f: 1 for f in PRICE_FEATURES}, "norm": None, "parent": None,
          "status": "active", "created_at": None, "activated_at": None, "reason": "초기 균등 가중치(학습 전). 표본이 쌓이기 전에는 순위 보정을 쓰지 않는다.", "train_n": 0, "valid_n": 0, "valid_top_pp": None}
    v0["hash"] = _version_hash(v0)
    return {"schema": SCHEMA, "account": account, "versions": [v0], "active": "v0", "shadow": None, "samples": 0, "last_eval_n": 0, "rolled_back": False, "log": [], "applied": []}


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs):
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)) if len(xs) > 1 else 0.0


def _norm_from(obs):
    out = {}
    for f in FEATURES:
        xs = [o["features"][f] for o in obs if f in o["features"]]
        out[f] = {"mean": _mean(xs), "std": _std(xs)}
    return out


def score(version, feats, norm=None):
    """가중합 순위 점수(클수록 앞). 정규화 통계는 버전에 저장된 학습 구간 값을 쓴다(미래 정보 없음). 없는 특징은 0으로 둔다."""
    nm = version.get("norm") or norm or {}
    s = 0.0
    for f in FEATURES:
        w = version["weights"].get(f, 0.0)                       # 이 버전이 모르는 특징(나중에 추가된 것)은 가중치 0 = 미적용
        if w and f in feats and nm.get(f, {}).get("std"):
            s += w * version["direction"].get(f, 1) * (feats[f] - nm[f]["mean"]) / nm[f]["std"]
    return s


def top_mean(version, obs, norm=None):
    """검증용 지표: 이 버전의 점수 상위 절반 관측의 평균 비용 차감 초과수익(pp). 관측이 없으면 None.
    버전에 학습 구간 정규화 통계가 없으면(v0) norm을 따로 받는다. 검증 구간 자신의 통계는 쓰지 않는다."""
    if not obs:
        return None
    nm = norm
    ranked = sorted(obs, key=lambda o: (-score(version, o["features"], nm), o["id"]))
    top = ranked[: max(1, len(ranked) // 2)]
    return _mean([o["net_pp"] for o in top])


def fit(train, prior):
    """학습 구간 관측으로 가중치를 고친다. 축소추정(n/(n+K))과 가중치 상하한으로 한 번에 크게 못 바뀐다. 반환 (weights, direction, norm)."""
    nm = _norm_from(train)
    n = len(train)
    s = n / (n + K_SHRINK)
    ys = [o["net_pp"] for o in train]
    cnt = {f: sum(1 for o in train if f in o["features"]) for f in FEATURES}
    base = _mean([v for v in prior["weights"].values() if v > 0]) or 1 / len(PRICE_FEATURES)
    elig = [f for f in FEATURES if prior["weights"].get(f, 0) > 0 or cnt[f] >= MIN_SAMPLES]      # 새 특징은 학습 구간에 표본이 충분할 때만 후보가 된다
    w, d = {}, {}
    for f in elig:
        rows = [(o["features"][f], o["net_pp"]) for o in train if f in o["features"]]
        corr = 0.0
        if len(rows) >= 3 and nm[f]["std"] > 0 and _std(ys) > 0:
            xs = [(x - nm[f]["mean"]) / nm[f]["std"] for x, _ in rows]
            yy = [y for _, y in rows]
            my, sy = _mean(yy), _std(yy)
            corr = _mean([x * (y - my) / sy for x, y in zip(xs, yy)]) if sy > 0 else 0.0
        pd = prior["direction"].get(f, 1)
        d[f] = (1 if corr >= 0 else -1) if abs(corr) * s >= 0.1 else pd                      # 방향은 증거가 충분할 때만 바꾼다
        w[f] = max(W_MIN, (prior["weights"].get(f) or base) * (1 + GAIN * s * abs(corr) * (1 if d[f] == (1 if corr >= 0 else -1) else 0)))
    tot = sum(w.values())
    w = {f: v / tot for f, v in w.items()}
    for _ in range(3):                                   # 상한을 넘으면 깎고 다시 정규화
        w = {f: min(W_MAX, v) for f, v in w.items()}
        tot = sum(w.values())
        w = {f: max(W_MIN, v / tot) for f, v in w.items()}
    tot = sum(w.values())
    return {f: round(v / tot, 6) for f, v in w.items()}, d, nm


def _get(state, vid):
    return next((v for v in state["versions"] if v["version"] == vid), None)


def _log(state, today, event, detail):
    state["log"].append({"at": today, "event": event, "detail": detail})
    state["log"] = state["log"][-60:]


def _norm_before(obs, cutoff):
    """cutoff 날짜 이전에 만기된 관측만으로 만든 정규화 통계(챔피언이 통계를 안 갖고 있을 때 쓴다)."""
    return _norm_from([o for o in obs if o["matured_at"] <= cutoff])


def learn(state, obs, today):
    """상태와 관측으로 다음 상태를 계산한다(순수 함수, 같은 입력은 같은 결과). 반환 새 상태. today는 YYYY-MM-DD."""
    st = json.loads(json.dumps(state))
    n = len(obs)
    st["samples"] = n
    act = _get(st, st["active"])
    # 1) 롤백: 활성 학습 버전이 활성화 뒤 새 관측에서 직전 버전보다 확실히 나쁘면 되돌린다
    if act["version"] != "v0" and act.get("activated_at") and act.get("parent"):
        new = [o for o in obs if o["matured_at"] > act["activated_at"]]
        par = _get(st, act["parent"])
        if len(new) >= SHADOW_MIN and par:
            ta, tp = top_mean(act, new), top_mean(par, new, _norm_before(obs, act["activated_at"]))
            if ta < tp - ROLLBACK_MARGIN_PP:
                act["status"] = "rolled_back"
                par["status"] = "active"
                st["active"], st["rolled_back"] = par["version"], True
                _log(st, today, "rollback", f"{act['version']} 새 관측 {len(new)}개 상위 절반 {ta:.2f}pp < {par['version']} {tp:.2f}pp - {ROLLBACK_MARGIN_PP}")
                st["last_eval_n"] = n
                return st
    # 2) 섀도 확인
    sh = _get(st, st["shadow"]) if st["shadow"] else None
    if sh:
        new = [o for o in obs if o["matured_at"] > sh["created_at"]]
        if len(new) >= SHADOW_MIN:
            ts, ta = top_mean(sh, new), top_mean(act, new, _norm_before(obs, sh["created_at"]))
            if ts >= ta + PROMOTE_MARGIN_PP and ts > 0:
                act["status"] = "retired"
                sh["status"], sh["activated_at"], sh["parent"] = "active", today, act["version"]
                st["active"], st["shadow"], st["rolled_back"] = sh["version"], None, False
                _log(st, today, "promote", f"{sh['version']} 새 관측 {len(new)}개 {ts:.2f}pp >= {act['version']} {ta:.2f}pp + {PROMOTE_MARGIN_PP}")
            else:
                sh["status"], st["shadow"] = "rejected", None
                _log(st, today, "shadow_rejected", f"{sh['version']} 새 관측 {len(new)}개 {ts:.2f}pp vs 챔피언 {ta:.2f}pp")
            st["last_eval_n"] = n
        return st
    # 3) 새 챌린저(새 관측이 생겼을 때만 평가한다: 같은 입력 재실행은 아무것도 안 바꿈)
    if n < MIN_SAMPLES or n <= st["last_eval_n"]:
        return st
    k = int(n * TRAIN_FRAC)
    train, valid = obs[:k], obs[k:]
    st["last_eval_n"] = n
    if len(valid) < VALID_MIN:
        return st
    w, d, nm = fit(train, act)
    cand = {"version": f"v{len(st['versions'])}", "weights": w, "direction": d, "norm": nm, "parent": act["version"], "status": "shadow", "created_at": today, "activated_at": None,
            "train_n": len(train), "valid_n": len(valid), "train_through": train[-1]["matured_at"]}
    tc, ta = top_mean(cand, valid), top_mean(act, valid, nm)
    cand["valid_top_pp"] = round(tc, 4)
    if tc >= ta + CREATE_MARGIN_PP:
        cand["reason"] = f"시간순 검증(학습 {len(train)}개 -> 검증 {len(valid)}개)에서 상위 절반 평균 초과수익 {tc:.2f}pp > 챔피언 {ta:.2f}pp + {CREATE_MARGIN_PP}. 새 관측 {SHADOW_MIN}개로 다시 확인될 때까지 섀도."
        cand["hash"] = _version_hash(cand)
        st["versions"].append(cand)
        st["shadow"] = cand["version"]
        _log(st, today, "shadow_created", cand["reason"])
    else:
        _log(st, today, "challenger_rejected", f"검증 {len(valid)}개에서 {tc:.2f}pp <= 챔피언 {ta:.2f}pp + {CREATE_MARGIN_PP}. 가중치 유지.")
    return st


def rank(state, feats_by_ticker):
    """활성 버전으로 후보 순위를 낸다. 학습 전(v0)이면 보정 없음(None)이다. 반환 {version, status, ranking:[{ticker, score}]} 또는 None."""
    act = _get(state, state["active"])
    if act["version"] == "v0" or not act.get("norm"):
        return None
    sc = {t: score(act, f) for t, f in feats_by_ticker.items() if len(f) >= 2}
    return {"version": act["version"], "ranking": [{"ticker": t, "score": round(s, 4)} for t, s in sorted(sc.items(), key=lambda kv: (-kv[1], kv[0]))]}


def tilt(state, feats_by_ticker):
    """분할 진입 배분 배수 {ticker: 0.7~1.3}. 활성 학습 버전이 없거나 후보가 2개 미만이면 빈 dict(보정 없음)."""
    r = rank(state, feats_by_ticker)
    if not r or len(r["ranking"]) < 2:
        return {}
    sc = [x["score"] for x in r["ranking"]]
    m, s = _mean(sc), _std(sc)
    if s == 0:
        return {}
    return {x["ticker"]: round(min(1 + TILT_MAX, max(1 - TILT_MAX, 1 + 0.15 * (x["score"] - m) / s)), 4) for x in r["ranking"]}


def latest_features(known, ticker, now_iso):
    """지금까지 확정된 가장 최근 시세 증거의 특징(진입 배분용). 마감 전 중간 봉은 제외한다."""
    best = None
    for i in known.values():
        d = i.get("data") or {}
        if i.get("kind") == "market" and i.get("ticker") == ticker and d.get("partial_bar_dropped") is not None and str(i.get("fetched_at", "")) <= now_iso:
            if best is None or i["fetched_at"] > best["fetched_at"]:
                best = i
    f = feature_vector(best) if best else {}
    f.update(financial_features(known, ticker, _day(now_iso))[0])
    return f


def path(root, account):
    return os.path.join(root, "strategy", f"{account}.json")


def load(root, account):
    try:
        st = json.load(open(path(root, account), encoding="utf-8"))
        return st if st.get("account") == account and st.get("schema") == SCHEMA else new_state(account)
    except (OSError, ValueError):
        return new_state(account)


def save(root, state):
    p = path(root, state["account"])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)


def export_fields(state):
    """summary.json의 accounts[계좌].strategy_learning. 실제 상태만 싣는다(학습 성과를 주장하지 않는다)."""
    act = _get(state, state["active"])
    n = state.get("samples", 0)
    if state.get("shadow"):
        status = "shadow"
    elif state["active"] != "v0":
        status = "active"
    elif state.get("rolled_back"):
        status = "rollback"
    else:
        status = "collecting"
    updates = sum(1 for v in state["versions"] if v["version"] != "v0" and v["status"] in ("active", "retired", "rolled_back"))
    shadow = _get(state, state["shadow"]) if state.get("shadow") else None
    reason = (shadow or act)["reason"] if (shadow or state["active"] != "v0") else (f"표본 부족 {n}/{MIN_SAMPLES}: 가중치 균등 유지, 순위 보정과 배분 조정 없음" if n < MIN_SAMPLES else "검증을 통과한 개선안 없음: 가중치 유지")
    ref = shadow or act
    return {"schema_version": 1, "status": status, "active_version": state["active"], "samples": n, "updates": updates, "updated_at": (state["log"][-1]["at"] + "T00:00:00+00:00") if state["log"] else None,
            "validation_excess_pp": ref.get("valid_top_pp"), "weights": act["weights"], "reason": reason,
            "shadow_version": state.get("shadow"), "last_applied": (state.get("applied") or [None])[-1],
            "features": [{"id": f, "label": REGISTRY[f]["label"], "weight": act["weights"].get(f, 0.0), "direction": act["direction"].get(f, 1), "unit": REGISTRY[f]["unit"], "version": REGISTRY[f]["version"], "source": REGISTRY[f]["source"]} for f in FEATURES]}


def run(ai_root, data_root, accounts, today, known=None):
    """모든 계좌의 상태를 갱신해 저장한다. 반환 {계좌: 상태}. 계좌마다 자기 일지만 읽는다."""
    known = known if known is not None else E.known_ids(data_root)
    out = {}
    for a in accounts:
        obs, _ = observations(ai_root, data_root, a, today, known)
        st = learn(load(data_root, a), obs, today.isoformat() if isinstance(today, (date, datetime)) else today)
        save(data_root, st)
        out[a] = st
    return out
