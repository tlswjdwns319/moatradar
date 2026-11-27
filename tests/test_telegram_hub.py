import io
import json

from moatradar import notify as N
from moatradar.aiinvest import notify_events as NE, store as S

ENV = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/paper.yml@refs/heads/main", "GITHUB_RUN_ID": "100"}


def opener(runs):
    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return lambda req, timeout=30: R(json.dumps({"workflow_runs": runs}).encode())


def run(i, c):
    return {"id": i, "conclusion": c}


def test_previous_conclusion_skips_current_cancelled_and_unknown():
    ok = opener([run(100, "failure"), run(99, "cancelled"), run(98, "success")])
    assert N.previous_conclusion(ok, ENV) == "success"                              # 이번 실행(100)과 취소는 건너뜀
    assert N.previous_conclusion(opener([]), ENV) is None
    assert N.previous_conclusion(opener([run(1, "failure")]), {k: v for k, v in ENV.items() if k != "GITHUB_TOKEN"}) is None   # 토큰 없으면 모름
    boom = lambda req, timeout=30: (_ for _ in ()).throw(OSError("net"))
    assert N.previous_conclusion(boom, ENV) is None


def test_failure_alert_only_on_state_change_and_once_per_run(tmp_path):
    sent = []
    env = dict(ENV, RUNNER_TEMP=str(tmp_path))
    send = lambda text, silent=False: sent.append(text)
    assert N.notify_failure("장애", send, opener([run(98, "success")]), env) == "sent"
    assert N.notify_failure("장애2", send, opener([run(98, "success")]), env) == "skip_same_run"     # 같은 실행의 두 번째 실패 단계
    env2 = dict(ENV, GITHUB_RUN_ID="101", RUNNER_TEMP=str(tmp_path))
    assert N.notify_failure("장애", send, opener([run(100, "failure")]), env2) == "skip_repeat"       # 계속 실패 중이면 침묵
    env3 = dict(ENV, GITHUB_RUN_ID="102", RUNNER_TEMP=str(tmp_path))
    assert N.notify_failure("장애", send, opener([]), env3) == "sent"                                 # 이력을 모르면 알린다(무알림 방지)
    assert len(sent) == 2


def test_recovery_only_after_failure():
    sent = []
    send = lambda text, silent=False: sent.append((text, silent))
    assert N.notify_recovery("모의투자", send, opener([run(98, "failure")]), ENV) == "sent"
    assert N.notify_recovery("모의투자", send, opener([run(98, "success")]), ENV) == "skip"
    assert N.notify_recovery("모의투자", send, opener([]), ENV) == "skip"
    assert len(sent) == 1 and sent[0][1] is True and "복구" in sent[0][0]


def put_fill(root, acct, fid):
    led = S.load_ledger(root, acct)
    led["fills"].append({"fill_id": fid, "side": "buy", "ticker": "VOO", "shares": 2, "price_krw": 800000, "date": "2026-11-27", "effective_at": "2026-11-27T14:30:00+00:00"})
    S.save_ledger(root, led)


def test_fill_alert_seeds_first_then_sends_once_and_retries_failures(tmp_path):
    root = str(tmp_path)
    put_fill(root, "claude", "f1")
    sent = []
    assert NE.notify_new_fills(root, sent.append) == 0 and sent == []                   # 첫 실행은 기록만(백필 폭주 방지)
    put_fill(root, "claude", "f2")
    assert NE.notify_new_fills(root, sent.append) == 1 and "Claude" in sent[0] and "VOO" in sent[0]
    assert NE.notify_new_fills(root, sent.append) == 0                                  # 같은 체결은 두 번 안 보냄
    put_fill(root, "gpt", "f3")
    def bad(_): raise OSError("tg down")
    assert NE.notify_new_fills(root, bad) == 0                                          # 발송 실패는 기록하지 않음
    assert NE.notify_new_fills(root, sent.append) == 1                                  # 다음 실행에서 재시도
    assert NE.notify_new_fills(root, sent.append) == 0


