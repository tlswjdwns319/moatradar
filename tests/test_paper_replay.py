"""SYNTHETIC sessions. Test engine parity and accounting, not profitability."""
import copy
import gzip
import json
import urllib.request
from datetime import date, datetime, timedelta, timezone
import pytest
from moatradar import paper, replay


def snapshot(tickers=('A', 'B')):
    detail = {t: {'roic': .2, 'roic5min': .15, 'de': .3, 'fcfy': .08,
                  'revcagr3': .08, 'opm_chg3': .01} for t in tickers}
    return {'date': '2026-11-01', 'rules': {
        'S2 synthetic': {'picks': list(tickers), 'detail': detail},
        'S5 synthetic': {'picks': [], 'detail': {}},
        'S6 synthetic': {'picks': list(tickers), 'detail': detail}}}


def frame(ts='2026-11-23T15:30:00Z', px=100., fx=1300., tickers=('A', 'B')):
    prices = {t: px for t in tickers} | {'VOO': 600., 'SGOV': 100.}
    return {'ts': ts, 'today': ts[:10], 'signals_asof': ts, 'prices_asof': ts,
            'dividends_asof': ts, 'hedge_asof': ts, 'fx_asof': ts, 'fx_ref': ts,
            'fx': fx, 'market_open_today': True, 'snapshot': snapshot(tickers),
            'prices': prices, 'closes': {t: [v] * 253 for t, v in prices.items()},
            'dividends': {}, 'hedge_allowed': []}


def doc(frames):
    return {'version': 1, 'evidence': 'synthetic', 'engine_digest': replay.engine_digest(), 'frames': frames}


def sessions():
    frames = [frame(), frame('2026-11-23T16:00:00Z')]
    f = frame('2026-11-24T15:30:00Z', px=105, fx=1500)
    f['dividends'] = {'A': [['2026-11-24', 1.]], 'VOO': [['2026-11-24', 2.]]}
    frames += [f, copy.deepcopy(f)]
    frames[-1]['ts'] = '2026-11-24T16:00:00Z'
    f = frame('2026-12-07T15:30:00Z', px=90, fx=1400)
    frames.append(f)
    f = frame('2026-12-08T15:30:00Z', px=92, fx=None)
    f['snapshot']['rules']['S2 synthetic']['detail']['A']['roic'] = 2.
    frames.append(f)
    f = copy.deepcopy(f)
    f['ts'], f['fx'] = '2026-12-08T16:00:00Z', 1400.
    frames.append(f)
    # Force-sell happens only in the day's full pass, which FX absence deferred.
    return frames


def test_three_accounts_match_live_wrapper(tmp_path):
    frames = sessions()
    result = replay.replay(doc(frames))
    for f in frames:
        now = replay.timestamp(f['ts'])
        inputs = paper.account_inputs(f['snapshot'], f['closes'], f['hedge_allowed'])
        for label, lname, sname, mode in paper.ACCOUNTS:
            i = inputs[mode]
            paper._run_account(tmp_path, label, lname, sname, mode, i['picks'], f['prices'], i['timing'],
                               f['today'], now, f['fx'], f['fx_ref'], None, False,
                               f['market_open_today'], i['etf'], i['notes'], f['dividends'], i['dets'])
    for label, lname, sname, mode in paper.ACCOUNTS:
        expected = json.loads((tmp_path/'paper'/sname).read_text())
        assert result['accounts'][mode]['summary'] == expected
        ledger = result['accounts'][mode]['ledger']
        assert 'A' not in ledger['positions']
        assert ledger['closed']
        assert len([d for d in ledger['dividends'] if d['ticker'] == 'A']) == 1
        assert ledger['cash'] > 0  # Sale/dividend cash stays USD, as in production.
    assert result['status'] == 'EXPERIMENTAL'
    # Partial first buys, actual paper costs and acquisition FX remain in effect.
    first = replay.replay(doc(frames[:1]))['accounts']['base']['ledger']
    buy = first['trades'][0]
    assert buy['qty'] * buy['price'] == pytest.approx(paper.START_KRW / 1300 / paper.N_MAX / 3)
    assert buy['price'] == pytest.approx(100 * (1 + paper.COST))
    assert first['cash_krw'] > 0 and 'VOO' not in first['positions']  # no invented SPY/VOO filler


