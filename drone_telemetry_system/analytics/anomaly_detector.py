#!/usr/bin/env python3
"""Anomaly Detection for Drone Telemetry
Train on known-good flight data and score live samples.

Two layers:
  * an operating envelope (per-feature min/max of the training data + margin) - catches values far
    outside anything seen in training, which IsolationForest alone cannot flag (axis-parallel splits
    treat an out-of-range value like the nearest extreme);
  * an IsolationForest - catches unusual *combinations* of in-range values.
"""

from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

FEATURES = ["rel_alt_m", "battery_pct", "ground_speed_mps", "temp_c", "wind_speed_mps"]
ENVELOPE_MARGIN = 0.25  # fraction of the training span allowed beyond min/max


def _missing(v) -> bool:
    return v is None or (isinstance(v, float) and np.isnan(v))


class AnomalyDetector:
    def __init__(self, model_path: str = "data/models/anomaly.joblib"):
        self.model_path = Path(model_path)
        self.model = None
        self.envelope = None  # {feature: [lo, hi]}
        if self.model_path.exists():
            data = joblib.load(self.model_path)
            if isinstance(data, dict):
                self.model, self.envelope = data["model"], data.get("envelope")
            else:  # legacy file: a bare IsolationForest
                self.model = data

    def train_from_csv(self, csv_path: str, contamination: float = 0.02):
        """Train model from CSV file of known-good flights"""
        df = pd.read_csv(csv_path)
        missing = [c for c in FEATURES if c not in df.columns]
        if missing:
            raise ValueError(f"CSV is missing required columns: {missing}")
        if not 0 < contamination < 0.5:
            raise ValueError("contamination must be in (0, 0.5)")
        X = df[FEATURES].replace([np.inf, -np.inf], np.nan).dropna()
        if len(X) < 50:
            raise ValueError(f"Need at least 50 clean rows to train, got {len(X)}")
        model = IsolationForest(
            n_estimators=300,
            contamination=contamination,
            random_state=42
        )
        model.fit(X.to_numpy())
        envelope = {}
        for name in FEATURES:
            lo, hi = float(X[name].min()), float(X[name].max())
            margin = max(ENVELOPE_MARGIN * (hi - lo), 0.05 * max(abs(lo), abs(hi), 1.0))
            envelope[name] = [lo - margin, hi + margin]
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"model": model, "envelope": envelope, "version": 2}, self.model_path)
        self.model, self.envelope = model, envelope

    def _outside_envelope(self, values) -> bool:
        if not self.envelope:
            return False
        return any(not (lo <= v <= hi) for v, (lo, hi) in zip(values, (self.envelope[f] for f in FEATURES)))

    def score(self, sample: dict) -> str:
        """Score a telemetry sample for anomalies"""
        values = [sample.get(k) for k in FEATURES]
        if any(_missing(v) for v in values):
            return "insufficient data"

        if self.model is None:
            # Fallback heuristics if no model trained
            if sample.get("battery_pct", 100) < 15:
                return "warning: low battery"
            if abs(sample.get("ground_speed_mps", 0) or 0) > 40:
                return "warning: high speed"
            return "normal"

        if self._outside_envelope(values):
            return "anomaly"
        pred = self.model.predict(np.array(values, dtype=float).reshape(1, -1))[0]
        return "anomaly" if pred == -1 else "normal"

    def score_many(self, samples: list) -> list:
        """Vectorised scoring for offline analysis; returns the same labels as score()."""
        if self.model is None:
            return [self.score(s) for s in samples]
        out = ["insufficient data"] * len(samples)
        rows, idx = [], []
        for i, sample in enumerate(samples):
            values = [sample.get(k) for k in FEATURES]
            if any(_missing(v) for v in values):
                continue
            rows.append(values)
            idx.append(i)
        if rows:
            arr = np.array(rows, dtype=float)
            preds = self.model.predict(arr) == -1
            if self.envelope:
                lo = np.array([self.envelope[f][0] for f in FEATURES])
                hi = np.array([self.envelope[f][1] for f in FEATURES])
                preds |= ((arr < lo) | (arr > hi)).any(axis=1)
            for i, is_anomaly in zip(idx, preds):
                out[i] = "anomaly" if is_anomaly else "normal"
        return out
