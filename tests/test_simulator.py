import csv
import math

import simulator as sim
from telemetry_store import TelemetrySample


def run(n_s=30, **kw):
    return list(sim.FlightSimulator(**kw).stream(n_s))


def test_deterministic_for_same_seed_and_different_otherwise():
    assert run(5, seed=1) == run(5, seed=1)
    assert run(5, seed=1) != run(5, seed=2)


def test_payload_schema_roundtrips_into_sample():
    msg = run(1)[0]
    for key in ("ts_ms", "flight_id", "gps", "altitude_m", "battery", "imu", "velocity_ned", "wind", "state"):
        assert key in msg
    s = TelemetrySample.from_message(msg)
    assert s.lat is not None and s.battery_pct is not None and s.ground_speed_mps is not None
    assert s.armed is True and s.temp_c is not None and s.wind_speed_mps is not None


def test_timestamps_follow_rate():
    msgs = run(2, rate_hz=10)
    assert {b["ts_ms"] - a["ts_ms"] for a, b in zip(msgs, msgs[1:])} == {100}


def test_climbs_to_cruise_and_holds_speed():
    msgs = run(40, cruise_alt_m=50, cruise_speed_mps=8)
    late = msgs[-100:]
    assert all(abs(m["altitude_m"]["relative"] - 50) < 0.5 for m in late)
    assert all(abs(m["velocity_ned"]["ground_speed_mps"] - 8) < 0.5 for m in late)


def test_battery_never_increases_without_faults():
    pct = [m["battery"]["percent"] for m in run(60)]
    assert all(b <= a for a, b in zip(pct, pct[1:])) and pct[0] == 100.0


def test_flies_a_circle_of_the_configured_radius():
    radius = 60.0
    msgs = run(30, radius_m=radius, lat0=52.52, lon0=13.405)
    for m in msgs[::25]:
        north = (m["gps"]["lat"] - 52.52) * sim.M_PER_DEG_LAT
        east = (m["gps"]["lon"] - 13.405) * sim.M_PER_DEG_LAT * math.cos(math.radians(52.52))
        # circle centre is `radius` metres east of home
        assert abs(math.hypot(north, east - radius) - radius) < 0.5


def test_anomaly_injection_rate_and_flag():
    s = sim.FlightSimulator(anomaly_rate=0.05, seed=3)
    flagged = sum(1 for _ in range(5000) if (s.step(), s.last_was_anomaly)[1])
    assert 0.03 < flagged / 5000 < 0.07
    clean = sim.FlightSimulator(anomaly_rate=0.0)
    assert not any((clean.step(), clean.last_was_anomaly)[1] for _ in range(500))


def test_training_csv(tmp_path):
    out = tmp_path / "nested" / "train.csv"
    assert sim.main(["--csv", str(out), "--duration", "20", "--flights", "2", "--rate", "5"]) == 0
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert len(rows) == 2 * 100 and set(sim.FEATURES) <= set(rows[0])
    assert {r["flight_id"] for r in rows} == {"train_000", "train_001"}
