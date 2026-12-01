"""EVAL-CS-001 (P4.2) stage D: the one label opening per fold, then the metrics of EVAL-PROTO-001.

`open` reads the target labels once per fold through seqlogad.protocol.labels.open_labels (scope FINAL_EVALUATION),
only after the stage-C prediction manifest exists; it keeps the TARGET_EVALUATION units and their incidents, plus the
burn-in label counts CONTAM-PROTO-001 needs (counts only, no per-unit burn-in label), and writes them once with the
prediction-manifest hash and the label-access audit line. A second opening is refused. `metrics`
reads only those stored labels and the stage-C predictions: AP (primary), PR-AUC, AUROC, FAR at the frozen threshold
and at recall 0.5/0.8, time to detect (an upper bound set by the sampling), latency, abstention (three views and
risk-coverage), drift share, and the paired cluster-bootstrap intervals. Nothing is scored again.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import polars as pl

from seqlogad.adaptation.eval_pass import ARTIFACT, EVAL_BASE, PARTITION, load_spec
from seqlogad.adaptation.store import AdaptationError, load_artifact, write_artifact
from seqlogad.adaptation.uncertainty import REVIEW, risk_coverage
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity.analysis import auroc, average_precision, far_at_recall, interval
from seqlogad.protocol.labels import LABEL_ACCESS_LOG, LabelAccessScope, open_labels

VIEWS = ("EXCLUDED", "COUNTED_AS_ALERT", "COUNTED_AS_NORMAL")
SINGLES = ("SINGLE_SEMANTIC_LLAMA", "SINGLE_SEQUENCE_LLAMA_REFERENCE", "SINGLE_SEQUENCE_LIGHTWEIGHT",
           "SINGLE_GTAT_STRUCTURAL_TEMPORAL")
BASELINES = ("TRANSFORMER_ENCODER", "ISOLATION_FOREST")
ORACLE = "ORACLE_BEST_SINGLE"
COVERAGE = (1.0, 0.95, 0.9, 0.8)


def _folder(root, fold_id, stage):
    return Path(root) / EVAL_BASE / ARTIFACT / fold_id / stage


# ---------------------------------------------------------------- label opening (once per fold)

def hdfs_blocks(root, target):
    """gid -> block id, assigned in raw file order exactly as the stream's group index (no label is read)."""
    from seqlogad.graph.prepare import declared_files
    from seqlogad.protocol.architectures import ADAPTERS, ARCHITECTURES

    arch = ARCHITECTURES[target]
    sessions = {}
    for path, rel in declared_files(target, Path(root) / arch.raw_root):
        with path.open("rb") as handle:
            for number, line in enumerate(handle, 1):
                session = ADAPTERS[arch.adapter](line, rel, number).session_id
                if session is not None:
                    sessions.setdefault(session, len(sessions))
    return {gid: block for block, gid in sessions.items()}


def bgl_lines(root, target):
    """rank -> 1-based raw line number of the single BGL file (no label is read)."""
    from seqlogad.graph.prepare import _scan, declared_files
    from seqlogad.protocol.architectures import ADAPTERS, ARCHITECTURES

    arch = ARCHITECTURES[target]
    files = declared_files(target, Path(root) / arch.raw_root)
    if len(files) != 1:
        raise AdaptationError(f"{target}: expected one raw file, found {len(files)}")
    scanned, _ = _scan(files, ADAPTERS[arch.adapter])
    return scanned.select("rank", (pl.col("file_position") + 1).alias("line"))


def runs(labels):
    """Maximal runs of consecutive anomalous records in rank order: (first_index, last_index) into the array."""
    y = np.asarray(labels, bool)
    edges = np.diff(np.r_[0, y.astype(np.int8), 0])
    return list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1) - 1))


REASON = "EVAL-CS-001 P4.2 locked evaluation ({}) and CONTAM-PROTO-001 burn-in label counts"


