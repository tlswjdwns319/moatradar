"""Print only active tickers whose automatically maintained profile is not ready."""
import json
import sys
from pathlib import Path


def key(t):
    t = t.upper().replace('.', '-')
    return 'GOOG' if t == 'GOOGL' else t


def missing(root):
    need = set()
    for name in ('summary.json', 'summary_buffett.json', 'summary_timing.json'):
        d = json.loads((root / 'data/paper' / name).read_text(encoding='utf-8'))
        need.update(key(p['ticker']) for p in d['positions'] + d['waiting'])
    path = root / 'data/paper/company_profiles.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'symbols': {}}
    known = {key(t) for t, p in data.get('symbols', {}).items() if p.get('status') == 'ready'}
    return sorted(need - known)


if __name__ == '__main__':
    result = missing(Path(sys.argv[1] if len(sys.argv) > 1 else '.'))
    if result:
        print(' '.join(result))
