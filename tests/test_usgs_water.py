"""Parsing for the USGS Water Data APIs (OGC API - Features v1)."""
from app.services import usgs_water


def _f(**props):
    return {"type": "Feature", "properties": props, "geometry": None}


def test_location_id_prefix():
    assert usgs_water.location_id("08114000") == "USGS-08114000"
    assert usgs_water.location_id("USGS-08114000") == "USGS-08114000"


def test_parse_daily_sorts_drops_bad_values_and_flags_provisional():
    feats = [
        _f(time_series_id="a", time="2026-12-02", value="664", approval_status="Provisional"),
        _f(time_series_id="a", time="2026-11-30", value="776", approval_status="Approved"),
        _f(time_series_id="a", time="2026-12-01", value="Ice", approval_status="Provisional"),
        _f(time_series_id="a", time="2026-12-03", value=None, approval_status="Provisional"),
        _f(time_series_id="a", time="2026-12-04", value="-999999", approval_status="Provisional"),
    ]
    out = usgs_water.parse_daily(feats)
    assert [v["date"] for v in out] == ["2026-11-30", "2026-12-02"]
    assert out[0] == {"date": "2026-11-30", "discharge_cfs": 776.0, "provisional": False}
    assert out[1]["provisional"] is True


def test_parse_daily_keeps_longest_series():
    feats = [_f(time_series_id="short", time="2026-12-01", value="1", approval_status="Approved")]
    feats += [_f(time_series_id="long", time=f"2026-11-{d:02d}", value="5", approval_status="Approved") for d in (1, 2, 3)]
    out = usgs_water.parse_daily(feats)
    assert len(out) == 3 and all(v["discharge_cfs"] == 5.0 for v in out)


def test_parse_daily_empty():
    assert usgs_water.parse_daily([]) == []


def test_parse_latest_drops_stale_and_bad_readings():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)
    feats = [
        _f(parameter_code="00060", time="2026-12-05T19:30:00+00:00", value="124"),
        _f(parameter_code="00065", time="2026-12-05T19:30:00Z", value="6.56"),
        _f(parameter_code="00010", time="2017-07-11T21:30:00+00:00", value="32.5"),  # retired sensor
        _f(parameter_code="00095", time="2026-12-05T19:30:00+00:00", value="Eqp"),
        _f(parameter_code="00400", value="7.1"),  # no timestamp
    ]
    assert usgs_water.parse_latest(feats, now=now) == {"00060": 124.0, "00065": 6.56}


def test_api_key_header(monkeypatch):
    monkeypatch.delenv("USGS_API_KEY", raising=False)
    assert usgs_water.headers() == {}
    monkeypatch.setenv("USGS_API_KEY", "test-key")
    assert usgs_water.headers() == {"X-Api-Key": "test-key"}