def burn_in_counts(early_labels, buffer_labels, unit):
    """Label counts only (CONTAM-PROTO-001, DECISION 8): the EARLY segment's units and the buffer windows' targets.
    Each input holds 1 (anomalous), 0 (normal) or -1 (no label)."""
    def count(values):
        values = np.asarray(values)
        known, positive = int((values >= 0).sum()), int((values == 1).sum())
        return {"total": int(values.size), "positive": positive, "unlabelled": int(values.size) - known,
                "positive_share": positive / known if known else None}
    return {"early_segment": dict(count(early_labels), unit=unit), "buffer_window_targets": count(buffer_labels)}


def open_fold_labels(root, repo_root, fold_id, opener=open_labels):
    """Open the fold's target labels once, after the prediction manifest; keep TARGET_EVALUATION units and the
    burn-in label counts of CONTAM-PROTO-001; write once."""
    from seqlogad.adaptation.store import memory_table
    from seqlogad.protocol.chronology import SEG_EARLY, SEG_LATE, SEG_MID, load_stream_frame
    from seqlogad.sequence.prepare import _sequence_id

    spec = load_spec(repo_root)
    predictions = load_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions", base=EVAL_BASE)  # re-hashes stage C
    manifest_sha = sha256_file(_folder(root, fold_id, "predictions") / "artifact.json")
    target = predictions["target_architecture"]
    audit = Path(root) / LABEL_ACCESS_LOG
    opened = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()] if audit.exists() else []
    if _folder(root, fold_id, "labels").exists() or any(
            e["architecture_id"] == target and e["scope"] == "FINAL_EVALUATION" for e in opened):
        raise AdaptationError(f"{fold_id}: the target labels were already opened; they are opened once")
    stream = load_stream_frame(root, target).select("rank", "effective_ts", "gid", "segment").sort("rank")
    frame = stream.filter(pl.col("segment").is_in([SEG_MID, SEG_LATE])).drop("segment")
    buffer_ranks = memory_table(root, fold_id, "statistics", "windows")["target_rank"]
    if target == "ARCH-HDFS":
        from seqlogad.protocol.chronology import stream_directory

        blocks = hdfs_blocks(root, target)
        index = json.loads((stream_directory(root, target) / "stream-index.json").read_text(encoding="utf-8"))
        if len(blocks) != index["grouping_units_declared"]:
            raise AdaptationError(f"{target}: {len(blocks)} blocks scanned, the stream declares {index['grouping_units_declared']}")
        reason = f"{REASON.format(spec['id'])}; prediction manifest {manifest_sha}"
        label = dict(opener(root, target, scope=LabelAccessScope.FINAL_EVALUATION, reason=reason))
        early = (stream.filter(pl.col("gid") >= 0).group_by("gid")
                 .agg((pl.col("segment") == SEG_EARLY).all().alias("early")).filter(pl.col("early"))["gid"])
        buffer_gids = pl.DataFrame({"rank": buffer_ranks}).join(stream.select("rank", "gid"), on="rank", how="left")["gid"]
        block_label = lambda gids: np.array([int(label[blocks[g]]) if g is not None and g >= 0 else -1 for g in gids])
        burn_in = burn_in_counts(block_label(early.to_list()), block_label(buffer_gids.to_list()),
                                 "HDFS_BLOCK_WHOLLY_IN_EARLY")
        units = (frame.filter(pl.col("gid") >= 0).group_by("gid")
                 .agg(pl.len().alias("records"), pl.col("effective_ts").min().alias("first_ts"),
                      pl.col("effective_ts").max().alias("last_ts"))
                 .sort("gid"))
        ids = [blocks[g] for g in units["gid"].to_list()]
        units = units.with_columns(pl.Series("block_id", ids),
                                   pl.Series("unit_id", [_sequence_id(target, PARTITION, f"G{g}") for g in units["gid"]]),
                                   pl.Series("label", [label[b] for b in ids], dtype=pl.Boolean))
        incidents = units.filter(pl.col("label")).select(pl.col("unit_id").alias("incident_id"), "first_ts", "last_ts")
        tables = {"units": units, "incidents": incidents}
    else:
        line_of = bgl_lines(root, target)
        lines = frame.join(line_of, on="rank", how="left", validate="1:1")
        reason = f"{REASON.format(spec['id'])}; prediction manifest {manifest_sha}"
        by_line = np.zeros(int(line_of["line"].max()) + 1, dtype=np.int8) - 1
        for unit, value in opener(root, target, scope=LabelAccessScope.FINAL_EVALUATION, reason=reason):
            number = int(unit.rsplit(":", 1)[1])
            if number < by_line.size:
                by_line[number] = value
        early_lines = stream.filter(pl.col("segment") == SEG_EARLY).join(line_of, on="rank", how="left")["line"]
        buffer_lines = pl.DataFrame({"rank": buffer_ranks}).join(line_of, on="rank", how="left")["line"]
        burn_in = burn_in_counts(by_line[early_lines.to_numpy()], by_line[buffer_lines.to_numpy()], "BGL_LINE")
        values = by_line[lines["line"].to_numpy()]
        if (values < 0).any():
            raise AdaptationError(f"{fold_id}: {int((values < 0).sum())} evaluation lines have no label")
        lines = lines.with_columns(pl.Series("label", values.astype(bool)))
        ranks, stamps = lines["rank"].to_numpy(), lines["effective_ts"].to_numpy()
        spans = runs(values)
        incidents = pl.DataFrame({"incident_id": [f"RUN-{i}" for i in range(len(spans))],
                                  "first_rank": [int(ranks[a]) for a, _ in spans], "last_rank": [int(ranks[b]) for _, b in spans],
                                  "first_ts": [int(stamps[a]) for a, _ in spans], "last_ts": [int(stamps[b]) for _, b in spans]},
                                 schema_overrides={k: pl.Int64 for k in ("first_rank", "last_rank", "first_ts", "last_ts")})
        tables = {"units": lines.drop("gid"), "incidents": incidents}
    access = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()][-1]
    if access["architecture_id"] != target or access["scope"] != "FINAL_EVALUATION":
        raise AdaptationError(f"{fold_id}: the label access was not recorded")
    manifest = {"artifact_id": ARTIFACT, "stage": "D_labels", "fold_id": fold_id, "target_architecture": target,
                "prediction_manifest_sha256": manifest_sha, "label_access": access, "spec_sha256": spec["sha256"],
                "builder_sha256": sha256_file(Path(__file__)), "partition": PARTITION,
                "evaluation_units": tables["units"].height, "positive_units": int(tables["units"]["label"].sum()),
                "incidents": tables["incidents"].height, "target_labels_read": True,
                "burn_in_counts": burn_in}  # CONTAM-PROTO-001 realised contamination; counts only
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "labels", tables, manifest, base=EVAL_BASE)
    return {k: manifest[k] for k in ("prediction_manifest_sha256", "evaluation_units", "positive_units", "incidents",
                                     "burn_in_counts")}


