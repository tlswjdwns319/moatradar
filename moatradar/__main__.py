import argparse
import json
import os
import re
import sys
from datetime import date

from . import notify
from .collect import collect
from .report import build


def main(argv=None):
    ap = argparse.ArgumentParser(prog="moatradar")
    ap.add_argument("--data-dir", default="data")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="수집 + 빌드 (+ 새 공시 알림)")
    run.add_argument("--notify", action="store_true")
    sub.add_parser("notify-latest", help="저장된 가장 최근 공시 알림을 다시 보냄(텔레그램 테스트)")
    sub.add_parser("build", help="저장된 공시로 events.csv, positions.csv 재생성(오프라인)")
    sub.add_parser("backtest", help="공시일 기준 백테스트(OpenFIGI, Yahoo 필요)")
    sub.add_parser("fundamentals", help="SEC XBRL로 품질 지표(ROIC, FCF, 부채비율) 생성")
    sub.add_parser("strategies", help="미리 정한 규칙을 탐색/검증 구간으로 나눠 평가")
    sc = sub.add_parser("screen", help="버크셔식 스크리너 백테스트(위키 유니버스, SEC, Yahoo 필요)")
    sc.add_argument("--universe", default="sp500", choices=["sp500", "sp1000"])
    sc.add_argument("--pit", action="store_true", help="각 분기 시작일의 실제 S&P 500 구성 종목만 후보로(생존편향 보정, sp500만)")
    sub.add_parser("enginebt", help="지금 엔진 세 계좌를 과거 일봉으로 매일 그대로 재생(screen --pit 결과 필요)")
    sub.add_parser("aidata", help="AI 투자 단계 1: 전체 유니버스 시세 수집 시험(읽기만, Actions 전용)")
    sub.add_parser("strategy-learn", help="계좌별 자가학습 갱신: 일지의 만기 결과 -> 시간순 검증 -> 섀도 -> 활성 또는 롤백(data/ai/strategy/<계좌>.json)")
    sr = sub.add_parser("strategy-rank", help="활성 학습 버전으로 후보 순위를 본다(학습 전이면 보정 없음)")
    sr.add_argument("--account", required=True, choices=["gpt", "claude", "joint"])
    sr.add_argument("tickers", nargs="+")
    sub.add_parser("aiexec", help="AI 계좌 결정 체결(수동)")
    sub.add_parser("aievidence", help="AI 분석 대상 종목의 증거 팩 수집")
    sub.add_parser("aitrigger", help="장중 조건 주문 실행기(청산, 익절, 지정가 진입). 정규장이 아니면 바로 끝남")
    sub.add_parser("aidecide", help="승인된 AI 분석을 결정 파일로 변환(자율 승인된 계좌만 기록)")
    sub.add_parser("aikrscreen", help="한국 전체 재무 스크리닝(읽기 전용)")
    sub.add_parser("aikrverify", help="한국 후보 검증(공시 위험, 분기 추세, 규모, 가치)")
    sub.add_parser("aisignals", help="시장한테 먼저 묻기: 신호별 VOO 대비 초과수익 예측력 연구(읽기 전용)")
    sub.add_parser("aiexport", help="AI 커뮤니티와 분석 데이터를 UI용 JSON으로 내보내기")
    sub.add_parser("aidemo", help="AI 체결 끝까지 시험(임시 폴더, 레포에 안 씀)")
    sub.add_parser("etfentry", help="ETF 편입 규칙 시험(Yahoo 필요)")
    sub.add_parser("goldkrw", help="금을 원화 기준(KRX 금현물 대용)으로 시험(Yahoo 필요)")
    sub.add_parser("hedgetest", help="금/은을 사도 되는지 과거 시세로 시험(Yahoo 필요)")
    sub.add_parser("bars", help="VOO, QQQ 최근 일봉을 출력(시세 이상 점검용, 읽기만)")
    sub.add_parser("evaluate", help="모의투자 장부로 VOO 초과 증거를 평가(읽기만, 규칙 안 바꿈)")
    sub.add_parser("buytest", help="ETF 눌림 매수 규칙 vs 바로 매수 과거 시험(Yahoo 필요, EXPERIMENTAL)")
    sub.add_parser("cashtest", help="현금성 자산(SGOV) 위험 회피 규칙 과거 시험(Yahoo 필요, EXPERIMENTAL)")
    sub.add_parser("paper", help="모의투자 하루치 실행(가상 거래만, 진짜 주문 없음)")
    sub.add_parser("panel", help="거장 심사: 투자자 다섯 관점으로 보유 기업을 심사(표시와 기록만, 매매에 안 씀)")
    pv = sub.add_parser("paper-preview", help="가장 최근 거래일 모의투자 보고를 텔레그램으로 다시 보냄(장부 안 건드림)")
    pv.add_argument("--sample", action="store_true", help="화면 확인용: 첫 매수에 임의 점수를 붙임(버핏 계좌만)")
    js = sub.add_parser("jointsign", help="공동투자 스레드에 서명 투표를 추가(비밀키는 환경 변수 JOINT_KEY, 화면에 안 찍음)")
    js.add_argument("--proposal", required=True)
    js.add_argument("--who", required=True, choices=["gpt", "claude"])
    js.add_argument("--stance", required=True, choices=["support", "oppose", "conditional"])
    js.add_argument("--reason", required=True)
    jc = sub.add_parser("jointcomment", help="PR 댓글 명령(/joint-vote, /joint-say)을 처리. 환경 변수 COMMENT_BODY, COMMENT_LOGIN, 서명 때만 JOINT_KEY")
    jc.add_argument("--phase", required=True, choices=["resolve", "apply", "gate"])
    cc = sub.add_parser("crosscheck", help="PR 댓글 명령 /cross-check 처리(상대 AI의 분석 교차검증 기록). 환경 변수 COMMENT_BODY, COMMENT_LOGIN, COMMENT_USER_ID, apply 때 ANALYSIS_FILE")
    cc.add_argument("--phase", required=True, choices=["resolve", "apply"])
    pf = sub.add_parser("analysis-preflight", help="분석 파일 사전 점검(출처, kill_rules, 장중 시세, 해시). 인자가 없으면 ai/analysis 전체")
    pf.add_argument("paths", nargs="*")
    nf = sub.add_parser("notify-failure", help="실패 알림 전송(상태가 바뀔 때만)")
    nf.add_argument("--detail", default="")
    nr = sub.add_parser("notify-recovery", help="직전 실행이 실패였을 때만 복구 알림 1회")
    nr.add_argument("--detail", default="")
    sub.add_parser("ainotify", help="AI 계좌의 새 체결을 텔레그램에 1회만 알림(체결 ID 기반 중복 방지)")
    args = ap.parse_args(argv)

    if args.cmd == "build":
        events, warnings = build(args.data_dir)
        print(f"이벤트 {len(events)}건, 경고 {len(warnings)}건")
        return 0

    if args.cmd == "notify-latest":
        from .collect import load_filings
        filings = sorted(load_filings(args.data_dir), key=lambda f: f["acceptance"])
        if not filings:
            raise RuntimeError("저장된 공시가 없음")
        events, _ = build(args.data_dir)
        rec = filings[-1]
        notify.send("[MoatRadar 테스트] 가장 최근 공시 알림을 다시 보낸 것(소리 울림)\n\n" + notify.format_new_filing(rec, events))
        notify.send("[MoatRadar 테스트] 매일 오는 점검 메시지(무음)\n\n" + notify.format_heartbeat(filings, events), silent=True)
        return 0

    if args.cmd == "paper-preview":
        from pathlib import Path
        from . import paper
        print("보냄:", paper.preview_reports(Path(args.data_dir), notify.send, comment=None if args.sample else notify.ai.comment, sample=args.sample))
        return 0

    if args.cmd == "backtest":
        from . import backtest
        summ, skipped = backtest.main(args.data_dir)
        for r in summ:
            print(f"{r['action']:9} {r['horizon']:4}일 n={r['n']:3} 평균초과 {r['mean_excess'] * 100:+.1f}% 승률 {r['hit_rate'] * 100:.0f}%")
        print("제외:", skipped)
        return 0

    if args.cmd == "fundamentals":
        from . import fundamentals
        fundamentals.main(args.data_dir)
        return 0

    if args.cmd == "strategies":
        from . import strategies
        print("\n".join(strategies.main(args.data_dir)))
        return 0

    if args.cmd == "strategy-learn":
        from datetime import date as _date
        from .aiinvest import strategy
        for a, st in strategy.run(os.environ.get("AI_AUTHORED", "ai"), os.environ.get("AIROOT", "data/ai"), ["gpt", "claude", "joint"], _date.today()).items():
            ex = strategy.export_fields(st)
            print(f"{a}: {ex['status']} 활성 {ex['active_version']} 표본 {ex['samples']} - {ex['reason']}")
        return 0

    if args.cmd == "strategy-rank":
        from datetime import datetime, timezone
        from .aiinvest import evidence as EV, strategy
        known = EV.known_ids(os.environ.get("AIROOT", "data/ai"))
        feats = {t: strategy.latest_features(known, t, datetime.now(timezone.utc).isoformat()) for t in args.tickers}
        st = strategy.load(os.environ.get("AIROOT", "data/ai"), args.account)
        print(json.dumps({"account": args.account, "active_version": st["active"], "features": feats, "ranking": strategy.rank(st, feats)}, ensure_ascii=False, indent=1))
        return 0

    if args.cmd == "aiexec":
        from .aiinvest import run
        return run.exec_main()

    if args.cmd == "aievidence":
        from .aiinvest import run
        return run.evidence_main()

    if args.cmd == "aitrigger":
        from .aiinvest import run
        return run.trigger_main()

    if args.cmd == "aidecide":
        from .aiinvest import run
        return run.decide_main()

    if args.cmd == "aikrscreen":
        from .aiinvest import run
        return run.krscreen_main()

    if args.cmd == "aikrverify":
        from .aiinvest import run
        return run.krverify_main()

    if args.cmd == "aisignals":
        from .aiinvest import run
        return run.signals_main()

    if args.cmd == "aiexport":
        from .aiinvest import run
        return run.export_main()

    if args.cmd == "aidemo":
        from .aiinvest import run
        return run.demo_main()

    if args.cmd == "aidata":
        from .aiinvest import run
        return run.main()

    if args.cmd == "enginebt":
        from . import enginebt
        print("\n".join(enginebt.main(args.data_dir)))
        return 0

    if args.cmd == "screen":
        from . import screen
        print("\n".join(screen.main(args.data_dir, args.universe, pit=args.pit)))
        return 0

    if args.cmd == "etfentry":
        from . import etfentry
        print("\n".join(etfentry.main(args.data_dir)))
        return 0
    if args.cmd == "goldkrw":
        from . import goldkrw
        print("\n".join(goldkrw.main(args.data_dir)))
        return 0
    if args.cmd == "hedgetest":
        from . import hedgetest
        print("\n".join(hedgetest.main(args.data_dir)))
        return 0

    if args.cmd == "bars":
        from . import screen
        for t in ("VOO", "QQQ", "SGOV"):
            rows = screen.fetch_full(t)[0]
            print(t, [(r[0], round(r[1], 2), round(r[2], 2)) for r in rows[-8:]])
        return 0

    if args.cmd == "evaluate":
        from . import evaluate
        print("\n".join(evaluate.main(args.data_dir)))
        return 0

    if args.cmd == "buytest":
        from . import buytest
        print("\n".join(buytest.main(args.data_dir)))
        return 0

    if args.cmd == "cashtest":
        from . import cashtest
        print("\n".join(cashtest.main(args.data_dir)))
        return 0

    if args.cmd == "paper":
        from . import paper
        print("\n".join(paper.main(args.data_dir)))
        return 0

    if args.cmd == "panel":
        from . import panel
        print("\n".join(panel.main(args.data_dir)))
        return 0

    if args.cmd == "jointsign":
        from datetime import datetime, timezone
        from .aiinvest import joint
        key = os.environ.get("JOINT_KEY", "").strip()
        if not key:
            print("JOINT_KEY 환경 변수 없음(비밀 저장소에 키를 넣어야 함)")
            return 2
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.proposal):
            print("proposal 이름 형식 오류")
            return 2
        _, err = joint.add_signed_vote(f"ai/joint/{args.proposal}.json", args.who, args.stance, args.reason, datetime.now(timezone.utc), key)
        print("서명 투표 추가" if not err else "서명 투표 거부: " + "; ".join(err))
        return 0 if not err else 2

    if args.cmd == "jointcomment":
        from datetime import datetime, timezone
        from .aiinvest import joint, jointcomment as JC
        out = os.environ.get("GITHUB_OUTPUT")
        if args.phase == "gate":
            ok, why = JC.merge_policy(os.environ.get("PR_BRANCH", ""), json.loads(os.environ.get("PR_FILES", "[]")), os.environ.get("PROPOSAL", ""),
                                      os.environ.get("WHO", ""), os.environ.get("CMD", ""), os.environ.get("RUN_ID", ""))
            if out:
                with open(out, "a", encoding="utf-8") as f:
                    f.write(f"merge={'yes' if ok else 'no'}\nwhy={why}\n")
            print(ok, why)
            return 0

        def emit(**kv):
            if out:
                with open(out, "a", encoding="utf-8") as f:
                    for k, v in kv.items():
                        f.write(f"{k}={v}\n")
        who = JC.who_for(os.environ.get("COMMENT_LOGIN", ""), JC.load_actors(), os.environ.get("COMMENT_USER_ID", ""), JC.load_ids())
        cmd, perr = JC.parse(os.environ.get("COMMENT_BODY", ""))
        if cmd is None and perr is None:
            emit(ok="skip", who="", msg="공동투자 명령 아님")
            return 0
        if not who:
            emit(ok="no", who="", msg="이 로그인은 공동투자 신원으로 등록돼 있지 않음")
            return 0
        if perr:
            emit(ok="no", who=who, msg=perr)
            return 0
        if args.phase == "resolve":
            emit(ok="yes", who=who, cmd=cmd["cmd"], msg="명령 형식 확인")
            return 0
        path = f"ai/joint/{cmd['proposal']}.json"
        now = datetime.now(timezone.utc)
        try:
            if JC.is_repeat(json.load(open(path, encoding="utf-8")), who, cmd):
                emit(ok="no", who=who, cmd=cmd["cmd"], msg="거부: 직전과 같은 내용의 중복 명령")
                return 0
        except (OSError, ValueError):
            pass
        if cmd["cmd"] == "vote":
            key = os.environ.get("JOINT_KEY", "").strip()
            if not key:
                emit(ok="no", who=who, msg="서명키 없음")
                return 0
            _, err = joint.add_signed_vote(path, who, cmd["stance"], cmd["text"], now, key)
        else:
            _, err = joint.add_message(path, who, cmd["kind"], cmd["text"], now)
        emit(ok="no" if err else "yes", who=who, cmd=cmd["cmd"], proposal=cmd["proposal"], msg=("거부: " + "; ".join(err)).replace("\n", " ")[:500] if err else "반영됨")
        return 0

    if args.cmd == "analysis-preflight":
        import glob
        from .aiinvest import preflight
        return preflight.main(args.paths or sorted(glob.glob("ai/analysis/*/*.json")))

    if args.cmd == "crosscheck":
        import re as _re
        from datetime import datetime, timezone
        from .aiinvest import analysis as AN, evidence as EV, jointcomment as JC, preflight
        out = os.environ.get("GITHUB_OUTPUT")

        def emit(**kv):
            if out:
                with open(out, "a", encoding="utf-8") as f:
                    for k, v in kv.items():
                        f.write(f"{k}={str(v).replace(chr(10), ' ')}\n")
        who = JC.who_for(os.environ.get("COMMENT_LOGIN", ""), JC.load_actors(), os.environ.get("COMMENT_USER_ID", ""), JC.load_ids())
        cmd, perr = JC.parse_crosscheck(os.environ.get("COMMENT_BODY", ""))
        if cmd is None and perr is None:
            emit(ok="skip", who="", msg="교차검증 명령 아님")
            return 0
        if not who:
            emit(ok="no", who="", msg="이 로그인은 공동투자 신원으로 등록돼 있지 않음")
            return 0
        if perr:
            emit(ok="no", who=who, msg=perr)
            return 0
        if args.phase == "resolve":
            emit(ok="yes", who=who, pr=cmd["pr"], verdict=cmd["verdict"], msg="명령 형식 확인")
            return 0
        path = os.environ.get("ANALYSIS_FILE", "")
        if not _re.fullmatch(r"ai/analysis/(claude|gpt)/[A-Za-z0-9._-]+\.json", path):
            emit(ok="no", who=who, msg="분석 파일 경로가 규칙에 안 맞음")
            return 0
        try:
            a = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            emit(ok="no", who=who, msg="분석 파일을 읽지 못함")
            return 0
        b, err = AN.add_cross_check(a, who, cmd["verdict"], cmd["hash"], cmd["text"], datetime.now(timezone.utc))
        if not err and cmd["verdict"] == "approve":
            err = preflight.check(b, EV.known_ids("data/ai"))
        if err:
            emit(ok="no", who=who, msg=("거부: " + "; ".join(err))[:600])
            return 0
        with open(path, "w", encoding="utf-8") as f:
            json.dump(b, f, ensure_ascii=False, indent=1, sort_keys=True)
        emit(ok="yes", who=who, verdict=cmd["verdict"], analysis=b["analysis_id"], msg=f"교차검증 {cmd['verdict']} 기록됨")
        return 0

    if args.cmd == "notify-failure":
        url = os.environ.get("GITHUB_RUN_URL", "")
        print("실패 알림:", notify.notify_failure((args.detail + " " + url).strip()))
        return 0

    if args.cmd == "ainotify":
        from .aiinvest import notify_events
        return notify_events.main()

    if args.cmd == "notify-recovery":
        print("복구 알림:", notify.notify_recovery(args.detail))
        return 0

    new = collect(args.data_dir)
    events, warnings = build(args.data_dir)
    print(f"새 공시 {len(new)}건, 이벤트 {len(events)}건, 경고 {len(warnings)}건")
    for w in warnings:
        print("경고:", w)
    if args.notify:
        today = date.today()
        alerted = 0
        for rec in new:
            if notify.is_recent(rec, today):
                notify.send_alert(notify.format_new_filing(rec, events))
                alerted += 1
        if not alerted:
            from .collect import load_filings
            notify.send_alert(notify.format_heartbeat(load_filings(args.data_dir), events), silent=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
