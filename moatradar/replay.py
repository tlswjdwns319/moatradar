"""Offline paper-engine replay. No network, broker, model or notification calls."""
import argparse
import copy
import gzip
import hashlib
import json
import math
import os
from datetime import date, datetime, timezone
from pathlib import Path
from . import paper
from .evaluate import evaluate

MODES = {mode: label for label, _, _, mode in paper.ACCOUNTS}


def engine_digest():
    h = hashlib.sha256()
    for name in ('paper.py', 'screen.py', 'evaluate.py', 'replay.py'):
        h.update(name.encode())
        h.update(Path(__file__).with_name(name).read_bytes())
    return h.hexdigest()


def timestamp(value):
    try:
        t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, ValueError, TypeError) as exc:
        raise ValueError('invalid timestamp') from exc
    if t.tzinfo is None:
        raise ValueError('timezone required')
    return t.astimezone(timezone.utc)


def positive(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0


def validate_frame(f, previous=None):
    now = timestamp(f['ts'])
    if previous is not None and now <= previous:
        raise ValueError('duplicate or unordered session')
    if date.fromisoformat(f['today']) != now.date():
        raise ValueError('session must use production UTC date')
    for key in ('signals_asof', 'prices_asof', 'dividends_asof', 'hedge_asof'):
        if timestamp(f[key]) > now:
            raise ValueError('future input: ' + key)
    if f.get('fx') is not None and (not positive(f['fx']) or timestamp(f['fx_asof']) > now):
        raise ValueError('invalid or future FX')
    if type(f['market_open_today']) is not bool:
        raise ValueError('explicit market-open flag required')
    if not positive(f['prices'].get(paper.BENCH)) or any(not positive(v) for v in f['prices'].values()):
        raise ValueError('valid benchmark and quotes required')
    for rows in f['closes'].values():
        if not isinstance(rows, list) or any(not positive(v) for v in rows):
            raise ValueError('invalid closes')
    if date.fromisoformat(f['snapshot']['date']) > now.date():
        raise ValueError('future snapshot')
    for rows in f.get('dividends', {}).values():
        for day, amount in rows:
            if date.fromisoformat(day) > now.date() or not positive(amount):
                raise ValueError('future or invalid dividend')
    return now


def replay(doc):
    """Run the same selection, transition and valuation as live, in memory only.

    Availability labels are supplied by the input source, not independently
    verified here. Equal replay results do not prove profitable investing.
    """
    if doc.get('version') != 1 or doc.get('evidence') not in ('recorded', 'synthetic'):
        raise ValueError('version and evidence type required')
    digest = engine_digest()
    if doc.get('engine_digest') != digest:
        raise ValueError('engine revision mismatch; use recorded source revision')
    if not doc['frames']:
        raise ValueError('no sessions; historical inputs were not reconstructed')
    ledgers = copy.deepcopy(doc.get('initial_ledgers', {}))
    if set(ledgers) - set(MODES):
        raise ValueError('unknown checkpoint account')
    first = timestamp(doc['frames'][0]['ts'])
    if ledgers and timestamp(doc['checkpoint_asof']) > first:
        raise ValueError('future checkpoint')
    for ledger in ledgers.values():
        if ledger is not None and (date.fromisoformat(ledger['started']) > first.date() or
                                  any(timestamp(h['ts']) > first for h in ledger.get('history', []))):
            raise ValueError('future checkpoint history')
    latest, previous = {}, None
    new_trades = {m: [] for m in MODES}
    for source in doc['frames']:
        now = validate_frame(source, previous)
        previous = now
        f = copy.deepcopy(source)
        inputs = paper.account_inputs(f['snapshot'], f['closes'], f.get('hedge_allowed', []))
        for mode, label in MODES.items():
            ledger = ledgers.get(mode)
            if ledger is None or not paper.ledger_matches_seed(ledger, f.get('fx')):
                if f.get('fx') is None and not doc.get('allow_usd_seed', False):
                    continue  # Live also defers a new KRW ledger when FX is missing.
                ledger = ledgers[mode] = paper.new_ledger(f['today'], f['prices'], f['fx'])
            i = inputs[mode]
            n_before = len(ledger['trades'])
            paper.advance_account(ledger, mode, i['picks'], f['prices'], i['timing'], f['today'], now,
                                  f.get('fx'), f['market_open_today'], i['etf'], i['notes'],
                                  f.get('dividends', {}), i['dets'])
            new_trades[mode].extend(copy.deepcopy(ledger['trades'][n_before:]))
            summary = paper.mark_account(ledger, f['prices'], f['today'], now, f.get('fx'), f.get('fx_ref'),
                                        label, i['dets'], doc.get('position_history_seed', {}), i.get('grades'), i.get('holds'), mode == 'buffett' and bool(paper.BROKEN_SELL), mode, (i['picks'], i['timing']))
            for key in ('cash', 'cash_krw', 'cash_basis_krw'):
                v = ledger.get(key)
                if v is not None and (not math.isfinite(v) or v < -1e-6):
                    raise ValueError('invalid ledger balance: ' + key)
            if any(not positive(p['qty']) or not positive(p['avg_cost']) for p in ledger['positions'].values()):
                raise ValueError('invalid position')
            latest[mode] = summary
    return {'version': 1, 'status': 'EXPERIMENTAL', 'evidence': doc['evidence'], 'engine_digest': digest,
            'sessions': len(doc['frames']), 'source': doc.get('source', ''), 'source_revision': doc.get('source_revision'),
            'limitations': ['Availability labels are asserted by the input source, not independently verified.',
                            'Matches existing paper fills, dividend timing and currency conventions, not broker execution.',
                            'No historical universe repair or retrospective intraday reconstruction.',
                            'Replay parity is not evidence of investment profitability.'],
            'accounts': {m: {'ledger': ledgers[m], 'summary': s, 'replayed_trades': new_trades[m],
                             'evaluation': evaluate([h for h in ledgers[m].get('history', []) if timestamp(h['ts']) >= first.replace(second=0, microsecond=0)], new_trades[m])}
                         for m, s in latest.items()}}


def compact_frame(frame, base):
    """저장 용량을 줄인다. 같은 날 파일의 첫 프레임(base)과 오늘 값 하나만 다른 종목은 마지막 값만 적고, 이력이 달라졌거나 새 종목은 전체를 적는다."""
    if base is None:
        return frame
    last, full = {}, {}
    for t, v in frame['closes'].items():
        b = base.get(t)
        if b is not None and len(b) == len(v) and b[:-1] == v[:-1]:
            last[t] = v[-1]
        else:
            full[t] = v
    out = {k: v for k, v in frame.items() if k != 'closes'}
    out['closes_delta'] = {'last': last, 'full': full}
    return out


def expand_frame(stored, base):
    """compact_frame의 반대. 저장한 모양을 운영 때 입력과 같은 전체 종가 목록으로 되돌린다."""
    if 'closes_delta' not in stored:
        return stored
    d = stored['closes_delta']
    closes = {t: base[t][:-1] + [x] for t, x in d['last'].items()}
    closes.update(d['full'])
    out = {k: v for k, v in stored.items() if k != 'closes_delta'}
    out['closes'] = closes
    return out


def expand_all(frames):
    base = frames[0]['closes'] if frames else None
    return [expand_frame(f, base) for f in frames]


def capture_session(base, snapshot, prices, closes, divs, allowed, now, today, fx, fx_ref, market_open_today):
    """Archive already fetched inputs. First header holds existing ledgers.

    One compressed JSONL per UTC day and engine revision, no extra requests.
    All live price gates require at most the last 253 closes.
    """
    digest = engine_digest()
    folder = Path(base) / 'paper' / 'replay_inputs'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{now.date().isoformat()}-{digest[:12]}.jsonl.gz'
    stamp = now.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    rules = {n: {'picks': v['picks'], 'detail': v.get('detail', {})}
             for n, v in snapshot['rules'].items() if n.startswith(('S2 ', 'S5 ', 'S6 '))}
    frame = {'ts': stamp, 'today': today, 'signals_asof': stamp, 'prices_asof': stamp,
             'dividends_asof': stamp, 'hedge_asof': stamp, 'fx_asof': stamp, 'fx': fx, 'fx_ref': fx_ref,
             'market_open_today': market_open_today, 'snapshot': {'date': snapshot['date'], 'rules': rules, 'health': snapshot.get('health', {})},
             'prices': prices, 'closes': {t: v[-max(paper.MIN_BARS, paper.ETF_BARS + 1):] for t, v in closes.items()},
             'dividends': divs, 'hedge_allowed': sorted(allowed)}
    validate_frame(frame)
    header, base_closes = None, None
    if not path.exists():
        ledgers = {}
        for _, lname, _, mode in paper.ACCOUNTS:
            lp = Path(base) / 'paper' / lname
            ledgers[mode] = json.loads(lp.read_text(encoding='utf-8')) if lp.exists() else None
        header = {'version': 1, 'evidence': 'recorded', 'source': 'inputs observed by paper.main at capture time',
                  'engine_digest': digest, 'source_revision': os.environ.get('GITHUB_SHA'), 'checkpoint_asof': stamp, 'initial_ledgers': ledgers,
                  'allow_usd_seed': bool(os.environ.get('PAPER_ALLOW_USD_SEED')),
                  'position_history_seed': paper.load_position_history_seed(Path(base) / 'paper' / 'position_history_seed.json')}
    else:
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            old = [json.loads(line) for line in stream]
        if old[0]['engine_digest'] != digest:
            raise ValueError('archive revision mismatch')
        base_closes = old[1]['closes'] if len(old) > 1 else None
        last = expand_all(old[1:])[-1] if len(old) > 1 else old[-1]
        if last.get('ts') == stamp:
            if last != frame:
                raise ValueError('conflicting session timestamp')
            return path
        if timestamp(last['ts']) >= now.astimezone(timezone.utc):
            raise ValueError('archive timestamps out of order')
    with gzip.open(path, 'at', encoding='utf-8') as stream:
        for item in ([header, frame] if header else [compact_frame(frame, base_closes)]):
            stream.write(json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n')
    return path


def load_document(path):
    path = Path(path)
    if path.suffix == '.gz':
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            items = [json.loads(line) for line in stream]
        if len(items) < 2:
            raise ValueError('archive has no sessions')
        return {**items[0], 'frames': expand_all(items[1:])}
    return json.loads(path.read_text(encoding='utf-8'))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('input', type=Path)
    ap.add_argument('--output', type=Path, help='Create a new file; never overwrite an existing file')
    args = ap.parse_args(argv)
    result = replay(load_document(args.input))
    text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(text + '\n')
    else:
        print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

