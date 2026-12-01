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


def test_ablation_fuses_a_subset_with_quorum_and_recalibrates_raw_scores():
    from seqlogad.adaptation.ablation import fused, recalibrated

    states = pl.DataFrame({"expert_id": ["A", "B", "C", "A", "B", "C"], "target_rank": [1, 1, 1, 2, 2, 2],
                           "expert_state": ["SCORED", "SCORED", "SCORED", "SCORED", "UNKNOWN_REVIEW", "SCORED"],
                           "reason": [None, None, None, None, "LOW_COVERAGE", None],
                           "score_calibrated": [0.2, 0.4, 0.9, 0.6, None, 0.1]})
    out = {r["target_rank"]: r for r in fused(states, ["A", "B"], 2).iter_rows(named=True)}
    assert abs(out[1]["score"] - 0.3) < 1e-12 and out[2]["status"] == "UNKNOWN_REVIEW" and out[2]["score"] is None
    entries = {"A": {"status": "CALIBRATED", "low": 1.0, "high": 3.0}, "B": {"status": "INSUFFICIENT_REFERENCE"}}
    raw = pl.DataFrame({"expert_id": ["A", "B"], "target_rank": [1, 1], "status": ["VALID", "VALID"], "score_raw": [2.0, 5.0]})
    rows = {r["expert_id"]: r for r in recalibrated(raw, entries).iter_rows(named=True)}
    assert rows["A"]["score_calibrated"] == 0.5 and rows["B"]["reason"] == "UNCALIBRATED"


def test_cold_start_cuts_the_buffer_by_window_order_and_refits_references():
    from seqlogad.adaptation.cold_start import FRACTIONS, OPEN, cut_ranks, native_references, states_under

    cuts = cut_ranks(pl.DataFrame({"target_rank": list(range(160, 0, -10))}))  # 16 windows, unsorted
    assert [cuts[f] for f in FRACTIONS] == [20, 30, 50, 90, OPEN]
    scores = pl.DataFrame({"expert_id": ["A"] * 4, "status": ["VALID", "VALID", "LOW_COVERAGE", "ABSTAIN"],
                           "native_raw": [3.0, 1.0, 2.0, None], "target_rank": [1, 2, 3, 4]})
    assert native_references(scores, 3, 2)["A"].tolist() == [1.0, 3.0] and native_references(scores, 3, 3)["A"] is None
    frame = pl.DataFrame({"expert_id": ["A", "A"], "target_rank": [7, 8], "status": ["VALID", "ABSTAIN"],
                          "score_raw": [3.0, None], "native_raw": [2.0, None]})
    out = states_under(frame, {"A": {"status": "CALIBRATED", "low": 1.0, "high": 5.0}}, {"A": np.array([1.0, 3.0])})
    assert out["score_calibrated"].to_list() == [0.5, None] and out["native_uncertainty"].to_list() == [0.5, None]
    assert out["expert_state"].to_list() == ["SCORED", "UNKNOWN_REVIEW"]


def test_contamination_draw_nests_rates_and_skips_shuffles_that_change_nothing():
    from seqlogad.adaptation.contamination import RATES, draw, plan

    rng = np.random.default_rng(42)
    targets = [{"window_id": f"w{i}", "target_rank": i, "target_record_id": f"A:{i}",
                "context_messages": ["x", "x"] if i % 2 else ["x", "y", "z"]} for i in range(1000)]
    drawn = draw(targets, rng)
    assert len(drawn) == round(max(RATES) * 1000) and len({d["window_id"] for d in drawn}) == len(drawn)
    out = plan(drawn, [{"window_id": "d0"}, {"window_id": "d1"}], rng, 1000)
    for rate in RATES:  # nested: a position in a smaller rate is in every larger one
        assert sum(p[f"in_{rate}"] for p in out) == round(rate * 1000)
    assert all(p["in_0.1"] or not p["in_0.01"] for p in out)
    assert not any(p["mutation"] == "SHUFFLED_CONTEXT" for p, d in zip(out, drawn) if len(set(d["context_messages"])) < 2)
    assert all((p["donor_window_id"] is None) == (p["mutation"] == "SHUFFLED_CONTEXT") for p in out)


