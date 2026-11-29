"""EXPL-CS-001 (P3.8): the G3 evidence and the alert explanation contract.

Spec: configs/protocols/expl-cs-v1.yaml, frozen before the FUS-GATE-001 gate was trained. Every method's alert
threshold is the 99th percentile of its own score on the burn-in buffer. The G3 evidence cites DIV-P2-001 for equal
weight against the singles, reads the gate's synthetic held-out report, and adds label-free false-alert, stability and
complementarity checks. No label is read. The agent recommends; the researcher signs G3.
"""
from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

import numpy as np
import polars as pl
from scipy.stats import spearmanr

from seqlogad.adaptation import baselines
from seqlogad.adaptation.gate import FAMILIES, FAMILY_OF
from seqlogad.adaptation.store import (ADAPT_ROOT, AdaptationError, load_artifact, load_frozen_memory, memory_table,
                                       write_artifact)
from seqlogad.adaptation.store import load_spec as _load_spec
from seqlogad.common.checksum import sha256_file

SPEC = "configs/protocols/expl-cs-v1.yaml"
ARTIFACT = "EXPL-CS-001"
DIV_REPORT = "docs/reports/DIV-P2-001.json"
SINGLES = ["SINGLE_SEMANTIC_LLAMA", "SINGLE_SEQUENCE_LLAMA_REFERENCE", "SINGLE_SEQUENCE_LIGHTWEIGHT",
           "SINGLE_GTAT_STRUCTURAL_TEMPORAL"]
FIELDS = ("method", "fold_id", "target_record_id", "state", "score", "threshold", "weights", "contributions",
          "top_expert", "evidence", "localisation", "abstain_reason")
TOLERANCE = 0.005  # the preregistered allowance on the gate's second-half alert rate


def load_spec(repo_root):
    spec = _load_spec(repo_root, SPEC, "expl_cs")
    if spec["threshold"]["rule"] != "BUFFER_Q99_PER_METHOD" or tuple(spec["explanation"]["fields"]) != FIELDS:
        raise AdaptationError("EXPL-CS-001 rule changed")
    return spec


# ---------------------------------------------------------------- thresholds and label-free checks

def threshold(scores):
    return float(np.quantile(np.asarray(scores, dtype=np.float64), 0.99))


def second_half_rate(frame):
    """Alert rate on the later half of a method's SCORED windows, with the threshold of the earlier half."""
    values = frame.sort("target_rank")["score"].to_numpy()
    half = values.size // 2
    return float((values[half:] > threshold(values[:half])).mean())


def complementarity(singles, thresholds):
    """Spearman rho, alert-set Jaccard and disagreement between every pair of singles, on windows both scored."""
    rows = []
    for a, b in combinations(SINGLES, 2):
        pair = singles[a].join(singles[b], on="target_rank", suffix="_b")
        x, y = pair["score"].to_numpy(), pair["score_b"].to_numpy()
        alert_a, alert_b = x > thresholds[a], y > thresholds[b]
        union = int((alert_a | alert_b).sum())
        rows.append({"pair": f"{a}|{b}", "windows": pair.height, "spearman_rho": float(spearmanr(x, y).statistic),
                     "alert_jaccard": float((alert_a & alert_b).sum() / union) if union else None,
                     "disagreement": float((alert_a != alert_b).mean())})
    return rows


def recommendation(per_fold):
    """The preregistered G3 recommendation (capped at PARTIAL); the researcher signs G3."""
    ok = all(f["gate_cells_at_least_equal_weight"] == f["gate_cells"]
             and f["second_half_alert_rate"]["GATE"] <= f["second_half_alert_rate"]["EQUAL_WEIGHT"] + TOLERANCE
             for f in per_fold.values())
    return "PARTIAL" if ok else "NOT_SHOWN"


# ---------------------------------------------------------------- explanations

