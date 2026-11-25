"""동결한 규칙값 보호 장치(docs/FREEZE.md). 규칙을 일부러 바꿀 때만 이 파일을 같이 고친다.
이 파일이나 docs/FREEZE.md가 바뀐 PR은 자동 병합에서 빠지고 사용자 승인이 필요하다."""
from moatradar import paper as P

FROZEN = {"BUFFETT_N": 8, "BUFFETT_MAX": 12, "CONV_MIN": 3, "LOOSE_CONV_MIN": 2, "LOOSE_FCFY": -1.0,
          "BUFFETT_ETF_DIP": 0.10, "ETF_DIP": 0.05, "ETF_TIMEOUT_DAYS": 180, "DRY_POWDER": 1.0,
          "BROKEN_SELL": "loose", "BUFFETT_ADD_DD": None, "BUFFETT_SWAP": True, "SWAP_MIN_HOLD": 180,
          "HEDGE_CAP": 0.15, "GAP_DAYS": 14, "MAX_BUYS": 6, "DROP_SELL": 60, "STOP_ADD_DD": 0.20,
          "COST": 0.001, "PARK_VOO": False, "MAX_NEW": 2, "MAX_HOLD": 25, "FIRST_FRAC": 1 / 3, "ADD_FRAC": 0.5,
          "BROKEN": {"roic": 0.06, "roic5min": 0.05, "de": 2.0, "revcagr3": -0.05, "opm_chg3": -0.06},
          "HEDGES": ("GLD",), "BUFFETT_ETFS": ("VOO", "QQQ", "QQQM", "SCHD", "VTI", "SCHG", "VUG", "VIG", "BRK-B", "RSP", "VTV", "QUAL", "VYM", "DGRO", "IJH", "IJR")}


def test_frozen_rule_values_unchanged():
    diff = {k: (getattr(P, k, "없음"), v) for k, v in FROZEN.items() if getattr(P, k, "없음") != v}
    assert not diff, f"동결한 규칙값이 바뀜(현재, 동결값): {diff}"