@pytest.mark.parametrize('key', ['signals_asof', 'prices_asof', 'dividends_asof', 'hedge_asof', 'fx_asof'])
def test_future_inputs_rejected(key):
    f = frame()
    f[key] = '2027-01-01T00:00Z'
    with pytest.raises(ValueError): replay.replay(doc([f]))


def test_revision_timezone_order_and_empty_rejected():
    f = frame()
    bad = doc([f]); bad['engine_digest'] = 'other-code'
    with pytest.raises(ValueError): replay.replay(bad)
    with pytest.raises(ValueError): replay.replay(doc([f, f]))
    with pytest.raises(ValueError): replay.replay(doc([]))
    f['ts'] = '2026-11-23T15:30:00'
    with pytest.raises(ValueError): replay.replay(doc([f]))


def test_future_dividend_and_invalid_price_rejected():
    f = frame(); f['dividends'] = {'A': [['2027-01-01', 1.]]}
    with pytest.raises(ValueError): replay.replay(doc([f]))
    f = frame(); f['prices']['A'] = float('nan')
    with pytest.raises(ValueError): replay.replay(doc([f]))


def test_outside_hours_and_missing_fx_never_create_fill():
    f = frame('2026-11-23T14:00:00Z')
    r = replay.replay(doc([f]))
    assert all(not a['ledger']['trades'] for a in r['accounts'].values())
    f = frame(fx=None)
    assert replay.replay(doc([f]))['accounts'] == {}


def test_missing_quote_stays_stale_and_frozen_fx():
    first, second = frame(), frame('2026-11-24T15:30:00Z', fx=1800.)
    del second['prices']['A']
    r = replay.replay(doc([first, second]))['accounts']['base']
    assert 'A' in r['summary']['stale_prices']
    p = next(p for p in r['summary']['positions'] if p['ticker'] == 'A')
    assert p['value_krw'] == pytest.approx(p['qty'] * 100 * 1300)
    assert r['ledger']['position_history']['A'][-1]['ts'].startswith('2026-11-23')


def test_capture_is_compressed_idempotent_and_does_not_change_inputs(tmp_path):
    f = frame(); original = copy.deepcopy(f)
    args = (tmp_path, f['snapshot'], f['prices'], f['closes'], f['dividends'], [],
            replay.timestamp(f['ts']), f['today'], f['fx'], f['fx_ref'], True)
    path = replay.capture_session(*args)
    assert replay.capture_session(*args) == path
    with gzip.open(path, 'rt') as stream: assert len(stream.readlines()) == 2
    assert f == original
    assert not list((tmp_path/'paper').glob('ledger*.json'))
    recorded = replay.load_document(path)
    assert recorded['evidence'] == 'recorded'
    assert replay.replay(recorded)['accounts']['base']['ledger']['trades']


def test_capture_truncation_preserves_live_gates(tmp_path):
    f = frame()
    f['closes'] = {t: [v*.9]*800 + [v]*253 for t,v in f['prices'].items()}
    before = paper.account_inputs(f['snapshot'], f['closes'])
    path = replay.capture_session(tmp_path, f['snapshot'], f['prices'], f['closes'], {}, [],
                                  replay.timestamp(f['ts']), f['today'], f['fx'], None, True)
    saved = replay.load_document(path)['frames'][0]
    assert all(len(v) == 253 for v in saved['closes'].values())
    assert paper.account_inputs(saved['snapshot'], saved['closes']) == before


