import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('stock_profiles', Path(__file__).parents[1] / '.github/scripts/update-stock-profiles.py')
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)
NOW = 1_800_000_000


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def setup(root, base=(), timing=(), buffett=(), waiting=()):
    for name, stocks in zip(P.SUMMARY_FILES, (base, timing, buffett)):
        save(root / 'data/paper' / name, {'positions': [{'ticker': t} for t in stocks],
            'waiting': [{'ticker': t} for t in waiting],
            'recent_trades': [{'ticker': 'SOLD', 'side': 'SELL'}]})
    seed = {'VOO': {'name': 'VOO', 'kind': 'ETF', 'lead': '미국 대형주 ETF', 'items': [],
                    'sources': [], 'checked_at': '2026-11-25', 'status': 'ready', 'method': 'curated'}}
    save(root / 'data/reference/stock_profiles.json', {'version': 1, 'symbols': seed})
    return seed


def getter(calls, mismatched=False, ambiguous=False):
    def get(url):
        calls.append(url)
        if '/files/' in url:
            return {'0': {'ticker': 'MSFT', 'cik_str': 789019, 'title': 'Microsoft Corp'}}
        if '/submissions/' in url:
            return {'cik': 1 if mismatched else 789019, 'tickers': ['MSFT'], 'name': 'MICROSOFT CORP',
                    'sic': '7372', 'sicDescription': 'Services-Prepackaged Software', 'entityType': 'operating'}
        row = {'item': {'value': 'http://www.wikidata.org/entity/Q2283'},
               'label': {'value': '마이크로소프트'}, 'description': {'value': '미국의 소프트웨어 기업'}}
        rows = [row, dict(row, item={'value': 'http://www.wikidata.org/entity/Q999'})] if ambiguous else [row]
        return {'results': {'bindings': rows}}
    return get


def test_new_ticker_is_collected_once_and_reused(tmp_path):
    setup(tmp_path, base=['MSFT'])
    calls = []
    a = P.update(tmp_path, getter(calls), NOW)
    p = a['symbols']['MSFT']
    assert p['status'] == 'ready' and p['name'] == '마이크로소프트'
    assert p['method'] == 'sec+wikidata' and '소프트웨어' in p['items'][0][1]
    assert len(calls) == 3 and 'P5531' in __import__('urllib.parse', fromlist=['unquote']).unquote(calls[-1])
    before = (tmp_path / 'data/paper/company_profiles.json').read_bytes()
    assert P.update(tmp_path, getter(calls), NOW + 60) == a
    assert len(calls) == 3
    assert (tmp_path / 'data/paper/company_profiles.json').read_bytes() == before


def test_prune_only_after_sold_and_absent_from_all_waiting(tmp_path):
    setup(tmp_path, base=['MSFT'], timing=['MSFT'])
    P.update(tmp_path, getter([]), NOW)
    setup(tmp_path, waiting=['MSFT'])
    assert 'MSFT' in P.update(tmp_path, getter([]), NOW + 60)['symbols']
    setup(tmp_path)
    d = P.update(tmp_path, getter([]), NOW + 120)
    assert set(d['symbols']) == {'VOO'} and 'SOLD' not in d['symbols']


def test_incomplete_account_does_not_prune(tmp_path):
    setup(tmp_path, base=['MSFT'])
    P.update(tmp_path, getter([]), NOW)
    path = tmp_path / 'data/paper/company_profiles.json'
    before = path.read_bytes()
    (tmp_path / 'data/paper/summary_timing.json').unlink()
    P.update(tmp_path, getter([]), NOW + 60)
    assert path.read_bytes() == before


def test_provider_failure_is_bounded_and_keeps_last_good(tmp_path):
    setup(tmp_path, base=['MSFT'], waiting=['NEW1', 'NEW2'])
    save(tmp_path / 'data/paper/company_profiles.json', {'version': 1, 'symbols': {
        'MSFT': {'name': 'Known', 'lead': 'Verified', 'status': 'ready', 'expires_at': NOW - 1}}})
    calls = []
    def fail(url):
        calls.append(url)
        raise OSError('offline')
    a = P.update(tmp_path, fail, NOW)
    assert len(calls) == 1
    assert a['symbols']['MSFT']['lead'] == 'Verified'
    assert a['symbols']['NEW1']['status'] == 'pending'
    P.update(tmp_path, fail, NOW + 60)
    assert len(calls) == 1


def test_wrong_issuer_cannot_create_company_description(tmp_path):
    setup(tmp_path, base=['MSFT'])
    d = P.update(tmp_path, getter([], mismatched=True), NOW)
    assert d['symbols']['MSFT']['status'] == 'pending'
    assert d['symbols']['MSFT']['name'] == 'MSFT'


def test_ambiguous_wikidata_uses_verified_sec_classification(tmp_path):
    setup(tmp_path, base=['MSFT'])
    p = P.update(tmp_path, getter([], ambiguous=True), NOW)['symbols']['MSFT']
    assert p['status'] == 'ready' and p['method'] == 'sec-industry'
    assert p['name'] == 'MICROSOFT CORP' and len(p['sources']) == 1


