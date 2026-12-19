#!/usr/bin/env python3
"""Flight simulator: a data source for the whole system when no drone/PX4 is available.

Publishes realistic telemetry (same JSON schema as the MAVSDK collector) to MQTT, or
writes known-good training CSVs for the anomaly detector.

  python simulator/simulator.py                          # MQTT @ localhost:1883, 10 Hz
  python simulator/simulator.py --anomaly-rate 0.02      # inject faults to test detection
  python simulator/simulator.py --csv data/train.csv --duration 900 --flights 5
"""
import argparse
import csv
import json
import math
import os
import random
import sys
import time
from typing import Any, Dict, Iterator

M_PER_DEG_LAT = 111_320.0
FEATURES = ["rel_alt_m", "battery_pct", "ground_speed_mps", "temp_c", "wind_speed_mps"]
ANOMALY_KINDS = ("battery", "speed", "temp", "wind")


class FlightSimulator:
    """Deterministic (seeded) circular survey flight with sensor noise."""

    def __init__(self, flight_id: str = "sim_001", lat0: float = 52.52, lon0: float = 13.405,
                 rate_hz: float = 10.0, cruise_alt_m: float = 50.0, cruise_speed_mps: float = 8.0,
                 radius_m: float = 60.0, anomaly_rate: float = 0.0, seed: int = 42,
                 start_ms: int = 1_710_000_000_000):
        self.flight_id, self.lat0, self.lon0 = flight_id, lat0, lon0
        self.rate_hz, self.cruise_alt, self.speed, self.radius = rate_hz, cruise_alt_m, cruise_speed_mps, radius_m
        self.anomaly_rate, self.start_ms = anomaly_rate, start_ms
        self.rng = random.Random(seed)
        self.i = 0
        self.last_was_anomaly = False
        self.wind_n, self.wind_e = 3.0, -1.0  # steady wind (m/s)

    def step(self) -> Dict[str, Any]:
        """Advance one sample and return the telemetry payload."""
        t = self.i / self.rate_hz
        self.i += 1
        r = self.rng.gauss
        omega = self.speed / self.radius
        theta = omega * t
        # --- kinematics (NED frame): circle that starts at the home point
        north_m = self.radius * math.sin(theta)
        east_m = self.radius * (1 - math.cos(theta))
        vn, ve = self.speed * math.cos(theta), self.speed * math.sin(theta)
        climb = min(1.0, t / 10.0)                       # 10 s smooth climb to cruise altitude
        rel_alt = self.cruise_alt * (3 * climb**2 - 2 * climb**3)
        vd = -(self.cruise_alt * 6 * climb * (1 - climb) / 10.0) if climb < 1.0 else 0.0
        in_air = rel_alt > 0.5
        # --- energy / thermal
        battery = max(0.0, 100.0 - 0.03 * t)
        temp = 25.0 + min(20.0, 0.05 * t)
        wn, we = self.wind_n + r(0, 0.3), self.wind_e + r(0, 0.3)
        speed = math.hypot(vn, ve)

        values = {"battery": battery, "speed": speed, "temp": temp, "wind": math.hypot(wn, we)}
        self.last_was_anomaly = self.rng.random() < self.anomaly_rate
        if self.last_was_anomaly:  # clearly out-of-envelope faults
            kind = self.rng.choice(ANOMALY_KINDS)
            values[kind] = {"battery": self.rng.uniform(2, 8), "speed": self.rng.uniform(45, 60),
                            "temp": self.rng.uniform(80, 95), "wind": self.rng.uniform(25, 35)}[kind]
        battery, speed, temp = values["battery"], values["speed"], values["temp"]
        wind_speed = values["wind"]

        lat = self.lat0 + north_m / M_PER_DEG_LAT + r(0, 2e-7)
        lon = self.lon0 + east_m / (M_PER_DEG_LAT * math.cos(math.radians(self.lat0))) + r(0, 2e-7)
        return {
            "ts_ms": self.start_ms + int(t * 1000),
            "flight_id": self.flight_id,
            "gps": {"lat": round(lat, 7), "lon": round(lon, 7)},
            "altitude_m": {"relative": round(rel_alt + r(0, 0.05), 3),
                           "absolute": round(112.4 + rel_alt + r(0, 0.05), 3)},
            "battery": {"voltage_v": round(14.0 + 2.8 * battery / 100.0 + r(0, 0.01), 3),
                        "percent": round(battery, 2)},
            "imu": {"ax": round(r(0, 0.15), 3), "ay": round(r(0, 0.15), 3), "az": round(-9.81 + r(0, 0.15), 3),
                    "gx": round(r(0, 0.01), 4), "gy": round(r(0, 0.01), 4), "gz": round(omega + r(0, 0.01), 4),
                    "temperature_c": round(temp + r(0, 0.1), 2)},
            "velocity_ned": {"north_m_s": round(vn, 3), "east_m_s": round(ve, 3), "down_m_s": round(vd, 3),
                             "ground_speed_mps": round(speed + r(0, 0.05), 3)},
            "wind": {"north_m_s": round(wn, 3), "east_m_s": round(we, 3), "down_m_s": 0.0,
                     "speed_mps": round(wind_speed, 3)},
            "state": {"armed": True, "in_air": in_air},
        }

    def stream(self, duration_s: float = 0.0) -> Iterator[Dict[str, Any]]:
        """Yield samples forever (duration_s=0) or for duration_s seconds of flight time."""
        n = int(duration_s * self.rate_hz) if duration_s else None
        while n is None or self.i < n:
            yield self.step()