# ---------------------------------------------------------------- metrics

def view_scores(scores, status, view):
    """Ranking scores and kept mask of one UNC-CS-001 view; review units carry no score of their own."""
    scores, review = np.asarray(scores, dtype=np.float64), np.asarray(status) != "SCORED"
    if view == "EXCLUDED" or not review.any():
        return scores, ~review
    finite = scores[~review]
    top, bottom = (finite.max() + 1, finite.min() - 1) if finite.size else (1.0, -1.0)
    return np.where(review, top if view == "COUNTED_AS_ALERT" else bottom, scores), np.ones(scores.size, bool)


def pr_auc(scores, labels):
    """Trapezoidal area under the precision-recall curve (scikit-learn's curve)."""
    from sklearn.metrics import auc, precision_recall_curve

    y = np.asarray(labels, bool)
    if not y.any() or y.all():
        return math.nan
    precision, recall, _ = precision_recall_curve(y, scores)
    return float(auc(recall, precision))


def point_metrics(scores, labels):
    y = np.asarray(labels, bool)
    return {"average_precision": average_precision(scores, y), "pr_auc": pr_auc(scores, y), "auroc": auroc(scores, y),
            "far_at_recall_0.5": far_at_recall(scores, y, 0.5), "far_at_recall_0.8": far_at_recall(scores, y, 0.8),
            "units": int(y.size), "positives": int(y.sum())}