def test_aliases_normalized_and_malformed_index_rows_ignored(tmp_path):
    setup(tmp_path, base=['GOOGL', 'BRK.B'], waiting=['GOOG', 'BRK-B'])
    assert P.active_symbols(tmp_path) == {'VOO', 'GOOG', 'BRK-B'}
    idx = P.issuer_index({'a': {'ticker': 'BAD/NAME', 'cik_str': 2, 'title': 'bad'},
        'b': {'ticker': 'OK', 'cik_str': 1, 'title': 'valid'},
        'c': {'ticker': 'AMB', 'cik_str': 3, 'title': 'a'},
        'd': {'ticker': 'AMB', 'cik_str': 4, 'title': 'b'}})
    assert set(idx) == {'OK'}


def test_refresh_limit_queues_remaining_active_symbols(tmp_path):
    setup(tmp_path, waiting=[f'NEW{i}' for i in range(P.MAX_REFRESH + 3)])
    calls = []
    def empty(url):
        calls.append(url)
        return {}
    d = P.update(tmp_path, empty, NOW)
    pending = [p for t, p in d['symbols'].items() if t != 'VOO']
    assert len(pending) == P.MAX_REFRESH + 3
    assert sum('retry_after' in p for p in pending) == P.MAX_REFRESH
    assert len(calls) == P.MAX_REFRESH + 1


def test_seed_reappears_and_updates_without_requests(tmp_path):
    seed = setup(tmp_path, base=['MSFT'])
    seed['MSFT'] = dict(seed['VOO'], name='Microsoft', kind='기업')
    source = tmp_path / 'data/reference/stock_profiles.json'
    save(source, {'version': 1, 'symbols': seed})
    a = P.update(tmp_path, now=NOW, offline=True)
    seed['MSFT']['lead'] = '수정된 소개'
    save(source, {'version': 1, 'symbols': seed})
    b = P.update(tmp_path, now=NOW + 60, offline=True)
    assert a['symbols']['MSFT']['seed_revision'] != b['symbols']['MSFT']['seed_revision']
    assert b['symbols']['MSFT']['lead'] == '수정된 소개'


def test_corrupt_cache_rebuilt_without_editing_ledgers_or_summaries(tmp_path):
    setup(tmp_path, base=['MSFT'])
    ledger = tmp_path / 'data/paper/ledger.json'
    ledger.write_text('{"cash":123,"trades":[]}')
    dest = tmp_path / 'data/paper/company_profiles.json'; dest.write_text('corrupt')
    before = {p: p.read_bytes() for p in (tmp_path / 'data/paper').glob('*.json') if p != dest}
    P.update(tmp_path, getter([]), NOW)
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert json.loads(dest.read_text())['symbols']['MSFT']['status'] == 'ready'


def test_unapproved_network_source_rejected_before_request():
    with pytest.raises(ValueError):
        P.http_json('https://example.com/secret')
    with pytest.raises(ValueError):
        P.http_json('http://data.sec.gov/submissions/x')


def test_profile_ui_integration():
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('Node unavailable')
    root = Path(__file__).parents[1]
    subprocess.run([node, str(root / 'tests/stock_profiles_ui.cjs'), str(root)], check=True, timeout=15)


def test_new_etf_metadata_is_automatic_without_company_grade_or_sec_lookup(tmp_path):
    setup(tmp_path, base=['NEWETF'])
    summary = tmp_path / 'data/paper/summary.json'
    d = json.loads(summary.read_text()); d['positions'][0]['kind'] = 'etf'; save(summary, d)
    calls = []
    def get(url):
        calls.append(url)
        return {'chart': {'result': [{'meta': {'symbol': 'NEWETF', 'instrumentType': 'ETF',
            'longName': 'Example Index ETF', 'currency': 'USD', 'exchangeName': 'NMS'}}]}}
    p = P.update(tmp_path, get, NOW)['symbols']['NEWETF']
    assert p['name'] == 'Example Index ETF' and p['kind'] == 'ETF' and p['status'] == 'ready'
    assert len(calls) == 1 and 'query1.finance.yahoo.com' in calls[0]
    assert 'grade' not in p and 'grades' not in p


def test_equity_cannot_be_mislabeled_as_a_new_etf():
    def get(url):
        return {'chart': {'result': [{'meta': {'symbol': 'ABC', 'instrumentType': 'EQUITY', 'longName': 'Company'}}]}}
    with pytest.raises(ValueError):
        P.collect_fund('ABC', get, NOW)


def test_sec_contact_header_is_not_sent_to_other_providers(monkeypatch):
    monkeypatch.setenv('SEC_USER_AGENT', 'Research research@example.com')
    headers = []
    class Response:
        url = 'https://query1.finance.yahoo.com/example'
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return b'{}'
    class Opener:
        def open(self, req, timeout):
            headers.append(req.get_header('User-agent'))
            return Response()
    monkeypatch.setattr(P.urllib.request, 'build_opener', lambda *args: Opener())
    P.http_json('https://query1.finance.yahoo.com/example')
    assert '@' not in headers[0] and 'research@example.com' not in headers[0]


def test_missing_profile_checker_uses_active_cache_not_old_ui_list(tmp_path):
    spec = importlib.util.spec_from_file_location('missing_profiles', Path(__file__).parents[1] / '.github/scripts/missing_profiles.py')
    check = importlib.util.module_from_spec(spec); spec.loader.exec_module(check)
    setup(tmp_path, base=['MSFT'], waiting=['GOOGL'])
    save(tmp_path / 'data/paper/company_profiles.json', {'version': 1, 'symbols': {
        'MSFT': {'status': 'ready'}, 'GOOG': {'status': 'pending'}, 'SOLD': {'status': 'pending'}}})
    assert check.missing(tmp_path) == ['GOOG']
