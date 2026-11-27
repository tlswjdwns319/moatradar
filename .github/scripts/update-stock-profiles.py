"""Active holdings/waiting profile cache. No trading, ledger edits or model API calls."""
import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlparse

SUMMARY_FILES = ('summary.json', 'summary_buffett.json', 'summary_timing.json')
TTL = 30 * 86400
RETRY = 6 * 3600
MAX_REFRESH = 8
ETF_TICKERS = {'VOO', 'SPY', 'QQQ', 'QQQM', 'SCHD', 'SCHG', 'VTI', 'VUG', 'VIG', 'SGOV', 'GLD'}
ALLOWED_HOSTS = {'www.sec.gov', 'data.sec.gov', 'query.wikidata.org', 'query1.finance.yahoo.com'}
_last_request = 0.0


def canonical(ticker):
    ticker = str(ticker).upper().replace('.', '-')
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{0,14}', ticker):
        raise ValueError('invalid ticker')
    return 'GOOG' if ticker == 'GOOGL' else ticker


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def ai_positions(root):
    path = root / 'data/ai/summary.json'
    if not path.exists():
        return []
    data = read_json(path)
    accounts = data.get('accounts', {})
    return [p for a in accounts.values() for p in a.get('positions', [])]

 
def active_symbols(root):
    """Only current positions/waiting across ALL accounts; never trade history."""
    active = {'VOO'}  # App's permanent VOO reference account.
    for name in SUMMARY_FILES:
        data = read_json(root / 'data/paper' / name)
        if not isinstance(data.get('positions'), list) or not isinstance(data.get('waiting'), list):
            raise ValueError('incomplete summary')
        for row in data['positions'] + data['waiting']:
            active.add(canonical(row['ticker']))
    active.update(canonical(p['ticker']) for p in ai_positions(root))
    return active


def active_kinds(root):
    kinds = {t: 'ETF' for t in ETF_TICKERS}
    for name in SUMMARY_FILES:
        data = read_json(root / 'data/paper' / name)
        for row in data['positions'] + data['waiting']:
            if row.get('kind') == 'etf':
                kinds[canonical(row['ticker'])] = 'ETF'
    for p in ai_positions(root):
        if p.get('instrument_type') == 'etf':
            kinds[canonical(p['ticker'])] = 'ETF'
    return kinds


def http_json(url):
    global _last_request
    if urlparse(url).scheme != 'https' or urlparse(url).hostname not in ALLOWED_HOSTS:
        raise ValueError('unapproved profile source')
    if urlparse(url).hostname in {'www.sec.gov', 'data.sec.gov'}:
        ua = os.environ.get('SEC_USER_AGENT', '').strip()
        if '@' not in ua:
            raise ValueError('SEC_USER_AGENT missing')
    else:
        ua = 'MoatRadar/1.0 (+https://github.com/tlswjdwns319/moatradar)'
    delay = .25 - (time.monotonic() - _last_request)
    if delay > 0:
        time.sleep(delay)
    _last_request = time.monotonic()
    request = urllib.request.Request(url, headers={
        'User-Agent': ua, 'Accept': 'application/json', 'Accept-Encoding': 'identity'})
    class SourceRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            parsed = urlparse(newurl)
            if parsed.scheme != 'https' or parsed.hostname not in ALLOWED_HOSTS:
                raise ValueError('unapproved source redirect')
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(SourceRedirect())
    with opener.open(request, timeout=12) as response:
        # A redirect is not permission to request an arbitrary source.
        if urlparse(response.url).hostname not in ALLOWED_HOSTS:
            raise ValueError('unapproved source redirect')
        raw = response.read(6_000_001)
    if len(raw) > 6_000_000:
        raise ValueError('profile response too large')
    return json.loads(raw)


def issuer_index(payload):
    out, ambiguous = {}, set()
    for row in payload.values():
        try:
            ticker, cik = canonical(row['ticker']), int(row['cik_str'])
            if cik <= 0:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        if ticker in ambiguous:
            continue
        if ticker in out and out[ticker]['cik'] != cik:
            out.pop(ticker)
            ambiguous.add(ticker)
            continue
        out[ticker] = {'cik': cik, 'name': str(row['title'])}
    return out


