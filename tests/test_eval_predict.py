"""EVAL-CS-001 stages C and D helpers on tiny synthetic frames (no artifact and no label file is read)."""
import numpy as np
import polars as pl

from seqlogad.adaptation.eval_metrics import burn_in_counts, clusters, runs, time_to_detect, view_scores
from seqlogad.adaptation.eval_predict import unit_predictions


def test_units_take_the_mean_of_scored_windows_and_alert_on_any_window():
    predictions = pl.DataFrame({"method": ["M"] * 4, "target_rank": [1, 2, 3, 4], "score": [0.2, 0.8, None, 0.1],
                                "status": ["SCORED", "SCORED", "UNKNOWN_REVIEW", "SCORED"],
                                "alert": [False, True, False, False], "target_effective_ts": [10, 20, 30, 40]})
    units = pl.DataFrame({"target_rank": [1, 2, 3, 4], "unit_id": ["a", "a", "b", "c"]})
    out = {r["unit_id"]: r for r in unit_predictions(predictions, units).iter_rows(named=True)}
    assert out["a"]["score"] == 0.5 and out["a"]["alert"] and out["a"]["first_alert_ts"] == 20
    assert out["b"]["status"] == "UNKNOWN_REVIEW" and out["b"]["score"] is None and not out["b"]["alert"]
    assert out["c"]["status"] == "SCORED" and out["c"]["first_alert_ts"] is None


def test_review_views_rank_review_units_above_or_below_every_scored_unit():
    scores, status = np.array([0.3, np.nan, 0.9]), np.array(["SCORED", "UNKNOWN_REVIEW", "SCORED"])
    kept_scores, keep = view_scores(scores, status, "EXCLUDED")
    assert keep.tolist() == [True, False, True]
    assert view_scores(scores, status, "COUNTED_AS_ALERT")[0][1] > 0.9
    assert view_scores(scores, status, "COUNTED_AS_NORMAL")[0][1] < 0.3


def test_runs_clusters_and_time_to_detect():
    assert runs([0, 1, 1, 0, 1]) == [(1, 2), (4, 4)]
    assert clusters("FOLD-TARGET-ARCH-BGL", list(range(250))).max() == 2
    assert clusters("FOLD-TARGET-ARCH-HDFS", list(range(5))).tolist() == [0, 1, 2, 3, 4]
    incidents = pl.DataFrame({"incident_id": ["RUN-0", "RUN-1"], "first_rank": [10, 50], "last_rank": [20, 60],
                              "first_ts": [1_000_000, 5_000_000]})
    windows = pl.DataFrame({"target_rank": [5, 12, 15, 55], "target_effective_ts": [0, 3_000_000, 2_000_000, 9_000_000],
                            "unit_id": ["w0", "w1", "w2", "w3"]})
    out = time_to_detect("FOLD-TARGET-ARCH-BGL", windows, {"M": np.array([True, True, True, False])}, incidents)["M"]
    assert out["incidents_with_sampled_window"] == 2 and out["detected"] == 1 and out["median_ttd_seconds"] == 1.0


def test_burn_in_counts_keep_counts_only_and_skip_unlabelled():
    out = burn_in_counts(np.array([1, 0, 0, -1]), np.array([0, 0, 1, 1]), "BGL_LINE")
    assert out["early_segment"] == {"total": 4, "positive": 1, "unlabelled": 1, "positive_share": 1 / 3, "unit": "BGL_LINE"}
    assert out["buffer_window_targets"]["positive_share"] == 0.5