def test_every_alerting_workflow_uses_the_single_state_aware_path():
    import glob
    import re
    for f in glob.glob(".github/workflows/*.yml"):
        s = open(f, encoding="utf-8").read()
        assert "api.telegram.org" not in s, f + ": 워크플로에서 텔레그램을 직접 부르면 안 된다(통합 경로만 사용)"
        if "notify-failure" in s:
            assert "actions: read" in s, f + ": 직전 실행 결과를 읽을 권한 필요"
            assert s.count("GITHUB_TOKEN: ${{ github.token }}") >= s.count("notify-failure") + s.count("notify-recovery") - 0, f
            assert "notify-recovery" in s, f + ": 복구 알림 단계 필요"
    ex = open(".github/workflows/ai-exec.yml", encoding="utf-8").read()
    assert "python -m moatradar ainotify" in ex and "python -m moatradar.ops_digest" in ex
    assert re.findall(r"git add (\S+)", ex) == ["data/ai"] * 3                           # 체결 알림 기록도 data/ai 아래만


def test_fill_design_uses_only_account_specific_pre_fill_grades():
    f = {"account": "gpt", "market": "US", "ticker": "ADBE", "side": "buy",
         "effective_at": "2026-11-27T14:30:00+00:00", "shares": 0.2,
         "price_krw": 300000, "amount_krw": 60000, "fee_krw": 60}
    r = {"gpt": {"US:ADBE": {"gpt": {"at": "2026-11-27T14:00:00Z", "buy_grade": "A+", "hold_grade": None},
                             "claude": {"at": "2026-11-27T14:00:00Z", "buy_grade": "F"}}},
         "claude": {"US:ADBE": {"claude": {"at": "2026-11-27T14:00:00Z", "buy_grade": "D"}}}}
    msg = NE.fmt(f, r)
    assert "🟢 SONAR | 모의 매수 체결" in msg
    assert "매수 등급: A+" in msg and "보유 등급: 미평가" in msg
    assert "매수 등급: F" not in msg and "매수 등급: D" not in msg
    assert "60,000원" in msg and "0.2주" in msg and "23:30:00 KST" in msg
    r["gpt"]["US:ADBE"]["gpt"]["at"] = "2026-11-27T15:00:00Z"
    assert "매수 등급: 미평가" in NE.fmt(f, r)


def test_joint_sell_design_and_realized_return():
    f = {"account": "joint", "market": "US", "ticker": "ADBE", "side": "sell",
         "effective_at": "2026-11-27T14:30:00Z", "shares": 1,
         "price_krw": 120000, "amount_krw": 120000, "fee_krw": 1000,
         "realized_krw": 19000}
    r = {"joint": {"US:ADBE": {"gpt": {"at": "2026-11-27T14:00:00Z", "buy_grade": "C0"},
                                "claude": {"at": "2026-11-27T14:00:00Z", "hold_grade": "D"}}}}
    msg = NE.fmt(f, r)
    assert "🔴 SONAR | 모의 매도 체결" in msg
    assert "GPT 매수 등급: C0" in msg and "Claude 보유 등급: D" in msg
    assert "+19,000원" in msg and "+19.00%" in msg
    assert "실현 수익률" not in NE.fmt(dict(f, realized_krw=None), r)


def test_fill_alert_shows_company_name_with_ticker():
    f = {"account": "claude", "market": "KR", "ticker": "267260.KS", "side": "buy", "shares": 1, "price_krw": 1000,
         "amount_krw": 1000, "fee_krw": 1, "effective_at": "2026-11-27T00:00:00+00:00"}
    assert "종목: HD현대일렉트릭 (267260.KS)" in NE.fmt(f, {}, {"267260.KS": "HD현대일렉트릭"})
    assert "종목: 뱅가드 S&P500 ETF (VOO)" in NE.fmt(dict(f, market="US", ticker="VOO"), {}, {})
    assert "종목: 123456.KS" in NE.fmt(dict(f, ticker="123456.KS"), {}, {})


def test_shared_symbol_names_for_actual_korean_fills(tmp_path):
    names = NE.load_names(authored=str(tmp_path / "missing"), root="data/ai")
    for ticker, name in {"204620.KQ": "글로벌텍스프리", "214450.KQ": "파마리서치",
                         "267260.KS": "HD현대일렉트릭", "439260.KS": "대한조선"}.items():
        assert name + " (" + ticker + ")" in NE.fmt({"ticker": ticker, "market": "KR", "side": "buy"}, {}, names)
