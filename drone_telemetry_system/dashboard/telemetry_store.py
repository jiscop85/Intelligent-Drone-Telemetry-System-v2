"""Telemetry sample model and in-memory store (no Qt dependency, fully testable)."""
import csv
import json
from collections import deque
from dataclasses import asdict, dataclass, fields
from typing import Any, Deque, Dict, Optional


@dataclass
class TelemetrySample:
    ts_ms: int = 0
    flight_id: str = "flight_001"
    lat: Optional[float] = None
    lon: Optional[float] = None
    abs_alt_m: Optional[float] = None
    rel_alt_m: Optional[float] = None
    battery_v: Optional[float] = None
    battery_pct: Optional[float] = None
    ax: Optional[float] = None
    ay: Optional[float] = None
    az: Optional[float] = None
    gx: Optional[float] = None
    gy: Optional[float] = None
    gz: Optional[float] = None
    temp_c: Optional[float] = None
    vn: Optional[float] = None
    ve: Optional[float] = None
    vd: Optional[float] = None
    ground_speed_mps: Optional[float] = None
    wind_n: Optional[float] = None
    wind_e: Optional[float] = None
    wind_d: Optional[float] = None
    wind_speed_mps: Optional[float] = None
    armed: Optional[bool] = None
    in_air: Optional[bool] = None
    anomaly: str = "n/a"

    @classmethod
    def from_message(cls, raw: Dict[str, Any]) -> "TelemetrySample":
        """Build a sample from the nested MQTT JSON payload (see README, drone/telemetry)."""
        gps, alt = raw.get("gps") or {}, raw.get("altitude_m") or {}
        bat, imu = raw.get("battery") or {}, raw.get("imu") or {}
        vel, wind = raw.get("velocity_ned") or {}, raw.get("wind") or {}
        state = raw.get("state") or {}
        return cls(
            ts_ms=raw.get("ts_ms", 0),
            flight_id=raw.get("flight_id", "flight_001"),
            lat=gps.get("lat"), lon=gps.get("lon"),
            abs_alt_m=alt.get("absolute"), rel_alt_m=alt.get("relative"),
            battery_v=bat.get("voltage_v"), battery_pct=bat.get("percent"),
            ax=imu.get("ax"), ay=imu.get("ay"), az=imu.get("az"),
            gx=imu.get("gx"), gy=imu.get("gy"), gz=imu.get("gz"),
            temp_c=imu.get("temperature_c"),
            vn=vel.get("north_m_s"), ve=vel.get("east_m_s"), vd=vel.get("down_m_s"),
            ground_speed_mps=vel.get("ground_speed_mps"),
            wind_n=wind.get("north_m_s"), wind_e=wind.get("east_m_s"), wind_d=wind.get("down_m_s"),
            wind_speed_mps=wind.get("speed_mps"),
            armed=state.get("armed"), in_air=state.get("in_air"),
        )


class TelemetryStore:
    """Bounded ring buffer of samples with CSV / GeoJSON export."""

    def __init__(self, maxlen: int = 5000):
        self.samples: Deque[TelemetrySample] = deque(maxlen=maxlen)

    def add(self, sample: TelemetrySample) -> None:
        self.samples.append(sample)

    @property
    def latest(self) -> Optional[TelemetrySample]:
        return self.samples[-1] if self.samples else None

    def __len__(self) -> int:
        return len(self.samples)

    def to_csv(self, path: str) -> None:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=[x.name for x in fields(TelemetrySample)])
            writer.writeheader()
            for s in self.samples:
                writer.writerow(asdict(s))

    def to_geojson(self, path: str) -> None:
        """Flight track as one LineString (GeoJSON order is [lon, lat, alt])."""
        coords = [[s.lon, s.lat, s.rel_alt_m or 0.0] for s in self.samples
                  if s.lat is not None and s.lon is not None]
        feature = {
            "type": "Feature",
            "properties": {"points": len(coords),
                           "flight_id": self.samples[0].flight_id if self.samples else None},
            "geometry": {"type": "LineString", "coordinates": coords},
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "features": [feature]}, f)
