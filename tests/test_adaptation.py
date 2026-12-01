"""CAL-CS-001 (P3.3) and DRIFT-CS-001 (P3.4): preregistered rules, label-free reference, frozen-memory input."""
import json
import os
from pathlib import Path

import numpy as np
import polars as pl
import pytest
import yaml

from seqlogad.adaptation import baselines, calibration, drift, uncertainty
from seqlogad.adaptation.store import ADAPT_ROOT, AdaptationError, load_artifact
from seqlogad.memory.build import memory_key, write_component
from seqlogad.memory.prototypes import freeze_memory
from seqlogad.semantic.prepare import hash64

ROOT = Path(__file__).resolve().parents[1]
FOLD, ARCH = "FOLD-TARGET-ARCH-BGL", "ARCH-BGL"
EXPERTS = ["SEMANTIC_LLAMA", "SEQUENCE_LLAMA_REFERENCE", "SEQUENCE_LIGHTWEIGHT", "GTAT_STRUCTURAL_TEMPORAL"]
CAL_SPEC, DRIFT_SPEC = calibration.load_spec(ROOT), drift.load_spec(ROOT)
UNC_SPEC = uncertainty.load_spec(ROOT)
BASE_SPEC = baselines.load_spec(ROOT)
P42_RUN = yaml.safe_load((ROOT / "configs/protocols/p4.2-run-v1.yaml").read_text(encoding="utf-8"))["eval_run"]
P41_SIGNATURE = yaml.safe_load((ROOT / "configs/protocols/p4.1-signature-v1.yaml").read_text(encoding="utf-8"))["eval_protocol_signature"]
EVAL_SPEC = yaml.safe_load((ROOT / "configs/protocols/eval-protocol-v1.yaml").read_text(encoding="utf-8"))["eval_protocol"]
G1_RECORD = yaml.safe_load((ROOT / "configs/protocols/g1-signature.yaml").read_text(encoding="utf-8"))["g1_signature"]
G3_RECORD = yaml.safe_load((ROOT / "configs/protocols/g3-signature.yaml").read_text(encoding="utf-8"))["g3_signature"]
G4_RECORD = yaml.safe_load((ROOT / "configs/protocols/g4-signature.yaml").read_text(encoding="utf-8"))["g4_signature"]
P4_STATUS = yaml.safe_load((ROOT / "configs/protocols/p4-status-v1.yaml").read_text(encoding="utf-8"))["p4_status"]
EXPL_RECEIPT = yaml.safe_load((ROOT / "configs/protocols/p3.8-receipt-v1.yaml").read_text(encoding="utf-8"))["expl_receipt"]
GATE_RECEIPT = yaml.safe_load((ROOT / "configs/protocols/p3.7-receipt-v1.yaml").read_text(encoding="utf-8"))["gate_receipt"]
EXPL_SPEC = yaml.safe_load((ROOT / "configs/protocols/expl-cs-v1.yaml").read_text(encoding="utf-8"))["expl_cs"]
GATE_SPEC = yaml.safe_load((ROOT / "configs/protocols/fus-gate-v1.yaml").read_text(encoding="utf-8"))["fus_gate"]
BASE_RECEIPT = yaml.safe_load(
    (ROOT / "configs/protocols/p3.6-receipt-v1.yaml").read_text(encoding="utf-8"))["base_receipt"]
UNC_RECEIPT = yaml.safe_load((ROOT / "configs/protocols/p3.5-receipt-v1.yaml").read_text(encoding="utf-8"))["unc_receipt"]
RECEIPT = yaml.safe_load(
    (ROOT / "configs/protocols/p3.2-p3.4-receipt-v1.yaml").read_text(encoding="utf-8"))["adaptation_receipt"]


def _manifest():
    return {"artifact_id": "ADAPT-MEM-001", "fold_id": FOLD, "target_architecture": ARCH, "buffer_id": "BUFFER-ARCH-BGL",
            "buffer_membership_sha256": "ab", "memory_key": memory_key(ARCH, "ab"), "partition": "TARGET_BURN_IN"}