def test_robustness_compare_pairs_each_variant_with_its_reference_on_the_same_resamples():
    import pytest

    from seqlogad.adaptation.robustness_metrics import compare, contribution, reproduces_p42

    y = np.array([True, False, False, True, False, False, True, False] * 5)
    good = pl.DataFrame({"score": np.where(y, 0.9, 0.1), "status": ["SCORED"] * y.size, "alert": y})
    flat = pl.DataFrame({"score": [0.5] * y.size, "status": ["SCORED"] * y.size, "alert": [False] * y.size})
    review = flat.with_columns(pl.lit("UNKNOWN_REVIEW").alias("status"), pl.lit(None, pl.Float64).alias("score"))
    frames = {("M", 1.0): good, ("M", 0.5): flat, ("M", 0.25): review}
    boot = {"replicates": 50, "seed": 42}
    table, ci, deltas = compare(y, np.arange(y.size), frames, {("M", 0.5): ("M", 1.0), ("M", 0.25): ("M", 1.0)}, boot)
    d = {r["level"]: r for r in deltas.iter_rows(named=True)}
    assert d[0.5]["delta_ap"] < 0 and d[0.5]["ci_upper"] < 0  # same resamples: the drop shows in every replicate
    assert np.isnan(d[0.25]["delta_ap"]) and d[0.25]["ci_valid_replicates"] == 0  # all review: no EXCLUDED AP
    excluded = table.filter((pl.col("view") == "EXCLUDED") & (pl.col("level") == 0.25)).row(0, named=True)
    assert excluded["units"] == 0 and excluded["unknown_review_share"] == 1.0
    assert contribution(d[0.5], 20, 20) == "CONTRIBUTES" and contribution(d[0.5], 19, 20) == "INSUFFICIENT_POWER"
    assert contribution(d[0.25], 20, 20) == "NOT_SHOWN"
    # the unchanged reference must reproduce the P4.2 interval exactly
    p42 = ci.filter(pl.col("level") == 1.0).with_columns(pl.lit("EXCLUDED").alias("view"), pl.lit("EW").alias("method"))
    assert reproduces_p42(p42, ci, {("M", 1.0): "EW"}) == {"M@1.0": True}
    with pytest.raises(Exception):
        reproduces_p42(p42.with_columns(pl.col("ci_upper") + 1e-12), ci, {("M", 1.0): "EW"})


def test_robustness_unit_flags_and_subsets_mark_a_unit_if_any_sampled_window_is_flagged():
    from seqlogad.adaptation.robustness_metrics import subset_rows, unit_flags

    order = pl.DataFrame({"unit_id": ["a", "b", "c"]})
    windows = pl.DataFrame({"target_rank": [1, 2, 3, 4], "sequence_id": ["a", "a", "b", "c"]})
    flags = pl.DataFrame({"target_rank": [1, 2, 3, 4], "flag": [False, True, False, False]})
    inside = unit_flags(order, windows, flags, "sequence_id")
    assert inside.tolist() == [True, False, False]
    frame = pl.DataFrame({"score": [0.9, 0.1, 0.2], "status": ["SCORED"] * 3, "alert": [True, False, True]})
    rows = {r["subset"]: r for r in subset_rows({"EW": frame}, np.array([True, False, False]),
                                                {"IN": inside, "OUT": ~inside, "NONE": np.zeros(3, bool)}, 1).iter_rows(named=True)}
    assert rows["NONE"]["power"] == "EMPTY" and rows["OUT"]["power"] == "INSUFFICIENT_POWER"
    assert rows["OUT"]["far_at_threshold"] == 0.5 and rows["IN"]["far_at_threshold"] is None
