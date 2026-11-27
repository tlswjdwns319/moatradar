

import pytest


@pytest.fixture(autouse=True)
def _relax_bench_cap_for_legacy_fixtures(monkeypatch, request):
    """예전 테스트 분석들은 VOO 코어 85퍼센트 같은 값을 쓴다. 그 테스트들이 보려는 건 다른 규칙이라 상한만 풀어둔다.
    상한 자체는 tests/test_independent_gate.py가 실제 값(20퍼센트)으로 따로 검증한다(mark real_bench_cap)."""
    if "real_bench_cap" in request.keywords:
        return
    from moatradar.aiinvest import analysis as A
    monkeypatch.setattr(A, "BENCH_CAP", 1.01)


class _AllGraded(dict):
    def get(self, key, default=None):
        return True


@pytest.fixture(autouse=True)
def _grades_present_unless_testing_the_grade_gate(request, monkeypatch):
    """기존 체결 시험은 등급 유무와 무관하다. 등급 게이트를 직접 시험하는 test_grade_gate* 만 실제 함수를 쓴다."""
    if request.node.name.startswith("test_grade_gate"):
        return
    from moatradar.aiinvest import autonomy
    monkeypatch.setattr(autonomy, "_buy_grades", lambda ai_dir, now: _AllGraded())