def _memory(root, windows=64, scores_per_expert=1200, freeze=True, pass_receipts=None):
    """A tiny fold memory in the ADAPT-MEM-001 layout: 8-record windows over messages m0..m9."""
    ranks = list(range(windows + 8))
    message = {r: f"m{r % 10}" for r in ranks}
    events = pl.DataFrame({"architecture_id": ARCH, "partition": "TARGET_BURN_IN", "rank": ranks,
                           "normalized_message": [message[r] for r in ranks]})
    unigrams = (pl.DataFrame({"norm_h": [hash64(message[r].encode()) for r in ranks]})
                .group_by("norm_h").agg(pl.len().cast(pl.UInt32).alias("count")))
    targets = ranks[8:]
    window_ids = [f"w{t}" for t in targets]
    context = [list(range(t - 8, t)) for t in targets]
    frame = {"window_id": window_ids, "target_rank": targets, "context_ranks": context}
    nodes = pl.DataFrame({"rank": ranks, "component_text": ["kernel"] * len(ranks), "severity": [0] * len(ranks),
                          "location": [f"R0{r % 3}" for r in ranks], "request_group": [None] * len(ranks)},
                         schema_overrides={"severity": pl.Int8, "request_group": pl.String})
    attributes = pl.concat([nodes.group_by(pl.col(f).cast(pl.String).alias("value")).agg(pl.len().alias("count"))
                            .with_columns(pl.lit(f).alias("field")) for f in ("component_text", "severity", "location",
                                                                               "request_group")]).select("field", "value", "count")
    write_component(root, FOLD, "statistics", {
        "unigrams": unigrams, "events": events, "windows": pl.DataFrame(frame),
        "graphs": pl.DataFrame(dict(frame, status=["SCORED"] * windows)), "nodes": nodes, "node_attributes": attributes},
        _manifest())
    rng = np.random.default_rng(0)
    n = scores_per_expert
    rows = pl.DataFrame({
        "expert_id": [e for e in EXPERTS for _ in range(n)],
        "target_record_id": [f"{ARCH}:{r}" for _ in EXPERTS for r in range(n)],
        "score_raw": rng.normal(size=len(EXPERTS) * n).tolist(),
        "status": ["VALID"] * (len(EXPERTS) * n), "coverage": [1.0] * (len(EXPERTS) * n)})
    rows = rows.with_columns(pl.col("target_record_id").alias("unit_id"))
    rows = rows.with_columns(  # two ABSTAIN rows per expert, with no score
        pl.when(pl.col("target_record_id").is_in([f"{ARCH}:0", f"{ARCH}:1"])).then(pl.lit("ABSTAIN"))
        .otherwise(pl.col("status")).alias("status"),
        pl.when(pl.col("target_record_id").is_in([f"{ARCH}:0", f"{ARCH}:1"])).then(None)
        .otherwise(pl.col("score_raw")).alias("score_raw"))
    write_component(root, FOLD, "buffer_scores", {"scores": rows}, dict(_manifest(), calibrated=False))
    write_component(root, FOLD, "prototypes", {
        "centroids": pl.DataFrame({"expert_id": EXPERTS, "cluster": [0] * 4}),
        "assignments": pl.DataFrame({"expert_id": [e for e in EXPERTS for _ in range(10)],
                                     "cosine_distance": [i / 10 for _ in EXPERTS for i in range(10)]})},
        dict(_manifest(), pass_receipts=pass_receipts or {}))
    if freeze:
        freeze_memory(root, FOLD)


# ---------------------------------------------------------------- P3.3 / P3.4 opening

def test_specs_are_preregistered_on_the_four_experts_and_both_target_folds():
    assert CAL_SPEC["experts"] == EXPERTS and CAL_SPEC["folds"] == DRIFT_SPEC["folds"]
    assert set(CAL_SPEC["folds"]) == {"FOLD-TARGET-ARCH-HDFS", "FOLD-TARGET-ARCH-BGL"}  # EXC-007
    assert CAL_SPEC["rule"]["anchors"] == {"low": 0.5, "high": 0.99} and DRIFT_SPEC["block_drift"]["block"] == 512
    assert DRIFT_SPEC["roadmap_update"] == "configs/protocols/cal-cs-v1.yaml#cal_cs.roadmap_update"
    for spec in (CAL_SPEC, DRIFT_SPEC):
        assert spec["authorized_by"] == "RESEARCHER" and any("label" in rule for rule in spec["forbidden"])


