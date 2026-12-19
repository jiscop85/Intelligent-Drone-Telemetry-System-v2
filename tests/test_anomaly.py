import numpy as np
import pytest
import simulator as sim
import train_model
from anomaly_detector import AnomalyDetector


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    d = tmp_path_factory.mktemp("model")
    csv_path = d / "train.csv"
    sim.write_training_csv(str(csv_path), duration_s=300, flights=3, rate_hz=10, seed=10)
    det = AnomalyDetector(model_path=str(d / "models" / "anomaly.joblib"))  # dir does not exist yet
    det.train_from_csv(str(csv_path))
    return det


def labelled(seed, anomaly_rate):
    s = sim.FlightSimulator(seed=seed, anomaly_rate=anomaly_rate)
    samples, truth = [], []
    for _ in range(3000):
        msg = s.step()
        samples.append(sim.flatten_features(msg))
        truth.append(s.last_was_anomaly)
    return samples, np.array(truth)


def test_detects_injected_faults_with_few_false_alarms(trained):
    samples, truth = labelled(seed=999, anomaly_rate=0.05)
    pred = np.array([p == "anomaly" for p in trained.score_many(samples)])
    recall = (pred & truth).sum() / truth.sum()
    false_alarm_rate = (pred & ~truth).sum() / (~truth).sum()
    assert recall >= 0.9, recall
    assert false_alarm_rate <= 0.06, false_alarm_rate


def test_nominal_flight_is_mostly_normal(trained):
    samples, _ = labelled(seed=555, anomaly_rate=0.0)
    labels = trained.score_many(samples)
    assert labels.count("anomaly") / len(labels) <= 0.06


def test_single_and_batch_scoring_agree(trained):
    samples, _ = labelled(seed=1, anomaly_rate=0.3)
    subset = samples[:20]
    assert [trained.score(s) for s in subset] == trained.score_many(subset)


def test_model_is_persisted_and_reloaded(trained):
    reloaded = AnomalyDetector(model_path=str(trained.model_path))
    assert reloaded.model is not None
    fault = {"rel_alt_m": 50, "battery_pct": 95, "ground_speed_mps": 8, "temp_c": 90, "wind_speed_mps": 3}
    assert reloaded.score(fault) == trained.score(fault) == "anomaly"


def test_insufficient_data_when_a_feature_is_missing_or_nan(trained):
    base = {"rel_alt_m": 50, "battery_pct": 95, "ground_speed_mps": 8, "temp_c": 30, "wind_speed_mps": 3}
    assert trained.score({**base, "temp_c": None}) == "insufficient data"
    assert trained.score({**base, "temp_c": float("nan")}) == "insufficient data"
    assert trained.score_many([{**base, "temp_c": None}, base])[0] == "insufficient data"


def test_heuristic_fallback_without_model(tmp_path):
    det = AnomalyDetector(model_path=str(tmp_path / "none.joblib"))
    base = {"rel_alt_m": 50, "battery_pct": 95, "ground_speed_mps": 8, "temp_c": 30, "wind_speed_mps": 3}
    assert det.model is None and det.score(base) == "normal"
    assert det.score({**base, "battery_pct": 10}) == "warning: low battery"
    assert det.score({**base, "ground_speed_mps": -45}) == "warning: high speed"


def test_training_validates_input(tmp_path):
    det = AnomalyDetector(model_path=str(tmp_path / "m.joblib"))
    bad = tmp_path / "bad.csv"
    bad.write_text("rel_alt_m,battery_pct\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required columns"):
        det.train_from_csv(str(bad))
    short = tmp_path / "short.csv"
    sim.write_training_csv(str(short), duration_s=2, flights=1, rate_hz=10, seed=1)  # 20 rows
    with pytest.raises(ValueError, match="at least 50"):
        det.train_from_csv(str(short))
    with pytest.raises(ValueError, match="contamination"):
        det.train_from_csv(str(short), contamination=0.9)


def test_train_model_cli_function(tmp_path):
    csv_path = tmp_path / "t.csv"
    sim.write_training_csv(str(csv_path), duration_s=30, flights=1, rate_hz=10, seed=2)
    out = tmp_path / "deep" / "dir" / "m.joblib"
    train_model.train_model(str(csv_path), str(out))
    assert out.exists()
    with pytest.raises(FileNotFoundError):
        train_model.train_model(str(tmp_path / "missing.csv"), str(out))


def test_legacy_bare_isolation_forest_file_still_loads(tmp_path):
    import joblib
    from sklearn.ensemble import IsolationForest

    rng = np.random.default_rng(0)
    path = tmp_path / "legacy.joblib"
    joblib.dump(IsolationForest(random_state=0).fit(rng.normal(size=(200, 5))), path)
    det = AnomalyDetector(model_path=str(path))
    assert det.model is not None and det.envelope is None
    assert det.score({"rel_alt_m": 0, "battery_pct": 0, "ground_speed_mps": 0, "temp_c": 0, "wind_speed_mps": 0}) in (
        "normal", "anomaly")
