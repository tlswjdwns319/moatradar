import random

from moatradar.aiinvest import signals as SG


def synth(n_names=60, n_days=1400, planted=None, seed=1):
    """planted가 "mom"이면 최근 12개월 모멘텀이 높은 종목이 다음 달에도 더 오르게 만든다. None이면 순수 무작위."""
    rnd = random.Random(seed)
    dates = [f"{2021 + d // 252}-{(d % 252) // 21 + 1:02d}-{d % 21 + 1:02d}" for d in range(n_days)]
    drift = [rnd.uniform(-0.0006, 0.0010) for _ in range(n_names)]            # 종목마다 고정된 추세(모멘텀이 실제로 이어지는 세계)
    prices = {}
    for i in range(n_names):
        px, p = [], 100.0
        for d in range(n_days):
            mu = drift[i] if planted == "mom" else 0.0
            p *= 1 + mu + rnd.gauss(0, 0.012)
            px.append(p)
        prices[f"T{i}"] = px
    bench, b = [], 100.0
    for d in range(n_days):
        b *= 1 + 0.0003 + rnd.gauss(0, 0.008)
        bench.append(b)
    return prices, dates, bench


def test_a_planted_momentum_effect_is_found_and_pure_noise_is_not():
    prices, dates, bench = synth(planted="mom")
    out = SG.study(prices, dates, bench)
    assert SG.verdict(out["mom_12_1"]) == "후보" and out["mom_12_1"]["ic_mean"] > 0.05
    assert out["rev_1m"]["top_excess_mean"] < out["mom_12_1"]["top_excess_mean"]
    noise = SG.study(*synth(planted=None, seed=7))
    assert [s for s in SG.SIGNALS if SG.verdict(noise[s]) == "후보"] == []                # 무작위 세계에서는 후보가 안 나온다(우연 통과 방지 확인)


def test_features_use_only_past_data():
    px = [100.0 + i for i in range(400)]
    f = SG.features(px, 300)
    altered = px[:301] + [1.0] * 99                                                       # t 이후 값을 바꿔도 신호는 같아야 한다
    assert SG.features(altered, 300) == f
    assert SG.features(px, 100)["mom_12_1"] is None and SG.features(px, 100)["trend"] is None   # 과거가 모자라면 계산 안 함(추정하지 않음)


def test_too_few_names_or_dates_gives_no_verdict():
    prices, dates, bench = synth(n_names=10, planted="mom")
    out = SG.study(prices, dates, bench)
    assert all(SG.verdict(out[s]) == "표본 부족" for s in SG.SIGNALS)
    assert SG.spearman([1, 2], [1, 2]) is None and SG.spearman([1, 2, 3, 4], [1, 2, 3, 4]) == 1.0
