import io
import zipfile
import urllib.error

import pytest

from moatradar.aiinvest import dart


def _zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", "<result><list><corp_code>00126380</corp_code><stock_code>005930</stock_code></list></result>")
    return buf.getvalue()


def test_corp_codes_retries_transient_timeout(monkeypatch):
    calls, waits = [], []

    def fake(path, params, timeout=40):
        calls.append(path)
        if len(calls) < 3:
            raise urllib.error.URLError("timed out")
        return _zip()

    monkeypatch.setattr(dart, "_get", fake)
    assert dart.corp_codes(sleep=waits.append) == {"005930": "00126380"}
    assert len(calls) == 3 and len(waits) == 2


def test_corp_codes_still_fails_after_three_attempts(monkeypatch):
    calls = []

    def fake(path, params, timeout=40):
        calls.append(path)
        raise TimeoutError("timed out")

    monkeypatch.setattr(dart, "_get", fake)
    with pytest.raises(TimeoutError):
        dart.corp_codes(sleep=lambda s: None)
    assert len(calls) == 3
