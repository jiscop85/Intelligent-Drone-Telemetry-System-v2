import csv
import json

from telemetry_store import TelemetrySample, TelemetryStore


def test_from_message_maps_nested_fields():
    s = TelemetrySample.from_message({
        "ts_ms": 5, "gps": {"lat": 1.5, "lon": 2.5}, "altitude_m": {"relative": 10, "absolute": 110},
        "battery": {"percent": 80, "voltage_v": 15.5}, "velocity_ned": {"ground_speed_mps": 4},
        "wind": {"speed_mps": 2}, "state": {"armed": True, "in_air": False},
    })
    assert (s.ts_ms, s.lat, s.lon, s.rel_alt_m, s.abs_alt_m) == (5, 1.5, 2.5, 10, 110)
    assert (s.battery_pct, s.battery_v, s.ground_speed_mps, s.wind_speed_mps) == (80, 15.5, 4, 2)
    assert s.armed is True and s.in_air is False and s.anomaly == "n/a"


def test_missing_sections_become_none():
    s = TelemetrySample.from_message({})
    assert s.lat is None and s.battery_pct is None and s.temp_c is None


def test_store_is_bounded_and_tracks_latest():
    store = TelemetryStore(maxlen=3)
    assert store.latest is None
    for i in range(5):
        store.add(TelemetrySample(ts_ms=i))
    assert len(store) == 3 and store.latest.ts_ms == 4 and store.samples[0].ts_ms == 2


def test_csv_export(tmp_path):
    store = TelemetryStore()
    store.add(TelemetrySample(ts_ms=1, lat=1.0, lon=2.0, battery_pct=90.0))
    path = tmp_path / "f.csv"
    store.to_csv(str(path))
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    assert rows[0]["ts_ms"] == "1" and rows[0]["battery_pct"] == "90.0" and "anomaly" in rows[0]


def test_geojson_export_skips_samples_without_gps(tmp_path):
    store = TelemetryStore()
    store.add(TelemetrySample(lat=52.0, lon=13.0, rel_alt_m=5.0))
    store.add(TelemetrySample())  # no fix
    store.add(TelemetrySample(lat=52.1, lon=13.1))
    path = tmp_path / "t.geojson"
    store.to_geojson(str(path))
    geo = json.load(open(path, encoding="utf-8"))
    line = geo["features"][0]
    assert line["geometry"]["type"] == "LineString"
    assert line["geometry"]["coordinates"] == [[13.0, 52.0, 5.0], [13.1, 52.1, 0.0]]
    assert line["properties"]["points"] == 2