def industry_ko(code):
    # Broad SEC SIC groups, not inferred company products or revenue sources.
    n = int(code or 0)
    groups = ((100, 999, '농림어업'), (1000, 1499, '광업'), (1500, 1799, '건설'),
              (2000, 2099, '식품 제조'), (2100, 2199, '담배 제조'), (2200, 2399, '섬유와 의류 제조'),
              (2400, 2799, '목재, 종이와 인쇄'), (2800, 2899, '화학과 의약품 제조'),
              (2900, 2999, '석유 정제'), (3000, 3499, '소재와 금속 제조'),
              (3570, 3579, '컴퓨터 장비 제조'), (3500, 3599, '산업용 기계 제조'),
              (3670, 3679, '전자 부품과 반도체'), (3600, 3699, '전기와 전자 장비'),
              (3700, 3799, '운송 장비 제조'), (3800, 3899, '정밀 기기와 의료 장비'),
              (3900, 3999, '기타 제조'), (4000, 4799, '운송과 물류'),
              (4800, 4899, '통신'), (4900, 4999, '전력, 가스와 공공서비스'),
              (5000, 5199, '도매 유통'), (5800, 5899, '외식'), (5200, 5999, '소매 유통'),
              (6000, 6199, '은행과 금융'), (6200, 6299, '증권과 투자 서비스'),
              (6300, 6499, '보험'), (6500, 6599, '부동산'), (6700, 6799, '지주회사와 투자'),
              (7000, 7299, '숙박과 생활 서비스'), (7370, 7379, '소프트웨어와 정보기술 서비스'),
              (7300, 7399, '기업 지원 서비스'), (7500, 7999, '여가와 기타 서비스'),
              (8000, 8099, '의료 서비스'), (8100, 8999, '전문 서비스'))
    return next((label for low, high, label in groups if low <= n <= high), None)


def wikidata_company(cik, getter):
    # CIK identity match, never a fuzzy company-name search.
    query = '''PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX schema: <http://schema.org/>
SELECT ?item ?label ?description WHERE {
 VALUES ?cik { "%010d" "%d" }
 ?item wdt:P5531 ?cik .
 OPTIONAL { ?item rdfs:label ?label . FILTER(LANG(?label)="ko") }
 OPTIONAL { ?item schema:description ?description . FILTER(LANG(?description)="ko") }
} LIMIT 3''' % (cik, cik)
    data = getter('https://query.wikidata.org/sparql?' + urlencode({'query': query, 'format': 'json'}))
    rows = data.get('results', {}).get('bindings', [])
    ids = {r.get('item', {}).get('value') for r in rows}
    if len(ids) != 1 or not re.fullmatch(r'https?://www.wikidata.org/entity/Q\d+', next(iter(ids), '') or ''):
        return None
    row = rows[0]
    label = row.get('label', {}).get('value', '')
    description = row.get('description', {}).get('value', '')
    return {'name': label[:150], 'lead': description[:400],
            'url': 'https://www.wikidata.org/wiki/' + row['item']['value'].rsplit('/', 1)[-1]}


def collect_profile(ticker, issuer, getter, now):
    cik = issuer['cik']
    source = f'https://data.sec.gov/submissions/CIK{cik:010d}.json'
    data = getter(source)
    if int(data.get('cik', -1)) != cik or ticker not in {canonical(t) for t in data.get('tickers', [])}:
        raise ValueError('issuer identity mismatch')
    name = str(data.get('name') or issuer['name'])[:150]
    # New ETFs need fund-specific evidence, not an issuer's company SIC description.
    if ticker in ETF_TICKERS or data.get('entityType') == 'investment':
        raise ValueError('fund-specific profile required')
    sector = industry_ko(data.get('sic'))
    raw_sector = str(data.get('sicDescription') or '')[:200]
    if not sector and not raw_sector:
        raise ValueError('business classification unavailable')
    lead = (sector + ' 분야의 기업.') if sector else 'SEC 공시에 등록된 기업.'
    profile = {'name': name, 'kind': '기업', 'lead': lead,
               'items': [['사업 분야', sector or raw_sector], ['공시 업종', raw_sector or sector],
                         ['등록 기업명', name]],
               'sources': [{'label': 'SEC 기업 공시', 'url': source}],
               'checked_at': datetime.fromtimestamp(now, timezone.utc).date().isoformat(),
               'expires_at': now + TTL, 'status': 'ready', 'method': 'sec-industry'}
    try:
        ko = wikidata_company(cik, getter)
        if ko and (ko['name'] or ko['lead']):
            profile['name'] = ko['name'] or name
            profile['lead'] = ko['lead'] or lead
            profile['sources'].append({'label': 'Wikidata', 'url': ko['url']})
            profile['method'] = 'sec+wikidata'
    except Exception:
        # An unavailable translation service must not discard verified SEC identity/industry.
        pass
    return profile