def test_p3_3_p3_4_status_update_has_exact_provenance():
    import openpyxl
    import yaml

    from seqlogad.common.checksum import sha256_file

    update = CAL_SPEC["roadmap_update"]
    p32 = yaml.safe_load((ROOT / "configs/protocols/adapt-mem-v1.yaml").read_text(encoding="utf-8"))["adapt_mem"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / RECEIPT["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == p32["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)


def test_p3_2_p3_4_receipt_has_exact_provenance_and_binds_the_current_rules():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    update = RECEIPT["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / UNC_SPEC["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == CAL_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)
    # editing a spec or builder after the build needs a new artifact version
    for part, spec, builder in (("adapt_mem", "configs/protocols/adapt-mem-prototypes-v1.yaml", "src/seqlogad/memory/prototypes.py"),
                                ("cal_cs", "configs/protocols/cal-cs-v1.yaml", "src/seqlogad/adaptation/calibration.py"),
                                ("drift_cs", "configs/protocols/drift-cs-v1.yaml", "src/seqlogad/adaptation/drift.py")):
        assert RECEIPT[part]["spec_sha256"] == sha256_file(ROOT / spec)
        assert RECEIPT[part]["builder_sha256"] == sha256_file(ROOT / builder)
        assert set(RECEIPT[part]["folds"]) == set(CAL_SPEC["folds"])
    assert RECEIPT["target_labels_read"] is False and RECEIPT["accepted_by"] == "RESEARCHER"


# ---------------------------------------------------------------- CAL-CS-001

def test_scaling_puts_median_at_zero_and_q99_at_one_and_keeps_the_ranking():
    scores = np.random.default_rng(1).gamma(2.0, 3.0, size=8000)
    entry = calibration.fit(scores, CAL_SPEC)
    assert entry["status"] == "CALIBRATED" and entry["n_reference"] == 8000
    calibrated = np.asarray(calibration.calibrate(entry, scores.tolist()))
    assert abs(np.quantile(calibrated, 0.5)) < 1e-9 and abs(np.quantile(calibrated, 0.99) - 1) < 1e-9
    checks = calibration.sanity(scores, entry, CAL_SPEC)
    assert checks["anchors_reproduced"] and checks["rank_preserved"] and checks["temporal_split"]["state"] == "STABLE"
    assert sum(checks["histogram"]["counts"]) == 8000
    assert calibration.calibrate(entry, [None, entry["high"]]) == [None, 1.0]


def test_uncalibratable_experts_get_no_score_and_no_fallback():
    assert calibration.fit(np.ones(2000), CAL_SPEC)["status"] == "DEGENERATE_SCALE"
    small = calibration.fit(np.arange(999.0), CAL_SPEC)
    assert small["status"] == "INSUFFICIENT_REFERENCE" and small["low"] is None
    assert calibration.calibrate(small, [1.0]) == [None] and calibration.sanity(np.arange(999.0), small, CAL_SPEC) is None


def test_tail_p_counts_ties_as_at_least_as_extreme():
    assert calibration.tail_p([1, 2, 2, 3], [2, 3.5, 0]).tolist() == [0.8, 0.2, 1.0]


def test_temporal_split_flags_a_second_half_that_moved():
    rng = np.random.default_rng(2)
    moved = np.concatenate([rng.normal(0, 1, 4000), rng.normal(3, 1, 4000)])
    assert calibration.sanity(moved, calibration.fit(moved, CAL_SPEC), CAL_SPEC)["temporal_split"]["state"] == "UNSTABLE"


def test_calibration_reads_only_a_frozen_memory_and_is_written_once(tmp_path):
    _memory(tmp_path, freeze=False)
    with pytest.raises(AdaptationError, match="not frozen"):
        calibration.build_calibration(tmp_path, ROOT, [FOLD])
    freeze_memory(tmp_path, FOLD)
    report = calibration.build_calibration(tmp_path, ROOT, [FOLD])
    assert {e["status"] for e in report[FOLD].values()} == {"CALIBRATED"}
    manifest = load_artifact(tmp_path, "CAL-CS-001", FOLD)
    assert manifest["memory_key"] == memory_key(ARCH, "ab") and manifest["target_labels_read"] is False
    assert all(e["n_abstain"] == 2 and e["n_reference"] == 1198 for e in manifest["experts"].values())
    out = tmp_path / ADAPT_ROOT / "CAL-CS-001" / FOLD
    assert not os.access(out / "reference.parquet", os.W_OK)
    with pytest.raises(AdaptationError, match="written once"):
        calibration.build_calibration(tmp_path, ROOT, [FOLD])


# ---------------------------------------------------------------- DRIFT-CS-001

def test_jsd_is_zero_on_the_reference_and_one_on_unseen_events():
    reference = {1: 30, 2: 10}
    assert abs(drift.jsd({1: 3, 2: 1}, reference)) < 1e-12
    assert abs(drift.jsd({7: 5}, reference) - 1.0) < 1e-12
    assert abs(drift.jsd({1: 5}, {1: 0, 2: 10}) - 1.0) < 1e-12  # a left-out count of 0 is absent


def test_window_coverage_measures():
    unigrams, transitions = {1: 4, 2: 1, 3: 0}, {(1, 2)}
    assert drift.event_coverage([1, 2, 3, 9], unigrams) == 0.5
    assert drift.transition_coverage([1, 2, 1], transitions) == 0.5 and drift.transition_coverage([1], transitions) is None
    nodes = [{"component_text": "kernel", "severity": 0, "location": "R00"}, {"component_text": "app", "severity": 0, "location": None}]
    attributes = {("component_text", "kernel"): 3, ("severity", "0"): 3, ("location", "R00"): 1, ("location", None): 1}
    assert drift.topology_coverage(nodes, attributes, DRIFT_SPEC["topology_fields"]) == 5 / 6


def test_block_state_is_review_only_above_a_reference_threshold():
    thresholds = {"event_jsd": 0.3, "unseen_event_rate": 0.0, "unseen_topology_rate": 0.1}
    assert drift.state({"event_jsd": 0.3, "unseen_event_rate": 0.0, "unseen_topology_rate": 0.1}, thresholds) == "IN_REFERENCE"
    assert drift.state({"event_jsd": 0.1, "unseen_event_rate": 0.01, "unseen_topology_rate": 0.0}, thresholds) == "DRIFT_REVIEW"
    unseen = drift.block_statistics([99, 1], [99, 1], [("location", "R99")], {1: 5}, {("location", "R00"): 5})
    assert unseen["unseen_event_rate"] == 0.5 and unseen["unseen_topology_rate"] == 1.0


def test_prototype_distance_p_uses_the_buffer_distances():
    centroids = np.array([[1.0, 0.0], [0.0, 1.0]])
    assert abs(drift.nearest_distance(centroids, [2.0, 0.0])) < 1e-12
    assert drift.prototype_p([0.1, 0.2, 0.3], [0.25]).tolist() == [0.5]


def test_drift_reference_leaves_each_block_out_and_is_frozen(tmp_path, monkeypatch):
    _memory(tmp_path)
    spec = drift.load_spec(ROOT)
    monkeypatch.setattr(drift, "load_spec", lambda _: dict(spec, block_drift=dict(spec["block_drift"], block=16)))
    source = tmp_path / "evidence" / FOLD
    source.mkdir(parents=True)
    for expert in EXPERTS:
        lines = [json.dumps({"score_raw": float(i), "status": "VALID"}) for i in range(50)]
        lines.append(json.dumps({"score_raw": None, "status": "ABSTAIN"}))
        (source / f"{expert}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = drift.build_drift_reference(tmp_path, ROOT, tmp_path / "evidence", [FOLD])
    assert report[FOLD]["reference_blocks"] == 4  # 64 windows / 16
    manifest = load_artifact(tmp_path, "DRIFT-CS-001", FOLD)
    assert set(manifest["thresholds"]) == set(drift.STATISTICS) and manifest["target_labels_read"] is False
    assert manifest["thresholds"]["unseen_event_rate"] == 0.0  # every message recurs outside each block
    assert set(manifest["source_to_target_gap"]) == set(EXPERTS)
    assert manifest["source_to_target_gap"][EXPERTS[0]]["n_source"] == 50
    assert manifest["prototype_distance"][EXPERTS[0]]["n"] == 10
    with pytest.raises(AdaptationError, match="written once"):
        drift.build_drift_reference(tmp_path, ROOT, tmp_path / "evidence", [FOLD])


# ---------------------------------------------------------------- UNC-CS-001


def test_p3_5_is_preregistered_on_insufficient_evidence_only_with_exact_provenance():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    assert UNC_SPEC["experts"] == EXPERTS and UNC_SPEC["folds"] == CAL_SPEC["folds"]
    assert any("novelty" in rule for rule in UNC_SPEC["forbidden"]) and UNC_SPEC["authorized_by"] == "RESEARCHER"
    update = UNC_SPEC["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / UNC_RECEIPT["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == RECEIPT["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False


def test_an_expert_abstains_only_on_insufficient_evidence():
    assert uncertainty.expert_state("ABSTAIN", "DEGENERATE_SCALE") == ("UNKNOWN_REVIEW", "ABSTAIN")
    assert uncertainty.expert_state("LOW_COVERAGE", "CALIBRATED") == ("UNKNOWN_REVIEW", "LOW_COVERAGE")
    assert uncertainty.expert_state("VALID", "INSUFFICIENT_REFERENCE") == ("UNKNOWN_REVIEW", "UNCALIBRATED")
    assert uncertainty.expert_state("VALID", "CALIBRATED") == ("SCORED", None)
    assert uncertainty.normalise([1, 2, 2, 3], [0, 2, 3.5, None, float("nan")]) == [0.0, 0.75, 1.0, None, None]
    assert uncertainty.normalise(None, [1.0]) == [None]


def test_a_window_needs_two_scored_experts():
    states = pl.DataFrame({"target_rank": [1, 1, 1, 2, 2],
                           "expert_state": ["SCORED", "SCORED", "UNKNOWN_REVIEW", "SCORED", "UNKNOWN_REVIEW"],
                           "native_uncertainty": [0.2, None, 0.9, 0.5, 0.1]})
    windows = uncertainty.window_states(states, UNC_SPEC["window"]["quorum"])
    assert windows.rows() == [(1, 2, 0.2, "ASSESSABLE", None), (2, 1, 0.5, "UNKNOWN_REVIEW", "QUORUM")]


def test_risk_coverage_drops_the_most_uncertain_windows_first():
    labels, scores = [1, 0, 1, 0], [0.9, 0.8, 0.1, 0.2]
    result = uncertainty.risk_coverage(labels, scores, [0.1, 0.2, 0.9, None], [1.0, 0.5])
    assert result["0.5"] == 1.0 and result["1.0"] < 1.0  # the low-scored positive is the most uncertain kept one


def _pass_files(tmp_path):
    """Buffer-pass envelopes of the synthetic fold and their evidence hashes, as the frozen memory binds them."""
    from seqlogad.common.checksum import sha256_file

    folder = tmp_path / "pass" / FOLD
    folder.mkdir(parents=True)
    for expert in EXPERTS:
        native = expert != "GTAT_STRUCTURAL_TEMPORAL"
        lines = [json.dumps({"unit_id": f"{ARCH}:{r}", "uncertainty": float(r) if native else None,
                             "reason": "NO_CONTEXT_RECORD" if r < 2 else None,
                             "uncertainty_method": "DISPERSION" if native else "UNCERTAINTY_NOT_ESTIMATED_IN_PHASE2"})
                 for r in range(1200)]
        (folder / f"{expert}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder, {e: {"evidence_sha256": sha256_file(folder / f"{e}.jsonl")} for e in EXPERTS}


def test_uncertainty_reads_the_bound_buffer_pass_and_is_written_once(tmp_path):
    folder, receipts = _pass_files(tmp_path)
    _memory(tmp_path, pass_receipts=receipts)
    with pytest.raises(AdaptationError, match="not built"):
        uncertainty.build_uncertainty(tmp_path, ROOT, tmp_path / "pass", [FOLD])
    calibration.build_calibration(tmp_path, ROOT, [FOLD])
    report = uncertainty.build_uncertainty(tmp_path, ROOT, tmp_path / "pass", [FOLD])
    experts = report[FOLD]["experts"]
    assert experts["GTAT_STRUCTURAL_TEMPORAL"]["native_uncertainty"] == "NOT_AVAILABLE"
    assert experts["SEMANTIC_LLAMA"]["native_uncertainty"] == "AVAILABLE"
    assert all(e["unknown_review"] == {"ABSTAIN": 2} for e in experts.values())
    assert report[FOLD]["buffer_windows"] == {"windows": 1200, "unknown_review": 2}  # all four abstain on ranks 0, 1
    manifest = load_artifact(tmp_path, "UNC-CS-001", FOLD)
    assert manifest["target_labels_read"] is False and manifest["quorum"] == 2
    with pytest.raises(AdaptationError, match="written once"):
        uncertainty.build_uncertainty(tmp_path, ROOT, tmp_path / "pass", [FOLD])
    (folder / "SEMANTIC_LLAMA.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(AdaptationError, match="binds"):
        uncertainty._pass_uncertainty(tmp_path / "pass", FOLD, "SEMANTIC_LLAMA", receipts["SEMANTIC_LLAMA"]["evidence_sha256"])


def test_p3_5_receipt_has_exact_provenance_and_binds_the_current_rule():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    update = UNC_RECEIPT["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / BASE_SPEC["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == UNC_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)
    # editing the spec or the builder after the build needs a new artifact version
    assert UNC_RECEIPT["spec_sha256"] == UNC_SPEC["sha256"]
    assert UNC_RECEIPT["builder_sha256"] == sha256_file(ROOT / "src/seqlogad/adaptation/uncertainty.py")
    assert set(UNC_RECEIPT["folds"]) == set(UNC_SPEC["folds"]) and UNC_RECEIPT["quorum"] == UNC_SPEC["window"]["quorum"]
    assert UNC_RECEIPT["target_labels_read"] is False and UNC_RECEIPT["accepted_by"] == "RESEARCHER"


# ---------------------------------------------------------------- FUS-BASE-001

def test_p3_6_has_no_learned_target_weight_and_exact_provenance():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    assert BASE_SPEC["experts"] == EXPERTS and BASE_SPEC["learned_target_weights"] is False
    assert BASE_SPEC["baselines"]["STRONGEST_SINGLE"]["rule"] == "ORACLE_UPPER_BOUND" and BASE_SPEC["tuning"] == "none"
    update = BASE_SPEC["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / BASE_RECEIPT["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == UNC_RECEIPT["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False


def test_equal_weight_averages_the_scored_experts_and_respects_the_quorum():
    states = pl.DataFrame({"expert_id": ["A", "B", "C", "A", "B"], "target_rank": [1, 1, 1, 2, 2],
                           "expert_state": ["SCORED", "SCORED", "UNKNOWN_REVIEW", "SCORED", "UNKNOWN_REVIEW"],
                           "reason": [None, None, "LOW_COVERAGE", None, "ABSTAIN"],
                           "score_calibrated": [1.0, 3.0, 9.0, 2.0, None]})
    rows = {(b, r): (s, st, why) for b, r, s, st, why in baselines.fusion_predictions(states, 2).iter_rows()}
    assert rows[("EQUAL_WEIGHT", 1)] == (2.0, "SCORED", None)  # the UNKNOWN_REVIEW expert is left out
    assert rows[("EQUAL_WEIGHT", 2)] == (None, "UNKNOWN_REVIEW", "QUORUM")
    assert rows[("SINGLE_C", 1)] == (None, "UNKNOWN_REVIEW", "LOW_COVERAGE") and rows[("SINGLE_A", 2)][0] == 2.0


def test_encoder_input_is_left_padded_and_unseen_messages_are_unk():
    vocab = baselines.vocabulary(["b", "a", "b"])
    assert vocab == {"a": 3, "b": 4}
    x = baselines.encode([["a", "b"], ["z"] * 12], vocab)
    assert x.shape == (2, baselines.LENGTH) and x[0].tolist() == [0] * 7 + [3, 4] and set(x[1]) == {baselines.UNK}


def test_isolation_forest_scores_an_unusual_window_higher():
    train = [["a", "b", "a"]] * 200 + [["a", "b", "c"]] * 200
    config = BASE_SPEC["baselines"]["ISOLATION_FOREST"]["config"]
    scores = baselines.isolation_scores(train, [["a", "b", "a"], ["x", "y", "z"]], config)
    assert scores[1] > scores[0]


def _tiny_encoder(spec):
    encoder = spec["baselines"]["TRANSFORMER_ENCODER"]
    return dict(spec, baselines=dict(spec["baselines"], TRANSFORMER_ENCODER=dict(
        encoder, training=dict(encoder["training"], max_epochs=3))))


def test_encoder_learns_the_buffer_pattern_and_is_reproducible():
    pytest.importorskip("torch")
    chains = [["a", "b"] * 4 + ["a"]] * 300 + [["b", "a"] * 4 + ["b"]] * 300
    vocab = baselines.vocabulary(["a", "b", "c"])
    x = baselines.encode(chains, vocab)
    spec = _tiny_encoder(BASE_SPEC)["baselines"]["TRANSFORMER_ENCODER"]
    model, history = baselines.fit_encoder(x, len(vocab) + 3, spec)
    probe = baselines.encode([["a", "b"] * 4 + ["a"], ["a", "b"] * 4 + ["c"]], vocab)
    usual, unusual = baselines.score_encoder(model, probe)
    assert unusual > usual and len(history) <= 3
    again, _ = baselines.fit_encoder(x, len(vocab) + 3, spec)
    assert np.allclose(baselines.score_encoder(again, probe), [usual, unusual])


def test_baselines_fit_on_the_buffer_only_and_are_written_once(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    _, receipts = _pass_files(tmp_path)
    _memory(tmp_path, pass_receipts=receipts)
    with pytest.raises(AdaptationError, match="not built"):
        baselines.build_baselines(tmp_path, ROOT, [FOLD])
    calibration.build_calibration(tmp_path, ROOT, [FOLD])
    uncertainty.build_uncertainty(tmp_path, ROOT, tmp_path / "pass", [FOLD])
    spec = _tiny_encoder(baselines.load_spec(ROOT))
    monkeypatch.setattr(baselines, "load_spec", lambda _: spec)
    report = baselines.build_baselines(tmp_path, ROOT, [FOLD])
    manifest = load_artifact(tmp_path, "FUS-BASE-001", FOLD)
    assert manifest["learned_target_weights"] is False and manifest["target_labels_read"] is False
    assert report[FOLD]["budget"]["SINGLE_AND_EQUAL_WEIGHT"]["trainable_parameters"] == 0
    predictions = pl.read_parquet(tmp_path / ADAPT_ROOT / "FUS-BASE-001" / FOLD / "predictions.parquet")
    assert predictions["baseline_id"].n_unique() == 7 and predictions.group_by("baseline_id").len()["len"].n_unique() == 1
    in_sample = predictions.filter(pl.col("in_sample"))["baseline_id"].unique().sort().to_list()
    assert in_sample == ["ISOLATION_FOREST", "TRANSFORMER_ENCODER"] and "encoder.pt" in manifest["files"]
    with pytest.raises(AdaptationError, match="written once"):
        baselines.build_baselines(tmp_path, ROOT, [FOLD])


def test_p3_6_receipt_has_exact_provenance_and_binds_the_current_baselines():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    update = BASE_RECEIPT["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / GATE_SPEC["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == BASE_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)
    # editing the spec or the builder after the build needs a new artifact version
    assert BASE_RECEIPT["spec_sha256"] == BASE_SPEC["sha256"]
    assert BASE_RECEIPT["builder_sha256"] == sha256_file(ROOT / "src/seqlogad/adaptation/baselines.py")
    assert set(BASE_RECEIPT["folds"]) == set(BASE_SPEC["folds"])
    assert BASE_RECEIPT["learned_target_weights"] is False and BASE_RECEIPT["target_labels_read"] is False


# ---------------------------------------------------------------- FUS-GATE-001

def test_p3_7_is_exploratory_label_free_and_has_exact_provenance():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    assert GATE_SPEC["status"] == "PREREGISTERED" and GATE_SPEC["mode"] == "EXPLORATORY"
    assert GATE_SPEC["amendment"]["gates_unchanged"] == {"G1": "NOT_PASSED", "G2": "PARTIAL"}
    assert len(GATE_SPEC["features"]) == 8 and set(GATE_SPEC["families"]) == {"SEMANTIC", "SEQUENCE", "STRUCTURAL"}
    assert any("label" in rule for rule in GATE_SPEC["forbidden"])
    g2 = yaml.safe_load((ROOT / "configs/protocols/g2-signature.yaml").read_text(encoding="utf-8"))["g2_signature"]
    assert g2["decision"] == "PARTIAL"  # the amendment does not touch the signed gate
    update = GATE_SPEC["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / EXPL_SPEC["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == BASE_RECEIPT["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False


# ---------------------------------------------------------------- EXPL-CS-001

def test_p3_8_freezes_the_threshold_and_caps_g3_and_has_exact_provenance():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    assert EXPL_SPEC["status"] == "PREREGISTERED" and EXPL_SPEC["threshold"]["rule"] == "BUFFER_Q99_PER_METHOD"
    assert "GATE" in EXPL_SPEC["methods"] and "EQUAL_WEIGHT" in EXPL_SPEC["methods"]
    assert EXPL_SPEC["g3_recommendation"]["cap"].startswith("PARTIAL")
    assert any("G3" in rule for rule in EXPL_SPEC["forbidden"])
    update = EXPL_SPEC["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / GATE_RECEIPT["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == GATE_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False


def test_p3_7_receipt_has_exact_provenance_and_binds_the_current_gate():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    update = GATE_RECEIPT["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / EXPL_RECEIPT["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == EXPL_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)
    # editing the spec or a builder after the build needs a new artifact version
    assert GATE_RECEIPT["spec_sha256"] == sha256_file(ROOT / "configs/protocols/fus-gate-v1.yaml")
    assert GATE_RECEIPT["builder_sha256"] == sha256_file(ROOT / "src/seqlogad/adaptation/gate.py")
    assert GATE_RECEIPT["synthetic_builder_sha256"] == sha256_file(ROOT / "src/seqlogad/adaptation/synthetic.py")
    assert GATE_RECEIPT["mode"] == "EXPLORATORY" and GATE_RECEIPT["gates_unchanged"]["G2"] == "PARTIAL"
    assert GATE_RECEIPT["target_labels_read"] is False and GATE_RECEIPT["source_labels_read"] is False


def test_p3_8_receipt_has_exact_provenance_and_leaves_g3_unsigned():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    update = EXPL_RECEIPT["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / G3_RECORD["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == GATE_RECEIPT["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
    for sheet in books[0]:
        assert str(sheet.data_validations) == str(books[1][sheet.title].data_validations)
    # editing the spec or the builder after the build needs a new artifact version
    assert EXPL_RECEIPT["spec_sha256"] == sha256_file(ROOT / "configs/protocols/expl-cs-v1.yaml")
    assert EXPL_RECEIPT["builder_sha256"] == sha256_file(ROOT / "src/seqlogad/adaptation/explanation.py")
    assert EXPL_RECEIPT["g3_signed"] is False and EXPL_RECEIPT["g3_recommendation"] in {"PARTIAL", "NOT_SHOWN"}
    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert state["gates"]["G3"] == "NOT_PASSED"


def test_g3_record_transcribes_the_signed_decision_and_binds_its_basis():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert G3_RECORD["signed_by"] == "RESEARCHER" and G3_RECORD["decision"] == state["gates"]["G3"] == "NOT_PASSED"
    assert G3_RECORD["basis"]["recommendation"] == EXPL_RECEIPT["g3_recommendation"]
    for item in G3_RECORD["basis"].values():
        if isinstance(item, dict):
            assert sha256_file(ROOT / item["path"]) == item["sha256"], item["path"]
    update = G3_RECORD["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / G1_RECORD["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == EXPL_RECEIPT["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and after["Gates!G8"] == "Not passed"


def test_g1_evidence_matches_the_workbook_the_receipts_and_its_basis():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    g1 = yaml.safe_load((ROOT / "configs/protocols/g1-evidence-v1.yaml").read_text(encoding="utf-8"))["g1_evidence"]
    gates = openpyxl.load_workbook(ROOT / "Bang_ke_hoach_SeqLogAD.xlsx")["Gates"]
    assert [c.value for c in gates[6]][:4] == ["G1", "Adaptation Ready", g1["required_evidence"], g1["forbidden_before_pass"]]
    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert g1["decision"] == "PENDING_RESEARCHER" and state["gates"]["G1"] == "PASSED"  # the evidence predates the signature
    for item in g1["basis"].values():
        assert sha256_file(ROOT / item["path"]) == item["sha256"], item["path"]
    # the calibration counts come from the accepted receipt and the preregistered band
    low, high = CAL_SPEC["sanity"]["temporal_split_band"]
    rates = [v for fold in RECEIPT["cal_cs"]["folds"].values() for v in fold["temporal_split_exceedance"].values()]
    assert sum(low <= r <= high for r in rates) == 3 and len(rates) == 8
    assert "STABLE 3/8" in g1["items"]["calibration_tests"]["evidence"]
    buffer = yaml.safe_load((ROOT / "configs/protocols/target-buffer-v1.yaml").read_text(encoding="utf-8"))
    contamination = next(v for v in buffer.values() if isinstance(v, dict) and "contamination" in v)["contamination"]
    assert g1["items"]["contamination_bound"]["bound"] == contamination["declared_bound_fraction"]


def test_g1_record_transcribes_the_signed_decision_on_its_evidence():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert G1_RECORD["signed_by"] == "RESEARCHER" and G1_RECORD["decision"] == state["gates"]["G1"] == "PASSED"
    evidence = G1_RECORD["basis"]["evidence"]
    assert sha256_file(ROOT / evidence["path"]) == evidence["sha256"]
    g1 = yaml.safe_load((ROOT / evidence["path"]).read_text(encoding="utf-8"))["g1_evidence"]
    stated = [next(iter(item)) for item in G1_RECORD["limitations"]]
    assert stated == [next(iter(item)) for item in g1["open_issues"]]  # every open issue is a stated limitation
    update = G1_RECORD["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / EVAL_SPEC["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == G3_RECORD["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is True



# ---------------------------------------------------------------- EVAL-PROTO-001

def test_p4_1_freezes_the_locked_evaluation_before_any_label_and_has_exact_provenance():
    import openpyxl

    from seqlogad.common.checksum import sha256_file
    from seqlogad.protocol.labels import LabelAccessScope

    assert EVAL_SPEC["status"] == "PREREGISTERED" and EVAL_SPEC["selection"]["windows"] == 8192
    assert set(EVAL_SPEC["folds"]) - {"excluded"} == set(CAL_SPEC["folds"])
    assert EVAL_SPEC["methods"]["primary"] == "EQUAL_WEIGHT" and EVAL_SPEC["methods"]["exploratory"] == ["GATE"]
    assert EVAL_SPEC["metrics"]["uncertainty"]["method"] == "PAIRED_CLUSTER_PERCENTILE_BOOTSTRAP"
    assert "scope=FINAL_EVALUATION" in EVAL_SPEC["run"]["labels"] and LabelAccessScope.FINAL_EVALUATION
    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert EVAL_SPEC["gates"] == {g: state["gates"][g] for g in EVAL_SPEC["gates"]}
    update = EVAL_SPEC["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / P41_SIGNATURE["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == G1_RECORD["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False



def test_p4_1_signature_binds_the_frozen_protocol_and_its_workbook_update():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    protocol = P41_SIGNATURE["protocol"]
    assert sha256_file(ROOT / protocol["path"]) == protocol["sha256"]  # any edit needs a new protocol version
    assert P41_SIGNATURE["signed_by"] == "RESEARCHER" and P41_SIGNATURE["payload"] == EVAL_SPEC["signature_payload"]
    update = P41_SIGNATURE["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / P42_RUN["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == EVAL_SPEC["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False



def test_p4_2_run_registry_records_the_locked_run_and_its_single_label_opening():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    assert P42_RUN["labels_opened"] is True and list(P42_RUN["steps"]) == ["A_view", "B_score", "C_predictions",
                                                                          "D_labels_and_metrics"]
    opening, predictions = P42_RUN["receipts"]["D_labels"], P42_RUN["receipts"]["C_predictions"]
    assert opening["scope"] == "FINAL_EVALUATION"  # one opening per fold, after every fold's prediction manifest
    assert set(opening["artifact_json_sha256"]) == set(predictions["prediction_manifest_sha256"])
    update = P42_RUN["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / G4_RECORD["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == P41_SIGNATURE["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False


def test_g4_record_transcribes_the_signed_decision_on_its_hashed_basis():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    state = yaml.safe_load((ROOT / "configs/active-state.yaml").read_text(encoding="utf-8"))["active_state"]
    assert G4_RECORD["signed_by"] == "RESEARCHER" and G4_RECORD["decision"] == state["gates"]["G4"] == "PASSED"
    for item in G4_RECORD["basis"].values():
        assert sha256_file(ROOT / item["path"]) == item["sha256"], item["path"]  # any edit needs a new signature
    claim_map = yaml.safe_load((ROOT / G4_RECORD["basis"]["claim_map"]["path"]).read_text(encoding="utf-8"))["claim_map"]
    assert {"L17", "L18", "L19"} <= {lim["id"] for lim in claim_map["limitations"]}  # the G1 limitations are carried
    update = G4_RECORD["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / P4_STATUS["roadmap_update"]["previous_workbook"]
    assert sha256_file(before_path) == update["from_sha256"] == P42_RUN["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is True


def test_p4_status_update_sets_only_the_p4_task_cells_to_done():
    import openpyxl

    from seqlogad.common.checksum import sha256_file

    state = yaml.safe_load((ROOT / "configs/active-state.yaml")
                           .read_text(encoding="utf-8"))["active_state"]
    assert P4_STATUS["requested_by"] == "RESEARCHER" and P4_STATUS["next_authorized_task"] == state["next_authorized_task"] == "NONE"
    assert all((ROOT / path).is_file() for path in P4_STATUS["evidence"].values())
    update = P4_STATUS["roadmap_update"]
    before_path, after_path = ROOT / update["previous_workbook"], ROOT / "Bang_ke_hoach_SeqLogAD.xlsx"
    assert sha256_file(before_path) == update["from_sha256"] == G4_RECORD["roadmap_update"]["to_sha256"]
    assert sha256_file(after_path) == update["to_sha256"] == state["authoritative_plan"]["sha256"]
    books = [openpyxl.load_workbook(p) for p in (before_path, after_path)]
    before, after = [{f"{s.title}!{c.coordinate}": c.value for s in b for row in s for c in row if c.value is not None}
                     for b in books]
    changed = {k: {"before": before.get(k), "after": after.get(k)}
               for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    assert changed == update["changed_cells"] and update["gate_signature_created"] is False
