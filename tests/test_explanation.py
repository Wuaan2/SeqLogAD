"""EXPL-CS-001 (P3.8): frozen q99 thresholds, the capped G3 rule and the alert explanation contract."""
import json
from pathlib import Path

import polars as pl
import pytest

from seqlogad.adaptation import explanation as ex

ROOT = Path(__file__).resolve().parents[1]
IDS = ["ARCH-BGL:3", "ARCH-BGL:4", "ARCH-BGL:5"]


def test_spec_matches_the_code():
    spec = ex.load_spec(ROOT)
    assert spec["explanation"]["methods"] == ["EQUAL_WEIGHT", "GATE"] and set(ex.SINGLES) <= set(spec["methods"])


def test_threshold_and_the_later_half_alert_rate():
    assert ex.threshold(range(101)) == 99.0
    frame = pl.DataFrame({"target_rank": list(range(200)), "score": [0.0] * 100 + [1.0] * 100})
    assert ex.second_half_rate(frame) == 1.0  # the later half moved above the earlier half's q99


def test_g3_needs_every_cell_and_the_false_alert_check_in_both_folds():
    good = {"gate_cells": 9, "gate_cells_at_least_equal_weight": 9,
            "second_half_alert_rate": {"GATE": 0.012, "EQUAL_WEIGHT": 0.010}}
    assert ex.recommendation({"A": good, "B": good}) == "PARTIAL"
    assert ex.recommendation({"A": good, "B": dict(good, gate_cells_at_least_equal_weight=8)}) == "NOT_SHOWN"
    worse = dict(good, second_half_alert_rate={"GATE": 0.02, "EQUAL_WEIGHT": 0.01})
    assert ex.recommendation({"A": good, "B": worse}) == "NOT_SHOWN"


def test_gate_weights_split_each_family_over_its_scored_experts():
    row = {"weight_SEMANTIC": 0.1, "weight_SEQUENCE": 0.6, "weight_STRUCTURAL": 0.3}
    weights = ex._weights("GATE", ["SEMANTIC_LLAMA", "SEQUENCE_LLAMA_REFERENCE", "SEQUENCE_LIGHTWEIGHT",
                                   "GTAT_STRUCTURAL_TEMPORAL"], row)
    assert weights["SEQUENCE_LIGHTWEIGHT"] == pytest.approx(0.3) and sum(weights.values()) == pytest.approx(1.0)
    assert ex._weights("EQUAL_WEIGHT", ["A", "B"], None) == {"A": 0.5, "B": 0.5}


def test_an_alert_record_passes_and_a_broken_one_fails():
    weights = {"SEMANTIC_LLAMA": 0.5, "GTAT_STRUCTURAL_TEMPORAL": 0.5}
    record = ex.explain("EQUAL_WEIGHT", "FOLD-TARGET-ARCH-BGL", 5, IDS, "ALERT", 2.0, 1.5, weights,
                        {"SEMANTIC_LLAMA": 1.0, "GTAT_STRUCTURAL_TEMPORAL": 3.0},
                        {"GTAT_STRUCTURAL_TEMPORAL": [{"kind": "temporal_nll", "value": 1.0}]}, {})
    assert ex.validate(record)["top_expert"] == "GTAT_STRUCTURAL_TEMPORAL"
    with pytest.raises(ex.AdaptationError):
        ex.validate(dict(record, weights=json.dumps({"SEMANTIC_LLAMA": 0.4, "GTAT_STRUCTURAL_TEMPORAL": 0.5})))
    with pytest.raises(ex.AdaptationError):
        ex.validate(dict(record, top_expert="SEMANTIC_LLAMA"))
    with pytest.raises(ex.AdaptationError):
        ex.validate(dict(record, target_record_id="ARCH-BGL:9"))


def test_a_review_record_needs_its_reason():
    record = ex.explain("GATE", "FOLD-TARGET-ARCH-BGL", 5, IDS, "UNKNOWN_REVIEW", None, 1.5, {}, {}, {},
                        {"SEQUENCE_LLAMA_REFERENCE": "LOW_COVERAGE"})
    assert ex.validate(record)["abstain_reason"].startswith("QUORUM")
    with pytest.raises(ex.AdaptationError):
        ex.validate(dict(record, abstain_reason=None))
