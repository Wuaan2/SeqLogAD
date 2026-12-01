"""P4.3-P4.5 metrics (ABL-CS-001, ROB-COLD-001, ROB-CONTAM-001) from the labels of the single EVAL-CS-001 opening.

Reads only the labels that opening stored and predictions hashed before it (DECISION 0: each predictions artifact.json
must equal the SHA-256 its run registry recorded). Nothing is scored again and no label is reopened. Every interval is
the EVAL-PROTO-001 paired cluster bootstrap with the P4.2 clusters, replicates and seed, so the resamples are the P4.2
ones; the unchanged references (EVAL-CS-001 EQUAL_WEIGHT, the full buffer, the clean buffer) must reproduce the P4.2
AP intervals exactly, else the run stops. Each variant is compared with its one-factor reference (CONTAM/COLD: the same
method on the full or clean buffer; ABL: EVAL-CS-001 EQUAL_WEIGHT). Run after `eval_metrics metrics`.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import polars as pl
import yaml

from seqlogad.adaptation.ablation import load_protocol
from seqlogad.adaptation.eval_metrics import (VIEWS, _folder, clusters, paired_bootstrap, point_metrics, sampled_units,
                                              view_scores)
from seqlogad.adaptation.eval_pass import ARTIFACT as EVAL, EVAL_BASE, load_spec
from seqlogad.adaptation.store import AdaptationError, load_artifact, write_artifact
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity.analysis import average_precision, interval

REGISTRY = {"ABL-CS-001": "configs/protocols/p4.3-run-v1.yaml", "ROB-COLD-001": "configs/protocols/p4.4-run-v1.yaml",
            "ROB-CONTAM-001": "configs/protocols/p4.5-run-v1.yaml"}
LEVEL = {"ABL-CS-001": "source", "ROB-COLD-001": "fraction", "ROB-CONTAM-001": "rate"}
COMPONENT = {"MINUS_SEMANTIC": "SEMANTIC_LLAMA", "MINUS_SEQUENCE": "SEQUENCE_LLAMA_REFERENCE",
             "MINUS_GTAT": "GTAT_STRUCTURAL_TEMPORAL", "NO_TARGET_ADAPTATION": "TARGET_ADAPTATION"}
OPTIONAL = ("BASE_SEMANTIC", "BASE_SEQUENCE")
EW = "EQUAL_WEIGHT"


def _ci(samples):
    return {f"ci_{k}": v for k, v in interval(samples).items()}


def hashed_predictions(root, repo_root, artifact, fold_id, stage_c_sha):
    """The artifact's predictions manifest and folder, only if they are the ones its run registry recorded before
    the label step and were built on the stage-C manifest the labels were opened against."""
    manifest = load_artifact(root, f"{artifact}/{fold_id}", "predictions", base=EVAL_BASE)  # re-hashes every file
    folder = Path(root) / EVAL_BASE / artifact / fold_id / "predictions"
    sha = sha256_file(folder / "artifact.json")
    registry = yaml.safe_load((Path(repo_root) / REGISTRY[artifact]).read_text(encoding="utf-8"))
    if next(iter(registry.values()))["receipts"]["predictions"]["artifact_json_sha256"][fold_id] != sha:
        raise AdaptationError(f"{artifact}/{fold_id}: predictions {sha} are not the ones recorded before the label step")
    if manifest["stage_c_predictions_sha256"] != stage_c_sha:
        raise AdaptationError(f"{artifact}/{fold_id}: built on another stage-C prediction manifest")
    return manifest, folder, sha


def aligned(order, units):
    """One method's unit rows in bootstrap order; every sampled unit must be present."""
    frame = order.select("unit_id").join(units.select("unit_id", "score", "status", "alert"), on="unit_id",
                                         how="left", validate="1:1")
    if frame["status"].null_count():
        raise AdaptationError(f"{frame['status'].null_count()} sampled units have no prediction")
    return frame


def compare(y, cluster_of, frames, reference_of, boot):
    """Point metrics of every frame in the three views; AP intervals and paired deltas (variant minus reference)
    in the EXCLUDED view (the primary contrast) on the P4.2 resamples. Frames are keyed (method, level)."""
    rows, arrays, masks, normal = [], {}, {}, ~y
    for key, frame in frames.items():
        status, alerts = frame["status"].to_numpy(), frame["alert"].fill_null(False).to_numpy()
        for view in VIEWS:
            scores, keep = view_scores(frame["score"].fill_null(np.nan).to_numpy(), status, view)
            if view == "EXCLUDED":
                arrays[key], masks[key] = scores, keep
            rows.append({"method": key[0], "level": key[1], "view": view, **point_metrics(scores[keep], y[keep]),
                         "unknown_review_share": float((status != "SCORED").mean()), "alerted_units": int(alerts.sum()),
                         "far_at_threshold": float((alerts & normal).sum() / normal.sum())})
    samples = paired_bootstrap(cluster_of, y, arrays, masks, boot["replicates"], boot["seed"])
    point = {k: average_precision(arrays[k][masks[k]], y[masks[k]]) for k in arrays}
    ci = [{"method": k[0], "level": k[1], "average_precision": point[k], **_ci(samples[k])} for k in arrays]
    deltas = [{"method": k[0], "level": k[1], "reference_method": r[0], "reference_level": r[1], "view": "EXCLUDED",
               "delta_ap": point[k] - point[r], **_ci(samples[k] - samples[r])} for k, r in reference_of.items()]
    return pl.DataFrame(rows), pl.DataFrame(ci), pl.DataFrame(deltas)