def _pass_evidence(pass_root, fold_id, expert, digest):
    """unit_id -> evidence items of the expert's buffer envelopes, accepted only if they are what memory binds."""
    path = Path(pass_root) / fold_id / f"{expert}.jsonl"
    if sha256_file(path) != digest:
        raise AdaptationError(f"{path} is not the buffer pass the frozen memory binds")
    return {e["unit_id"]: e["evidence"] for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


def explain(method, fold_id, target_rank, record_ids, state, score, limit, weights, calibrated, evidence, reasons):
    """One EXPL-CS-001 record. weights and calibrated map each SCORED expert to its weight and calibrated score."""
    contributions = {e: weights[e] * calibrated[e] for e in weights}
    top = max(contributions, key=contributions.get) if contributions else None
    return {"method": method, "fold_id": fold_id, "target_record_id": record_ids[-1], "state": state,
            "score": score, "threshold": limit, "weights": json.dumps(weights, sort_keys=True),
            "contributions": json.dumps(contributions, sort_keys=True), "top_expert": top,
            "evidence": json.dumps(evidence.get(top) or [] if top else []),
            "localisation": json.dumps({"target_rank": target_rank, "record_ids": record_ids}),
            "abstain_reason": None if state == "ALERT" else "QUORUM: " + ", ".join(f"{e}={r}" for e, r in sorted(reasons.items()))}


def validate(record):
    """Raise AdaptationError unless the record satisfies the EXPL-CS-001 contract."""
    if set(record) != set(FIELDS):
        raise AdaptationError(f"explanation fields {sorted(record)}")
    weights, contributions = json.loads(record["weights"]), json.loads(record["contributions"])
    localisation = json.loads(record["localisation"])
    if record["state"] == "ALERT":
        if abs(sum(weights.values()) - 1) > 1e-6 or record["abstain_reason"] is not None:
            raise AdaptationError(f"{record['target_record_id']}: weights do not sum to 1 or a reason on an ALERT")
        if record["top_expert"] != max(contributions, key=contributions.get) or not json.loads(record["evidence"]):
            raise AdaptationError(f"{record['target_record_id']}: top expert or evidence wrong")
    elif record["state"] != "UNKNOWN_REVIEW" or not record["abstain_reason"]:
        raise AdaptationError(f"{record['target_record_id']}: unknown state or missing abstain reason")
    if localisation["record_ids"][-1] != record["target_record_id"] \
            or not record["target_record_id"].endswith(f":{localisation['target_rank']}"):
        raise AdaptationError(f"{record['target_record_id']}: localisation does not match")
    return record


def _weights(method, scored, gate_row):
    """Per SCORED expert: EQUAL_WEIGHT 1/k; GATE the family weight split equally over the family's SCORED experts."""
    if method == "EQUAL_WEIGHT":
        return {e: 1 / len(scored) for e in scored}
    by_family = {f: [e for e in scored if FAMILY_OF[e] == f] for f in FAMILIES}
    return {e: float(gate_row[f"weight_{FAMILY_OF[e]}"]) / len(by_family[FAMILY_OF[e]]) for e in scored}


# ---------------------------------------------------------------- build

def fold_inputs(root, fold_id):
    """Method scores (SCORED buffer windows), gate rows, expert states with calibrated scores, and window records."""
    memory, manifests = load_frozen_memory(root, fold_id)
    base, gate = load_artifact(root, "FUS-BASE-001", fold_id), load_artifact(root, "FUS-GATE-001", fold_id)
    cal, unc = load_artifact(root, "CAL-CS-001", fold_id), load_artifact(root, "UNC-CS-001", fold_id)
    if {a["memory_sha256"] for a in (base, gate, cal, unc)} != {memory["sha256"]}:
        raise AdaptationError(f"{fold_id}: an input artifact was built on another memory")
    folder = Path(root) / ADAPT_ROOT
    predictions = pl.read_parquet(folder / "FUS-BASE-001" / fold_id / "predictions.parquet")
    gate_rows = pl.read_parquet(folder / "FUS-GATE-001" / fold_id / "buffer_predictions.parquet")
    methods = {b: predictions.filter((pl.col("baseline_id") == b) & (pl.col("status") == "SCORED"))
               .select("target_rank", pl.col("score_raw").alias("score"))
               for b in predictions["baseline_id"].unique().sort()}
    methods["GATE"] = gate_rows.filter(pl.col("status") == "SCORED").select("target_rank", pl.col("score").cast(pl.Float64))
    states = baselines._buffer_states(root, fold_id, unc, cal)
    windows = memory_table(root, fold_id, "statistics", "windows").select("target_rank", "context_ranks")
    return memory, manifests, (base, gate, cal, unc), methods, predictions, gate_rows, states, windows


def build_explanations(root, repo_root, pass_root, folds=None):
    """Thresholds, G3 evidence and explanations per fold; the G3 recommendation spans both folds."""
    spec = load_spec(repo_root)
    division = json.loads((Path(repo_root) / DIV_REPORT).read_text(encoding="utf-8"))
    built, evidence_by_fold = {}, {}
    for fold_id in folds or spec["folds"]:
        memory, manifests, (base, gate, cal, unc), methods, predictions, gate_rows, states, windows = fold_inputs(root, fold_id)
        architecture = memory["memory_key"].split("/")[1]
        thresholds = {m: threshold(f["score"].to_numpy()) for m, f in methods.items()}
        method_table = pl.DataFrame([{"method": m, "scored": f.height, "threshold": thresholds[m],
                                      "alerts": int((f["score"] > thresholds[m]).sum()),
                                      "second_half_alert_rate": second_half_rate(f)} for m, f in methods.items()])
        held = gate["held_out"]
        cells = [r for r in held if r["GATE"] is not None and r["EQUAL_WEIGHT"] is not None]
        spread = {mut: float(max(r["GATE"] for r in held if r["mutation"] == mut)
                             - min(r["GATE"] for r in held if r["mutation"] == mut))
                  for mut in sorted({r["mutation"] for r in held})}
        source, labeled = next(iter(division["folds"][fold_id]["labeled"].items()))
        combined = labeled["combinations"]["ALL_FOUR"]
        evidence_by_fold[fold_id] = {
            "gate_cells": len(cells), "gate_cells_at_least_equal_weight": sum(r["GATE"] >= r["EQUAL_WEIGHT"] for r in cells),
            "second_half_alert_rate": dict(method_table.select("method", "second_half_alert_rate").iter_rows()),
            "episode_spread_of_gate_auroc": spread,
            "equal_weight_vs_singles": {"source": source, "best_single": labeled["best_single"],
                                        "delta_ap_vs_best": combined["delta_ap_vs_best"], "delta_ci": combined["delta_ci"]},
        }
        # explanations: every ALERT or UNKNOWN_REVIEW window of EQUAL_WEIGHT and GATE
        digests = manifests["prototypes"]["pass_receipts"]
        evidence = {e: _pass_evidence(pass_root, fold_id, e, digests[e]["evidence_sha256"]) for e in digests}
        by_window = {}
        for expert, rank, unit, state, reason, value in states.select(
                "expert_id", "target_rank", "unit_id", "expert_state", "reason", "score_calibrated").iter_rows():
            by_window.setdefault(rank, []).append((expert, unit, state, reason, value))
        context = dict(windows.iter_rows())
        gate_by_rank = {r["target_rank"]: r for r in gate_rows.iter_rows(named=True)}
        fused = {"EQUAL_WEIGHT": predictions.filter(pl.col("baseline_id") == "EQUAL_WEIGHT"), "GATE": gate_rows}
        records = []
        for method in spec["explanation"]["methods"]:
            frame = fused[method].rename({"score_raw": "score"}) if method == "EQUAL_WEIGHT" else fused[method]
            for rank, score, status in frame.select("target_rank", "score", "status").iter_rows():
                alert = status == "SCORED" and score > thresholds[method]
                if not alert and status == "SCORED":
                    continue
                experts = by_window[rank]
                scored = [e for e, _, s, _, _ in experts if s == "SCORED"]
                record_ids = [f"{architecture}:{r}" for r in [*context[rank], rank]]
                records.append(validate(explain(
                    method, fold_id, rank, record_ids, "ALERT" if alert else "UNKNOWN_REVIEW",
                    float(score) if alert else None, thresholds[method],
                    _weights(method, scored, gate_by_rank.get(rank)) if alert else {},
                    {e: v for e, _, s, _, v in experts if s == "SCORED"},
                    {e: evidence[e].get(u) for e, u, s, _, _ in experts if s == "SCORED"},
                    {e: r for e, _, s, r, _ in experts if s != "SCORED"})))
        explanations = pl.DataFrame(records, schema={k: (pl.Float64 if k in ("score", "threshold") else pl.String)
                                                     for k in FIELDS})
        pairs = complementarity({m: methods[m] for m in SINGLES}, thresholds)
        built[fold_id] = (memory, (base, gate, cal, unc), method_table, explanations, pairs)
    g3 = recommendation(evidence_by_fold)
    report = {}
    for fold_id, (memory, (base, gate, cal, unc), method_table, explanations, pairs) in built.items():
        hashes = {name: sha256_file(Path(root) / ADAPT_ROOT / name / fold_id / "artifact.json")
                  for name in ("FUS-BASE-001", "FUS-GATE-001", "UNC-CS-001", "CAL-CS-001")}
        manifest = {"artifact_id": ARTIFACT, "fold_id": fold_id, "memory_key": memory["memory_key"],
                    "memory_sha256": memory["sha256"], "inputs_sha256": hashes,
                    "div_report_sha256": sha256_file(Path(repo_root) / DIV_REPORT), "spec_sha256": spec["sha256"],
                    "builder_sha256": sha256_file(Path(__file__)), "threshold_rule": spec["threshold"]["rule"],
                    "g3_evidence": evidence_by_fold[fold_id], "g3_recommendation": g3, "g3_signed_by_agent": False,
                    "explanations": dict(explanations.group_by("method", "state").len()
                                         .select(pl.concat_str("method", "state", separator="/"), "len").iter_rows()),
                    "explanations_validated": explanations.height, "gate_mode": "EXPLORATORY",
                    "target_labels_read": False, "source_labels_read": False}
        write_artifact(root, ARTIFACT, fold_id, {"methods": method_table, "explanations": explanations,
                                                 "complementarity": pl.DataFrame(pairs)}, manifest)
        report[fold_id] = {"g3_evidence": evidence_by_fold[fold_id], "methods": method_table.to_dicts(),
                           "explanations": manifest["explanations"]}
    report["g3_recommendation"] = g3
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="freeze EXPL-CS-001 (G3 evidence and explanations) per fold")
    build.add_argument("--root", required=True, help="folder holding data/processed/memory")
    build.add_argument("--repo-root", required=True)
    build.add_argument("--pass-root", required=True, help="P3.2 buffer_pass folder holding <fold>/<EXPERT>.jsonl")
    args = parser.parse_args()
    print(json.dumps(build_explanations(args.root, args.repo_root, args.pass_root), indent=2, default=str))


if __name__ == "__main__":
    main()
