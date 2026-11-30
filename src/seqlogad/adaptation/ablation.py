"""ABL-CS-001 (P4.3): the label-free predictions of ABL-PROTO-001, written once per fold before any label is opened.

Spec: configs/protocols/p4.3-p4.5-prereg-v1.yaml (ablation). Each variant changes one factor of the EVAL-CS-001
EQUAL_WEIGHT reference and reuses the stage-B expert scores of the evaluation windows:

* MINUS_<expert> fuses the other three experts (quorum 2); its threshold is the EXPL-CS-001 rule (q99 of its own fused
  score on the burn-in buffer).
* NO_TARGET_ADAPTATION keeps the four experts but fits the CAL-CS-001 anchors and the q99 threshold on the seed-42
  DIV-P2-001 held-out source evidence of the fold (same checkpoints) instead of the target buffer.

Before any variant, the same functions rebuild the four-expert reference and must reproduce the stage-C EQUAL_WEIGHT
scores and the EXPL-CS-001 threshold exactly. No label is read; predictions are hashed by store.write_artifact.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import polars as pl
import yaml

from seqlogad.adaptation import baselines, calibration, uncertainty
from seqlogad.adaptation.eval_pass import ARTIFACT as EVAL, EVAL_BASE
from seqlogad.adaptation.eval_predict import environment, unit_predictions
from seqlogad.adaptation.explanation import DIV_REPORT, threshold
from seqlogad.adaptation.store import ADAPT_ROOT, AdaptationError, load_artifact, write_artifact
from seqlogad.common.checksum import sha256_file

PROTOCOL = "configs/protocols/p4.3-p4.5-prereg-v1.yaml"
ARTIFACT = "ABL-CS-001"
EXPERTS = ("SEMANTIC_LLAMA", "SEQUENCE_LLAMA_REFERENCE", "SEQUENCE_LIGHTWEIGHT", "GTAT_STRUCTURAL_TEMPORAL")
MINUS = {"MINUS_SEMANTIC": "SEMANTIC_LLAMA", "MINUS_SEQUENCE": "SEQUENCE_LLAMA_REFERENCE",
         "MINUS_GTAT": "GTAT_STRUCTURAL_TEMPORAL"}
STATE_COLUMNS = ("expert_id", "target_rank", "expert_state", "reason", "score_calibrated")


def load_protocol(repo_root):
    spec = yaml.safe_load((Path(repo_root) / PROTOCOL).read_text(encoding="utf-8"))
    spec = spec["robustness_preregistration"]
    if spec["status"] != "PREREGISTERED" or set(spec["ablation"]["variants"]) != set(MINUS) | {
            "NO_TARGET_ADAPTATION", "GATE_MINUS_EQUAL_WEIGHT"}:
        raise AdaptationError("ABL-PROTO-001 changed")
    return dict(spec, sha256=sha256_file(Path(repo_root) / PROTOCOL))


def fused(states, experts, quorum):
    """EQUAL_WEIGHT rows (target_rank, score, status, reason) over a subset of experts."""
    rows = baselines.fusion_predictions(states.filter(pl.col("expert_id").is_in(list(experts))).select(*STATE_COLUMNS),
                                        quorum)
    return rows.filter(pl.col("baseline_id") == "EQUAL_WEIGHT").select(
        "target_rank", pl.col("score_raw").alias("score"), "status", "reason")


def q99(rows):
    return threshold(rows.filter(pl.col("status") == "SCORED")["score"].to_numpy())


def recalibrated(frame, entries):
    """States of raw expert rows (expert_id, target_rank, status, score_raw) under other CAL-CS-001 anchors."""
    parts = []
    for (expert,), part in frame.group_by("expert_id", maintain_order=True):
        entry = entries[expert]
        pairs = [uncertainty.expert_state(s, entry["status"]) for s in part["status"]]
        parts.append(part.select("expert_id", "target_rank").with_columns(
            pl.Series("expert_state", [p[0] for p in pairs]), pl.Series("reason", [p[1] for p in pairs], dtype=pl.String),
            pl.Series("score_calibrated", calibration.calibrate(entry, part["score_raw"].to_list()), dtype=pl.Float64)))
    return pl.concat(parts)


def source_reference(repo_root, source_root, fold_id):
    """Seed-42 DIV-P2-001 held-out source envelopes of the fold, checked against the DIV-P2-001 report."""
    inputs = json.loads((Path(repo_root) / DIV_REPORT).read_text(encoding="utf-8"))["inputs"][fold_id]
    rows, digests = [], {}
    for expert in EXPERTS:
        path = Path(source_root) / fold_id / f"{expert}.jsonl"
        digests[expert] = sha256_file(path)
        if digests[expert] != inputs[expert]["sha256"]:
            raise AdaptationError(f"{fold_id}: {path} is not the evidence DIV-P2-001 analysed")
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    frame = pl.DataFrame({"expert_id": [r["expert_id"] for r in rows], "status": [r["status"] for r in rows],
                          "target_record_id": [r["target_record_id"] for r in rows],
                          "score_raw": [r["score_raw"] for r in rows]}, schema_overrides={"score_raw": pl.Float64})
    keys = {k: i for i, k in enumerate(sorted(frame["target_record_id"].unique().to_list()))}  # records of several sources
    return frame.with_columns(pl.col("target_record_id").replace_strict(keys, return_dtype=pl.Int64).alias("target_rank")), digests


def build_ablation(root, repo_root, source_root, fold_id):
    spec = load_protocol(repo_root)
    stage_c = load_artifact(root, f"{EVAL}/{fold_id}", "predictions", base=EVAL_BASE)  # re-hashes stage C
    folder = Path(root) / EVAL_BASE / EVAL / fold_id / "predictions"
    cal, unc = load_artifact(root, "CAL-CS-001", fold_id), load_artifact(root, "UNC-CS-001", fold_id)
    quorum = unc["quorum"]
    eval_states = pl.read_parquet(folder / "expert_states.parquet")
    buffer_states = baselines._buffer_states(root, fold_id, unc, cal)
    reference = pl.read_parquet(folder / "predictions.parquet").filter(pl.col("method") == "EQUAL_WEIGHT").sort("target_rank")
    expl = dict(pl.read_parquet(Path(root) / ADAPT_ROOT / "EXPL-CS-001" / fold_id / "methods.parquet")
                .select("method", "threshold").iter_rows())

    # the four-expert rebuild must reproduce stage C before any variant is trusted
    full, full_limit = fused(eval_states, EXPERTS, quorum).sort("target_rank"), q99(fused(buffer_states, EXPERTS, quorum))
    if full_limit != expl["EQUAL_WEIGHT"] or full["status"].to_list() != reference["status"].to_list() \
            or not full["score"].equals(reference["score"]):
        raise AdaptationError(f"{fold_id}: the rebuilt EQUAL_WEIGHT does not reproduce stage C")

    variants, limits = {}, {}
    for name, removed in MINUS.items():
        kept = [e for e in EXPERTS if e != removed]
        variants[name], limits[name] = fused(eval_states, kept, quorum), q99(fused(buffer_states, kept, quorum))

    cal_spec = calibration.load_spec(repo_root)
    source, digests = source_reference(repo_root, source_root, fold_id)
    anchors = {}
    for (expert,), part in source.group_by("expert_id", maintain_order=True):
        scores, _, _ = calibration.reference_rows(part)
        anchors[expert] = calibration.fit(scores, cal_spec)
    raw = eval_states.select("expert_id", "target_rank", "status", "score_raw")
    variants["NO_TARGET_ADAPTATION"] = fused(recalibrated(raw, anchors), EXPERTS, quorum)
    limits["NO_TARGET_ADAPTATION"] = q99(fused(recalibrated(source.select("expert_id", "target_rank", "status", "score_raw"),
                                                            anchors), EXPERTS, quorum))

    windows = pl.read_parquet(folder / "windows.parquet")
    predictions = (pl.concat([rows.with_columns(pl.lit(name).alias("method"), pl.lit(limits[name]).alias("threshold"))
                              for name, rows in variants.items()], how="diagonal")
                   .with_columns(((pl.col("status") == "SCORED") & (pl.col("score") > pl.col("threshold")))
                                 .fill_null(False).alias("alert"))
                   .join(windows.select("target_rank", "window_id", "sequence_id", "target_effective_ts"),
                         on="target_rank", how="left", validate="m:1")
                   .select("method", "target_rank", "window_id", "target_effective_ts", "score", "status", "reason",
                           "threshold", "alert", "sequence_id")
                   .sort("method", "target_rank"))
    if predictions.group_by("method").len()["len"].to_list() != [windows.height] * len(variants):
        raise AdaptationError(f"{fold_id}: a variant does not cover every evaluation window")
    unit_col = "sequence_id" if stage_c["target_architecture"] == "ARCH-HDFS" else "window_id"
    units = unit_predictions(predictions.drop("sequence_id"), windows.select("target_rank", pl.col(unit_col).alias("unit_id")))

    summary = (predictions.group_by("method").agg(
        (pl.col("status") == "SCORED").sum().alias("scored"), (pl.col("status") != "SCORED").sum().alias("unknown_review"),
        pl.col("alert").sum().alias("alerts"), pl.col("threshold").first()).sort("method").to_dicts())
    manifest = {
        "artifact_id": ARTIFACT, "stage": "P4.3_predictions", "fold_id": fold_id,
        "target_architecture": stage_c["target_architecture"], "protocol_sha256": spec["sha256"],
        "stage_c_predictions_sha256": sha256_file(folder / "artifact.json"),
        "inputs_sha256": {n: sha256_file(Path(root) / ADAPT_ROOT / n / fold_id / "artifact.json")
                          for n in ("CAL-CS-001", "UNC-CS-001", "EXPL-CS-001")},
        "source_evidence_sha256": digests, "quorum": quorum,
        "source_anchors": {e: {k: a[k] for k in ("status", "n_reference", "low", "high")} for e, a in anchors.items()},
        "reproduction_checks": {"equal_weight_scores_exact": True, "equal_weight_threshold": full_limit},
        "variants": summary,
        "optional_variants": "BASE_SEMANTIC and BASE_SEQUENCE are not in this artifact; they need a GPU pass "
                             "before the label step, else NOT_RUN",
        "environment": environment(), "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions", {"predictions": predictions.drop("sequence_id"),
                   "units": units}, manifest, base=EVAL_BASE)
    return {k: manifest[k] for k in ("reproduction_checks", "source_anchors", "variants")}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--source-evidence-root", required=True, help="Phase 2/P2.6_Diversity/evidence (seed 42)")
    parser.add_argument("--fold", action="append", required=True)
    args = parser.parse_args()
    for fold_id in args.fold:
        print(json.dumps({fold_id: build_ablation(args.root, args.repo_root, args.source_evidence_root, fold_id)},
                         indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