def reproduces_p42(p42, ci, pairs):
    """Each (method, level) -> EVAL-CS-001 method whose P4.2 EXCLUDED AP interval must come back exactly."""
    same = lambda a, b: (a is None and b is None) or a == b or (math.isnan(a) and math.isnan(b))
    checks = {}
    for key, method in pairs.items():
        mine = ci.filter((pl.col("method") == key[0]) & (pl.col("level") == key[1])).row(0, named=True)
        theirs = p42.filter((pl.col("method") == method) & (pl.col("view") == "EXCLUDED")).row(0, named=True)
        checks[f"{key[0]}@{key[1]}"] = all(same(mine[c], theirs[c]) for c in ("average_precision", "ci_lower", "ci_upper"))
    if not all(checks.values()):
        raise AdaptationError(f"the unchanged references do not reproduce the P4.2 AP intervals ({checks})")
    return checks


def unit_flags(order, windows, flags, unit_col):
    """Unit flag = any of its sampled windows flagged (HDFS blocks; a BGL unit is its window)."""
    marked = (windows.select("target_rank", pl.col(unit_col).alias("unit_id"))
              .join(flags.select("target_rank", "flag"), on="target_rank", how="left", validate="1:1")
              .group_by("unit_id").agg(pl.col("flag").fill_null(False).any()))
    return order.select("unit_id").join(marked, on="unit_id", how="left", validate="1:1")["flag"].fill_null(False).to_numpy()


def subset_rows(frames, y, subsets, minimum):
    """EXCLUDED-view metrics and FAR at the frozen threshold of each method on each unit subset."""
    rows = []
    for name, inside in subsets.items():
        for method, frame in frames.items():
            scores, keep = view_scores(frame["score"].fill_null(np.nan).to_numpy(), frame["status"].to_numpy(), "EXCLUDED")
            keep = keep & inside
            alerts, normal = frame["alert"].fill_null(False).to_numpy() & inside, ~y & inside
            positives = int(y[keep].sum())
            rows.append({"subset": name, "method": method, "subset_units": int(inside.sum()),
                         **point_metrics(scores[keep], y[keep]),
                         "far_at_threshold": float((alerts & normal).sum() / normal.sum()) if normal.any() else None,
                         "power": "EMPTY" if not inside.any() else
                         "INSUFFICIENT_POWER" if positives < minimum else "SUFFICIENT"})
    return pl.DataFrame(rows)


def contribution(delta_row, positives, minimum):
    """ABL-PROTO-001: a component contributes only if (variant minus reference) lies entirely below 0."""
    if positives < minimum:
        return "INSUFFICIENT_POWER"
    upper = delta_row["ci_upper"]
    return "CONTRIBUTES" if upper is not None and not math.isnan(upper) and upper < 0 else "NOT_SHOWN"


def levels(table, artifact):
    return table.rename({c: c.replace("level", LEVEL[artifact]) for c in table.columns if "level" in c})


