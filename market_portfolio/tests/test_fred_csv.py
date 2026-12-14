import io

import pytest

from pf.data import fred


def test_fred_csv_fallback(monkeypatch):
    """키가 없으면 공개 CSV 경로 — '.'은 결측, 첫 시도 실패 뒤 재시도."""
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise TimeoutError
        return io.BytesIO(b"observation_date,DGS10\n2026-12-10,4.10\n2026-12-11,.\n")

    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.setenv("PF_OFFLINE", "0")
    monkeypatch.setattr(fred.urllib.request, "urlopen", fake_urlopen)
    c = fred.get_fred()
    assert isinstance(c, fred.FredCsvClient)
    s = c.series("DGS10", "2026-12-01")
    assert len(calls) == 2 and "id=DGS10" in calls[0] and "cosd=2026-12-01" in calls[0]
    assert s.iloc[0] == 4.10 and s.isna().iloc[1]

    monkeypatch.setattr(fred.urllib.request, "urlopen", lambda req, timeout: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(fred.FredError):
        c.series("DGS10")