def collect_korean(ticker, getter, now, kind):
    from urllib.parse import quote
    symbol = ticker[:-3] + '.' + ticker[-2:]
    url = 'https://query1.finance.yahoo.com/v8/finance/chart/' + quote(symbol, safe='') + '?range=1d&interval=1d'
    meta = getter(url)['chart']['result'][0]['meta']
    if canonical(meta['symbol']) != ticker:
        raise ValueError('issuer identity mismatch')
    name = meta.get('longName') or meta.get('shortName')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('name unavailable')
    return {'name': name[:150], 'kind': kind, 'lead': '기업 사업 설명은 추가 확인 중.' if kind != 'ETF' else '상품 투자 대상은 추가 확인 중.',
            'items': [['상장 종목명', name[:150]], ['거래시장', str(meta.get('fullExchangeName') or meta.get('exchangeName') or '')[:100]]],
            'sources': [{'label': 'Yahoo Finance 상장 정보', 'url': url}],
            'checked_at': datetime.fromtimestamp(now, timezone.utc).date().isoformat(),
            'expires_at': now + RETRY, 'status': 'ready', 'method': 'kr-metadata'}


def collect_fund(ticker, getter, now):
    from urllib.parse import quote
    source = 'https://query1.finance.yahoo.com/v8/finance/chart/' + quote(ticker, safe='') + '?range=1d&interval=1d'
    data = getter(source)['chart']['result'][0]['meta']
    if canonical(data['symbol']) != ticker or data.get('instrumentType') != 'ETF':
        raise ValueError('fund identity mismatch')
    name = data.get('longName') or data.get('shortName')
    if not isinstance(name, str) or not name.strip():
        raise ValueError('fund name unavailable')
    return {'name': name[:150], 'kind': 'ETF',
            'lead': '거래소에서 주식처럼 매매되는 상장지수펀드.',
            'items': [['상품명', name[:200]],
                      ['상장시장', str(data.get('fullExchangeName') or data.get('exchangeName') or '자료 없음')[:100]],
                      ['거래통화', str(data.get('currency') or '자료 없음')[:20]]],
            'sources': [{'label': 'Yahoo Finance 상품 정보', 'url': source}],
            'checked_at': datetime.fromtimestamp(now, timezone.utc).date().isoformat(),
            'expires_at': now + TTL, 'status': 'ready', 'method': 'fund-metadata'}


def update(root, getter=http_json, now=None, offline=False):
    now = time.time() if now is None else now
    dest = root / 'data/paper/company_profiles.json'
    try:
        old = read_json(dest) if dest.exists() else {'version': 1, 'symbols': {}}
        if old.get('version') != 1 or not isinstance(old.get('symbols'), dict):
            raise ValueError('invalid profile cache')
    except (ValueError, OSError):
        old = {'version': 1, 'symbols': {}}
    try:
        active = active_symbols(root)
        kinds = active_kinds(root)
    except Exception as exc:
        print('::warning::profile refresh deferred: incomplete account summaries', type(exc).__name__)
        return old  # Do not prune using an incomplete view of the accounts.
    seed = read_json(root / 'data/reference/stock_profiles.json')['symbols']
    symbols, index, calls = {}, None, 0
    for ticker in sorted(active):
        cached = old.get('symbols', {}).get(ticker, {})
        if ticker in seed:
            entry = dict(seed[ticker])
            entry['seed_revision'] = hashlib.sha256(json.dumps(seed[ticker], sort_keys=True).encode()).hexdigest()[:12]
            symbols[ticker] = entry
            continue
        if cached.get('retry_after', 0) > now or cached.get('expires_at', 0) > now:
            symbols[ticker] = cached
            continue
        entry = dict(cached) if cached else {'name': ticker, 'kind': kinds.get(ticker, '기업'),
            'lead': '종목 정보 확인 중', 'items': [], 'sources': [], 'status': 'pending'}
        if not offline and calls < MAX_REFRESH:
            calls += 1
            try:
                if ticker.endswith(('-KS', '-KQ')):
                    entry = collect_korean(ticker, getter, now, kinds.get(ticker, '기업'))
                elif kinds.get(ticker) == 'ETF':
                    entry = collect_fund(ticker, getter, now)
                else:
                    if index is None:
                        index = False  # One bulk attempt per run.
                        index = issuer_index(getter('https://www.sec.gov/files/company_tickers.json'))
                    if index is False:
                        raise ValueError('issuer index unavailable')
                    if ticker not in index:
                        entry = collect_fund(ticker, getter, now)  # Detect a new ETF only with an exact symbol/type match.
                    else:
                        entry = collect_profile(ticker, index[ticker], getter, now)
            except Exception as exc:
                # Keep last good profile; retry a transient failure only after six hours.
                entry['retry_after'] = now + RETRY
                print('::warning::profile unavailable', ticker, type(exc).__name__)
        symbols[ticker] = entry
    result = {'version': 1, 'symbols': symbols}
    previous = {k: v for k, v in old.items() if k != 'updated'}
    if result == previous:
        return old
    result['updated'] = datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z')
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    temp.replace(dest)
    print('Active profiles:', len(symbols), 'refresh attempts:', calls)
    return result


if __name__ == '__main__':
    import sys
    update(Path(sys.argv[1] if len(sys.argv) > 1 else '.'), offline='--offline' in sys.argv)