def test_replay_has_no_network_or_notifications(monkeypatch):
    def forbidden(*a, **kw): raise AssertionError('external side effect')
    monkeypatch.setattr(urllib.request, 'urlopen', forbidden)
    from moatradar import notify
    monkeypatch.setattr(notify, 'send', forbidden)
    monkeypatch.setattr(notify.ai, 'comment', forbidden)
    r = replay.replay(doc([frame('2026-11-23T21:30:00Z')]))
    assert r['accounts']
    assert all(not a['ledger']['trades'] for a in r['accounts'].values())


def test_buffett_maximum_and_daily_new_limits():
    tickers = tuple('T'+str(i) for i in range(15))
    frames=[]; day=date(2026,11,23)
    while len(frames) < 8:
        if day.weekday() < 5: frames.append(frame(day.isoformat()+'T15:30:00Z',tickers=tickers))
        day += timedelta(days=1)
    l = replay.replay(doc(frames))['accounts']['buffett']['ledger']
    stocks = [t for t,p in l['positions'].items() if p.get('kind') != 'etf']
    assert len(stocks) == paper.BUFFETT_MAX
    for d in {t['date'] for t in l['trades']}:
        assert paper.new_today(l,d) <= paper.MAX_NEW


def test_fx_outage_does_not_archive_valid_krw_ledger(tmp_path):
    p=tmp_path/'ledger.json'
    original=paper.new_ledger('2026-11-23',{'VOO':600},1300)
    p.write_text(json.dumps(original))
    assert paper.load_or_new(p,{'VOO':600},'2026-11-24',None)==original
    assert not list(tmp_path.glob('*archive*'))
    assert json.loads(p.read_text())==original


def test_new_purchase_has_last_verified_quote_immediately():
    r=replay.replay(doc([frame()]))['accounts']['base']['ledger']
    assert r['positions']['A']['last_price']==100
    assert r['positions']['A']['last_price_date']=='2026-11-23'


def test_capture_resume_checkpoint_and_exclusive_output(tmp_path):
    f=frame(); i=paper.account_inputs(f['snapshot'],f['closes'])['base']
    paper._run_account(tmp_path,'기본','ledger.json','summary.json','base',i['picks'],f['prices'],i['timing'],f['today'],replay.timestamp(f['ts']),f['fx'],f['fx_ref'],None,False,True,i['etf'],i['notes'],{},i['dets'])
    before=(tmp_path/'paper/ledger.json').read_bytes()
    f=frame('2026-11-24T15:30:00Z')
    path=replay.capture_session(tmp_path,f['snapshot'],f['prices'],f['closes'],{},[],replay.timestamp(f['ts']),f['today'],f['fx'],None,True)
    saved=replay.load_document(path)
    assert saved['initial_ledgers']['base']['trades']
    out=tmp_path/'result.json'
    assert replay.main([str(path),'--output',str(out)])==0
    assert (tmp_path/'paper/ledger.json').read_bytes()==before
    result=json.loads(out.read_text())
    assert result['accounts']['base']['evaluation']['days']==0
    assert not result['accounts']['base']['replayed_trades']
    with pytest.raises(FileExistsError):replay.main([str(path),'--output',str(out)])


def test_drop_count_is_per_session_day_not_per_intraday_poll():
    frames=[frame()]; day=date(2026,11,24)
    while len({f['today'] for f in frames}) < paper.DROP_SELL + 1:
        if day.weekday()<5:
            for hour in (15,16):
                f=frame(day.isoformat()+f'T{hour}:30:00Z')
                for rule in f['snapshot']['rules'].values():rule['picks']=[]
                frames.append(f)
        day+=timedelta(days=1)
    before=replay.replay(doc(frames[:-2]))['accounts']['base']['ledger']
    assert 'A' in before['positions']
    after=replay.replay(doc(frames))['accounts']['base']['ledger']
    assert 'A' not in after['positions']
    assert len([t for t in after['trades'] if t['ticker']=='A' and t['side']=='SELL'])==1