def clusters(fold_id, unit_rank_order):
    """Bootstrap clusters: HDFS one block each; BGL 100 consecutive sampled target lines."""
    n = len(unit_rank_order)
    return np.arange(n) if "HDFS" in fold_id else np.arange(n) // 100


def paired_bootstrap(cluster_of, labels, arrays, masks, replicates, seed):
    """AP of every array on the same cluster resamples; arrays/masks keyed by name."""
    rng = np.random.default_rng(seed)
    members = [np.flatnonzero(cluster_of == c) for c in np.unique(cluster_of)]
    y = np.asarray(labels, bool)
    out = {k: np.empty(replicates) for k in arrays}
    for b in range(replicates):
        idx = np.concatenate([members[i] for i in rng.integers(0, len(members), len(members))])
        for k, values in arrays.items():
            keep = masks[k][idx]
            out[k][b] = average_precision(values[idx][keep], y[idx][keep])
    return out


def time_to_detect(fold_id, windows, alerts_by_method, incidents):
    """Per method: incidents holding a sampled window, how many have an alerted one, and the median TTD (s)."""
    if "HDFS" in fold_id:
        incident_of = dict(zip(incidents["incident_id"], range(incidents.height)))
        index = np.array([incident_of.get(u, -1) for u in windows["unit_id"].to_list()])
    else:
        starts, ends = incidents["first_rank"].to_numpy(), incidents["last_rank"].to_numpy()
        ranks = windows["target_rank"].to_numpy()
        pos = np.searchsorted(starts, ranks, side="right") - 1
        index = np.where((pos >= 0) & (ranks <= ends[np.clip(pos, 0, None)]), pos, -1)
    first, stamps, held = incidents["first_ts"].to_numpy(), windows["target_effective_ts"].to_numpy(), index >= 0
    out = {}
    for method, alert in alerts_by_method.items():
        hit = held & alert
        delays = {}
        for i, t in zip(index[hit], stamps[hit]):
            delays[i] = min(delays.get(i, t), t)
        ttd = [(t - first[i]) / 1e6 for i, t in delays.items()]
        sampled = int(np.unique(index[held]).size)
        out[method] = {"incidents": incidents.height, "incidents_with_sampled_window": sampled, "detected": len(delays),
                       "detection_rate": len(delays) / sampled if sampled else None,
                       "median_ttd_seconds": float(np.median(ttd)) if ttd else None, "bound": "UPPER_BOUND_SET_BY_SAMPLING"}
    return out


def sampled_units(root, fold_id):
    """The stored labels of the fold's sampled units in first-window rank order (the bootstrap order); refuses
    labels opened against another stage-C prediction manifest. Returns (labels manifest, order, y)."""
    labels_manifest = load_artifact(root, f"{ARTIFACT}/{fold_id}", "labels", base=EVAL_BASE)
    if labels_manifest["prediction_manifest_sha256"] != sha256_file(_folder(root, fold_id, "predictions") / "artifact.json"):
        raise AdaptationError(f"{fold_id}: the labels were opened against another prediction manifest")
    windows = pl.read_parquet(_folder(root, fold_id, "predictions") / "windows.parquet")
    unit_col = "sequence_id" if "HDFS" in fold_id else "window_id"
    truth = pl.read_parquet(_folder(root, fold_id, "labels") / "units.parquet")
    if "HDFS" in fold_id:
        truth = truth.select("unit_id", "label")
    else:
        truth = truth.join(windows.select(pl.col("target_rank").alias("rank"), pl.col("window_id").alias("unit_id")),
                           on="rank", how="inner").select("unit_id", "label")
    order = (windows.group_by(pl.col(unit_col).alias("unit_id")).agg(pl.col("target_rank").min().alias("first_rank"),
                                                                     pl.col("uncertainty").mean().alias("uncertainty"))
             .sort("first_rank").join(truth, on="unit_id", how="left", validate="1:1"))
    if order["label"].null_count():
        raise AdaptationError(f"{fold_id}: {order['label'].null_count()} sampled units have no label")
    return labels_manifest, order, order["label"].to_numpy()