def fold_robustness(root, repo_root, fold_id, artifacts=tuple(REGISTRY)):
    """Every P4.3-P4.5 metric of one fold; one write-once metrics artifact per robustness artifact."""
    spec, protocol = load_spec(repo_root), load_protocol(repo_root)
    boot, minimum = spec["metrics"]["uncertainty"], protocol["common"]["minimum_positive_units"]
    labels_manifest, order, y = sampled_units(root, fold_id)
    stage_c_sha = labels_manifest["prediction_manifest_sha256"]
    load_artifact(root, f"{EVAL}/{fold_id}", "metrics", base=EVAL_BASE)  # re-hashes the P4.2 metrics
    p42 = {n: pl.read_parquet(_folder(root, fold_id, "metrics") / f"{n}.parquet") for n in ("ap_intervals", "comparisons")}
    cluster_of = clusters(fold_id, order["unit_id"].to_list())
    positives = int(y.sum())
    eval_units = pl.read_parquet(_folder(root, fold_id, "predictions") / "units.parquet")
    windows = pl.read_parquet(_folder(root, fold_id, "predictions") / "windows.parquet")
    unit_col = "sequence_id" if "HDFS" in fold_id else "window_id"
    common = {"fold_id": fold_id, "stage": "metrics", "labels_sha256": sha256_file(_folder(root, fold_id, "labels") / "artifact.json"),
              "stage_c_predictions_sha256": stage_c_sha, "protocol_sha256": protocol["sha256"],
              "eval_spec_sha256": spec["sha256"], "builder_sha256": sha256_file(Path(__file__)),
              "bootstrap": dict(boot, clusters=int(np.unique(cluster_of).size), view="EXCLUDED"),
              "positive_units": positives, "units": int(y.size),
              "power": "INSUFFICIENT_POWER" if positives < minimum else "SUFFICIENT", "target_labels_read": True}
    out = {}
    for artifact in artifacts:
        manifest, folder, sha = hashed_predictions(root, repo_root, artifact, fold_id, stage_c_sha)
        units = pl.read_parquet(folder / "units.parquet")
        extra, summary = {}, {}
        if artifact == "ABL-CS-001":
            variants = sorted(units["method"].unique().to_list())
            frames = {(EW, EVAL): aligned(order, eval_units.filter(pl.col("method") == EW))}
            frames.update({(v, artifact): aligned(order, units.filter(pl.col("method") == v)) for v in variants})
            reference = {k: (EW, EVAL) for k in frames if k[1] == artifact}
            table, ci, deltas = compare(y, cluster_of, frames, reference, boot)
            checks = reproduces_p42(p42["ap_intervals"], ci, {(EW, EVAL): EW})
            gate = p42["comparisons"].filter((pl.col("comparison") == f"GATE minus {EW}") & (pl.col("view") == "EXCLUDED"))
            summary = {"contribution": {COMPONENT.get(r["method"], r["method"]): contribution(r, positives, minimum)
                                        for r in deltas.iter_rows(named=True)},
                       "gate_minus_equal_weight": dict(gate.row(0, named=True), source=f"{EVAL} metrics (exploratory)"),
                       "optional_variants": {v: "RUN" if v in variants else "NOT_RUN" for v in OPTIONAL}}
        else:
            column = LEVEL[artifact]
            grid = sorted(units[column].unique().to_list())
            base = 1.0 if artifact == "ROB-COLD-001" else 0.0
            methods = sorted(units["method"].unique().to_list())
            frames = {(m, g): aligned(order, units.filter((pl.col("method") == m) & (pl.col(column) == g)))
                      for m in methods for g in grid}
            reference = {(m, g): (m, base) for m, g in frames if g != base}
            table, ci, deltas = compare(y, cluster_of, frames, reference, boot)
            checks = reproduces_p42(p42["ap_intervals"], ci, {(m, base): m for m in methods})
            key = "fractions" if artifact == "ROB-COLD-001" else "rates"
            summary = {"per_level": {str(g): {"readiness": manifest[key][str(g)]["readiness"]["state"],
                                              "failure_log": manifest[key][str(g)]["failure_log"]} for g in grid}}
            eval_frames = {m: aligned(order, eval_units.filter(pl.col("method") == m)) for m in methods}
            if artifact == "ROB-COLD-001":
                full = ci.filter((pl.col("method") == EW) & (pl.col("level") == base)).row(0, named=True)
                overlap = [r["level"] for r in ci.filter(pl.col("method") == EW).sort("level").iter_rows(named=True)
                           if r["ci_lower"] <= full["ci_upper"] and r["ci_upper"] >= full["ci_lower"]]
                summary["readiness_threshold"] = {"fraction": overlap[0] if overlap else None,
                                                  "rule": protocol["cold_start"]["readiness_threshold"]}
                unseen = pl.read_parquet(folder / "unseen.parquet")
                subsets = {}
                for flag in ("unseen_template", "unseen_service"):
                    inside = unit_flags(order, windows, unseen.select("target_rank", pl.col(flag).alias("flag")), unit_col)
                    subsets[flag.upper()], subsets[flag.replace("unseen", "seen").upper()] = inside, ~inside
                extra["unseen"] = subset_rows(eval_frames, y, subsets, minimum)
                summary["unseen_scenario"] = dict(manifest["unseen_scenario"], unit_rule="unit flag = any sampled window flagged")
            else:
                drift = windows.select("target_rank", (pl.col("drift_state") == "DRIFT_REVIEW").alias("flag"))
                inside = unit_flags(order, windows, drift, unit_col)
                extra["controlled_drift"] = subset_rows({EW: eval_frames[EW]}, y,
                                                        {"DRIFT_REVIEW": inside, "IN_REFERENCE": ~inside}, minimum)
                summary["realised_contamination"] = labels_manifest["burn_in_counts"]
                summary["view"] = manifest["view"]
        summary["primary_contrasts"] = [r for r in deltas.iter_rows(named=True)
                                        if artifact == "ABL-CS-001" or r["method"] == EW]
        record = dict(common, artifact_id=artifact, predictions_sha256=sha, reproduces_p4_2=checks, summary=summary)
        write_artifact(root, f"{artifact}/{fold_id}", "metrics",
                       {"metrics": levels(table, artifact), "ap_intervals": levels(ci, artifact),
                        "comparisons": levels(deltas, artifact), **extra}, record, base=EVAL_BASE)
        out[artifact] = {"reproduces_p4_2": checks, **summary}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--fold", action="append", required=True)
    parser.add_argument("--artifact", action="append", choices=list(REGISTRY), help="default: all three")
    args = parser.parse_args()
    for fold in args.fold:
        result = fold_robustness(args.root, args.repo_root, fold, tuple(args.artifact or REGISTRY))
        print(json.dumps({fold: result}, indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