def flatten_features(msg: Dict[str, Any]) -> Dict[str, Any]:
    return {"rel_alt_m": msg["altitude_m"]["relative"], "battery_pct": msg["battery"]["percent"],
            "ground_speed_mps": msg["velocity_ned"]["ground_speed_mps"],
            "temp_c": msg["imu"]["temperature_c"], "wind_speed_mps": msg["wind"]["speed_mps"]}


def write_training_csv(path: str, duration_s: float, flights: int, rate_hz: float, seed: int) -> int:
    """Write nominal (anomaly-free) flights with the columns AnomalyDetector trains on."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["flight_id"] + FEATURES)
        writer.writeheader()
        for k in range(flights):
            sim = FlightSimulator(flight_id=f"train_{k:03d}", rate_hz=rate_hz, seed=seed + k,
                                  cruise_alt_m=40 + 10 * (k % 3), cruise_speed_mps=7 + (k % 3))
            for msg in sim.stream(duration_s):
                writer.writerow({"flight_id": msg["flight_id"], **flatten_features(msg)})
                rows += 1
    return rows


def publish(args: argparse.Namespace) -> None:
    import paho.mqtt.client as mqtt  # imported lazily: the generator needs no broker library

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="drone_simulator")
    client.connect(args.host, args.port, 60)
    client.loop_start()
    sim = FlightSimulator(flight_id=args.flight_id, rate_hz=args.rate, anomaly_rate=args.anomaly_rate,
                          seed=args.seed, start_ms=int(time.time() * 1000))
    print(f"Publishing to {args.host}:{args.port} topic '{args.topic}' at {args.rate} Hz (Ctrl+C to stop)")
    try:
        for msg in sim.stream(args.duration):
            client.publish(args.topic, json.dumps(msg), qos=1)
            time.sleep(1.0 / args.rate)
    except KeyboardInterrupt:
        pass
    finally:
        client.loop_stop()
        client.disconnect()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default=os.environ.get("MQTT_HOST", "localhost"))
    p.add_argument("--port", type=int, default=int(os.environ.get("MQTT_PORT", 1883)))
    p.add_argument("--topic", default="drone/telemetry")
    p.add_argument("--rate", type=float, default=10.0, help="samples per second")
    p.add_argument("--duration", type=float, default=0.0, help="flight seconds (0 = until Ctrl+C)")
    p.add_argument("--flight-id", default="sim_001")
    p.add_argument("--anomaly-rate", type=float, default=0.0, help="fraction of samples with injected faults")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--csv", help="write nominal training data to this CSV instead of publishing")
    p.add_argument("--flights", type=int, default=5, help="number of flights for --csv")
    args = p.parse_args(argv)
    if args.csv:
        n = write_training_csv(args.csv, args.duration or 900.0, args.flights, args.rate, args.seed)
        print(f"Wrote {n} rows to {args.csv}")
        return 0
    publish(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
