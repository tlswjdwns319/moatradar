"""Read-only daily market chart cache. Does not write trading ledgers."""
import json
import math
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote


def parse_chart(payload, now):
    result = payload['chart']['result'][0]
    closes = result['indicators']['quote'][0]['close']
    rows = {}
    for stamp, price in zip(result.get('timestamp', []), closes):
        if not isinstance(stamp, (int, float)) or stamp > now or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
            continue
        ts = datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')
        rows[ts] = {'ts': ts, 'price': price}
    if not rows:
        raise ValueError('no valid market prices')
    return {'currency': result['meta'].get('currency'), 'first_trade_ts': result['meta'].get('firstTradeDate'), 'rows': [rows[t] for t in sorted(rows)]}


def update(root):
    dest = root / 'data/paper/market_history.json'
    old = json.loads(dest.read_text()) if dest.exists() else {'version': 1, 'symbols': {}}
    symbols = {'VOO'}
    for name in ('summary.json', 'summary_buffett.json', 'summary_timing.json'):
        path = root / 'data/paper' / name
        if path.exists():
            symbols.update(p['ticker'] for p in json.loads(path.read_text()).get('positions', []) if p.get('ticker'))
    now = time.time()
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    data = dict(old.get('symbols', {}))
    for ticker in sorted(symbols):
        cached = data.get(ticker, {})
        if cached.get('fetched_date') == today:
            continue
        try:
            url = 'https://query1.finance.yahoo.com/v8/finance/chart/' + quote(ticker, safe='') + '?range=5y&interval=1d'
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 MoatRadar charts'}), timeout=25) as response:
                parsed = parse_chart(json.load(response), now)
            if parsed['currency'] != 'USD':
                raise ValueError('unsupported quote currency')
            data[ticker] = {**parsed, 'fetched_date': today}
            print(ticker, len(parsed['rows']), parsed['rows'][0]['ts'], parsed['rows'][-1]['ts'])
        except Exception as exc:
            print('::warning::market history unavailable for', ticker, type(exc).__name__)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({'version': 1, 'source': 'Yahoo Finance daily close, split adjusted, dividends excluded', 'symbols': data}, separators=(',', ':')) + '\n')


if __name__ == '__main__':
    import sys
    update(Path(sys.argv[1] if len(sys.argv) > 1 else '.'))