def fold_metrics(root, repo_root, fold_id, scores_root):
    """Every EVAL-PROTO-001 metric of one fold from the stored labels and the stage-C predictions."""
    spec = load_spec(repo_root)
    predictions = load_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions", base=EVAL_BASE)
    labels_manifest, order, y = sampled_units(root, fold_id)
    folder, labelled = _folder(root, fold_id, "predictions"), _folder(root, fold_id, "labels")
    units = pl.read_parquet(folder / "units.parquet")
    windows = pl.read_parquet(folder / "windows.parquet")
    unit_col = "sequence_id" if "HDFS" in fold_id else "window_id"
    positives = int(y.sum())
    methods = sorted(units["method"].unique().to_list())
    per = {m: order.select("unit_id").join(units.filter(pl.col("method") == m), on="unit_id", how="left", validate="1:1")
           for m in methods}
    rows, arrays, masks = [], {}, {}
    for m in methods:
        frame = per[m]
        normal = ~y
        alerts = frame["alert"].fill_null(False).to_numpy()
        for view in VIEWS:
            scores, keep = view_scores(frame["score"].fill_null(np.nan).to_numpy(), frame["status"].to_numpy(), view)
            arrays[(m, view)], masks[(m, view)] = scores, keep
            rows.append({"method": m, "view": view, **point_metrics(scores[keep], y[keep]),
                         "unknown_review_share": float((frame["status"].to_numpy() != "SCORED").mean()),
                         "alerted_units": int(alerts.sum()), "alerted_positive_units": int((alerts & y).sum()),
                         "far_at_threshold": float((alerts & normal).sum() / normal.sum())})
    table = pl.DataFrame(rows)
    oracle = {view: table.filter(pl.col("method").is_in(SINGLES) & (pl.col("view") == view))
              .sort("average_precision", descending=True, nulls_last=True)["method"][0] for view in VIEWS}
    for view in VIEWS:
        arrays[(ORACLE, view)], masks[(ORACLE, view)] = arrays[(oracle[view], view)], masks[(oracle[view], view)]
    boot_cfg = spec["metrics"]["uncertainty"]
    cluster_of = clusters(fold_id, order["unit_id"].to_list())
    samples = paired_bootstrap(cluster_of, y, arrays, masks, boot_cfg["replicates"], boot_cfg["seed"])
    point = {(m, v): average_precision(arrays[(m, v)][masks[(m, v)]], y[masks[(m, v)]]) for m, v in arrays}
    ci = [{"method": m, "view": v, "average_precision": point[(m, v)], **{f"ci_{k}": val for k, val in interval(samples[(m, v)]).items()}}
          for m, v in arrays]
    pairs = [("EQUAL_WEIGHT", ORACLE)] + [("EQUAL_WEIGHT", s) for s in SINGLES] + [("EQUAL_WEIGHT", b) for b in BASELINES] \
        + [("GATE", "EQUAL_WEIGHT")]
    comparisons = [{"comparison": f"{a} minus {b}", "view": v, "delta_ap": point[(a, v)] - point[(b, v)],
                    **{f"ci_{k}": val for k, val in interval(samples[(a, v)] - samples[(b, v)]).items()},
                    "exploratory": a == "GATE"} for a, b in pairs for v in VIEWS]
    incidents = pl.read_parquet(labelled / "incidents.parquet")
    window_units = windows.select("target_rank", "target_effective_ts", pl.col(unit_col).alias("unit_id")).sort("target_rank")
    window_alerts = {m: window_units.join(pl.read_parquet(folder / "predictions.parquet").filter(pl.col("method") == m)
                                          .select("target_rank", "alert"), on="target_rank", how="left")["alert"].to_numpy()
                     for m in methods}
    ttd = time_to_detect(fold_id, window_units, window_alerts, incidents)
    ew = per["EQUAL_WEIGHT"]
    scored = ew["status"].to_numpy() == "SCORED"
    risk = risk_coverage(y[scored], ew["score"].to_numpy()[scored], order["uncertainty"].to_numpy()[scored].tolist(),
                         COVERAGE)
    latency = {}
    for path in sorted(Path(scores_root, fold_id).glob("*.receipt.json")):
        receipt = json.loads(path.read_text(encoding="utf-8"))
        latency[f"SINGLE_{receipt['expert_id']}"] = receipt["seconds_per_window"]
    latency["EQUAL_WEIGHT"] = latency["GATE"] = sum(latency[f"SINGLE_{e}"] for e in
                                                    ("SEMANTIC_LLAMA", "SEQUENCE_LLAMA_REFERENCE", "SEQUENCE_LIGHTWEIGHT",
                                                     "GTAT_STRUCTURAL_TEMPORAL"))
    timed = load_artifact(root, f"{ARTIFACT}/{fold_id}", "latency", base=EVAL_BASE)  # eval_latency, local CPU
    latency.update(timed["seconds_per_window"])
    # the four experts' receipts come from different devices, so EW and GATE sum seconds across them
    latency_hardware = {"SINGLE_SEMANTIC_LLAMA": "COLAB_GPU", "SINGLE_SEQUENCE_LLAMA_REFERENCE": "COLAB_GPU",
                        "SINGLE_SEQUENCE_LIGHTWEIGHT": "COLAB_GPU", "SINGLE_GTAT_STRUCTURAL_TEMPORAL": "LOCAL_CPU",
                        "EQUAL_WEIGHT": "SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES", "GATE": "SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES",
                        "TRANSFORMER_ENCODER": "LOCAL_CPU", "ISOLATION_FOREST": "LOCAL_CPU"}
    summary = {"positive_units": positives, "units": int(y.size),
               "power": "INSUFFICIENT_POWER" if positives < spec["metrics"]["minimum_positive_units"] else "SUFFICIENT",
               "oracle_best_single": oracle, "drift": predictions["drift"],
               "drift_review_share": predictions["drift"]["drift_review"] / predictions["drift"]["blocks"],
               "risk_coverage_equal_weight": risk, "latency_seconds_per_window": latency,
               "latency_hardware": latency_hardware,
               "time_to_detect": ttd, "explanations": predictions["explanations"]}
    manifest = {"artifact_id": ARTIFACT, "stage": "D_metrics", "fold_id": fold_id,
                "prediction_manifest_sha256": labels_manifest["prediction_manifest_sha256"],
                "labels_sha256": sha256_file(labelled / "artifact.json"), "spec_sha256": spec["sha256"],
                "builder_sha256": sha256_file(Path(__file__)), "bootstrap": dict(boot_cfg, clusters=int(np.unique(cluster_of).size)),
                "summary": summary, "claims_forbidden": spec["forbidden"][-1]}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "metrics",
                   {"metrics": table, "ap_intervals": pl.DataFrame(ci), "comparisons": pl.DataFrame(comparisons)},
                   manifest, base=EVAL_BASE)
    return {"summary": summary, "ap": [r for r in ci if r["view"] == "EXCLUDED"],
            "comparisons": [r for r in comparisons if r["view"] == "EXCLUDED"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("open", "metrics"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--root", required=True)
        cmd.add_argument("--repo-root", required=True)
        cmd.add_argument("--fold", action="append", required=True)
        if name == "metrics":
            cmd.add_argument("--scores-root", required=True)
    args = parser.parse_args()
    for fold in args.fold:
        result = (open_fold_labels(args.root, args.repo_root, fold) if args.command == "open"
                  else fold_metrics(args.root, args.repo_root, fold, args.scores_root))
        print(json.dumps({fold: result}, indent=2, default=str), flush=True)


if __name__ == "__main__":
    main()
