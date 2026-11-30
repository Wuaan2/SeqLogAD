"""ROB-COLD-001 (P4.4): the label-free predictions of COLD-PROTO-001, written once per fold before any label is opened.

Spec: configs/protocols/p4.3-p4.5-prereg-v1.yaml (cold_start). For each burn-in fraction the first part of the
ADAPT-MEM-001 buffer (its first statistics windows in target-rank order, and every burn-in record before the target
of the first window left out; at 1.0 nothing is left out) replaces the full buffer, and the frozen rules are applied again to that part only: CAL-CS-001
anchors, the UNC-CS-001 native reference, the EXPL-CS-001 q99 thresholds, the DRIFT-CS-001 reference blocks and the
TARGET-BUFFER readiness checks. The stage-B expert scores of the evaluation windows are unchanged. The fraction 1.0
must reproduce stage C and the frozen artifacts exactly before any shorter buffer is trusted.

The unseen scenario marks the evaluation windows whose target template (norm_h) or service never occurs in the full
burn-in; its metrics reuse the EVAL-CS-001 predictions. No label is read; everything is hashed by store.write_artifact.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import polars as pl

from seqlogad.adaptation import baselines, calibration, drift, uncertainty
from seqlogad.adaptation.ablation import EXPERTS, STATE_COLUMNS, load_protocol
from seqlogad.adaptation.eval_pass import ARTIFACT as EVAL, EVAL_BASE, view_table
from seqlogad.adaptation.eval_predict import environment, unit_predictions
from seqlogad.adaptation.explanation import threshold
from seqlogad.adaptation.store import (ADAPT_ROOT, AdaptationError, load_artifact, load_frozen_memory, memory_table,
                                       write_artifact)
from seqlogad.common.checksum import sha256_file
from seqlogad.semantic.prepare import hash64

ARTIFACT = "ROB-COLD-001"
FRACTIONS = (0.0625, 0.125, 0.25, 0.5, 1.0)
METHODS = ("EQUAL_WEIGHT", *(f"SINGLE_{e}" for e in EXPERTS))


OPEN = 2 ** 62  # no window left out: every burn-in record is kept


def cut_ranks(windows):
    """Fraction -> exclusive rank bound: the target rank of the first statistics window left out (target-rank order)."""
    ranks = windows["target_rank"].sort().to_list()
    return {f: ranks[round(f * len(ranks))] if round(f * len(ranks)) < len(ranks) else OPEN for f in FRACTIONS}


def anchors(scores, cut, cal_spec):
    """CAL-CS-001 anchors of each expert from its buffer scores before the bound."""
    entries = {}
    for (expert,), part in scores.group_by("expert_id", maintain_order=True):
        values, ranks, _ = calibration.reference_rows(part)
        entries[expert] = calibration.fit(values[ranks < cut], cal_spec)
    return entries


def native_references(scores, cut, minimum):
    """UNC-CS-001 sorted native references before the bound; None below the minimum (native uncertainty NOT_AVAILABLE)."""
    out = {}
    for (expert,), part in scores.group_by("expert_id", maintain_order=True):
        ok = part.filter(pl.col("status").is_in(calibration.SCORED) & pl.col("native_raw").is_finite()
                         & (pl.col("target_rank") < cut))
        out[expert] = np.sort(ok["native_raw"].to_numpy()) if ok.height >= minimum else None
    return out


def states_under(frame, entries, references):
    """Expert states (expert_id, target_rank, status, score_raw, native_raw) under given anchors and references."""
    parts = []
    for (expert,), part in frame.group_by("expert_id", maintain_order=True):
        pairs = [uncertainty.expert_state(s, entries[expert]["status"]) for s in part["status"]]
        parts.append(part.select("expert_id", "target_rank").with_columns(
            pl.Series("expert_state", [p[0] for p in pairs]), pl.Series("reason", [p[1] for p in pairs], dtype=pl.String),
            pl.Series("score_calibrated", calibration.calibrate(entries[expert], part["score_raw"].to_list()),
                      dtype=pl.Float64),
            pl.Series("native_uncertainty", uncertainty.normalise(references[expert], part["native_raw"].to_list()),
                      dtype=pl.Float64)))
    return pl.concat(parts).sort("expert_id", "target_rank")


def method_rows(states, quorum):
    return baselines.fusion_predictions(states.select(*STATE_COLUMNS), quorum).select(
        pl.col("baseline_id").alias("method"), "target_rank", pl.col("score_raw").alias("score"), "status", "reason")


def readiness(part, minima):
    """TARGET-BUFFER readiness checks of protocol.buffer on a burn-in part (rank-ordered stream rows with flags)."""
    from seqlogad.protocol.buffer import NOT_READY, READY, UNKNOWN, _check
    from seqlogad.protocol.chronology import segment_field_coverage

    ts = part["effective_ts"]
    span = (int(ts.max()) - int(ts.min())) / 1_000_000
    gap = float(ts.diff().drop_nulls().max() or 0) / 1_000_000
    coverage, distinct = segment_field_coverage(part), int(part["norm_h"].n_unique())
    checks = [_check("min_records", part.height, minima["min_records"], "min"),
              _check("min_time_span_seconds", span, minima["min_time_span_seconds"], "min"),
              _check("max_relative_time_gap", gap / span if span > 0 else None, minima["max_relative_time_gap"], "max"),
              _check("min_parse_ok_ratio", coverage["parse_ok"]["ratio"], minima["min_parse_ok_ratio"], "min"),
              _check("min_level_coverage", coverage["level"]["ratio"], minima["min_level_coverage"], "min"),
              _check("min_component_coverage", coverage["component"]["ratio"], minima["min_component_coverage"], "min"),
              _check("min_distinct_normalized_messages", distinct, minima["min_distinct_normalized_messages"], "min"),
              _check("max_duplicate_ratio", 1.0 - distinct / part.height, minima["max_duplicate_ratio"], "max")]
    states = {c["state"] for c in checks}
    return {"state": NOT_READY if NOT_READY in states else UNKNOWN if UNKNOWN in states else READY, "checks": checks}


def drift_reference(stats, early, cut, block, fields):
    """DRIFT-CS-001 reference counts and thresholds of the buffer before the bound (the frozen build rule)."""
    from seqlogad.memory.build import graph_statistics, transition_counts

    windows = stats["windows"].filter(pl.col("target_rank") < cut)
    graphs = stats["graphs"].filter(pl.col("window_id").is_in(windows["window_id"].implode()))
    nodes = stats["nodes"].filter(pl.col("rank") < cut)
    part = dict(stats, windows=windows, nodes=nodes, unigrams=transition_counts(early.filter(pl.col("rank") < cut))[0],
                node_attributes=graph_statistics(graphs, nodes, windows)[0])
    blocks = drift.reference_blocks(part, block, fields)
    counts = drift.reference_counts(part, fields)
    return counts, {s: float(blocks[s].max()) for s in drift.STATISTICS}, blocks.height


def eval_drift(view, counts, thresholds, block, fields):
    """eval_predict.drift_blocks against a given reference (same statistics, blocks of 512 sampled windows)."""
    unigrams, attributes = counts
    text_h = {r: hash64(m.encode()) for r, m in view["events"].select("rank", "normalized_message").iter_rows()}
    node_values = {row[0]: [(f, drift._value(v)) for f, v in zip(fields, row[1:])]
                   for row in view["nodes"].select("rank", *fields).iter_rows()}
    graph_ranks = {w: [*c, t] for w, c, t in view["graphs"].select("window_id", "context_ranks", "target_rank").iter_rows()}
    windows, rows = view["windows"].sort("target_rank"), []
    for start in range(0, windows.height - block + 1, block):
        part = windows.slice(start, block)
        records = sorted({r for c, t in part.select("context_ranks", "target_rank").iter_rows() for r in (*c, t)})
        nodes = sorted({r for w in part["window_id"] for r in graph_ranks[w]})
        statistics = drift.block_statistics([text_h[t] for t in part["target_rank"]], [text_h[r] for r in records],
                                            [v for r in nodes for v in node_values[r]], unigrams, attributes)
        rows.append({"block": start // block, **statistics, "state": drift.state(statistics, thresholds)})
    return pl.DataFrame(rows)


def record_services(root, target):
    """rank -> service of every raw record (the adapter's unified service field); no label is read."""
    from seqlogad.graph.prepare import _scan, declared_files
    from seqlogad.protocol.architectures import ADAPTERS, ARCHITECTURES

    arch = ARCHITECTURES[target]
    files, adapter = declared_files(target, Path(root) / arch.raw_root), ADAPTERS[arch.adapter]
    scanned, _ = _scan(files, adapter)
    services, shared = [], {}  # few distinct services; one string object each keeps millions of rows small
    for path, rel in files:
        with path.open("rb") as handle:
            for number, line in enumerate(handle, 1):
                service = adapter(line, rel, number).service
                services.append(shared.setdefault(service, service))
    return scanned.select("rank", "file_position").join(
        pl.DataFrame({"service": services}, schema={"service": pl.String}).with_row_index("file_position"),
        on="file_position", how="left", validate="1:1").select("rank", "service")


def build_cold_start(root, repo_root, pass_root, fold_id):
    from seqlogad.protocol.buffer import load_buffer_contract
    from seqlogad.protocol.chronology import SEG_EARLY, load_stream_frame

    spec = load_protocol(repo_root)
    if tuple(spec["cold_start"]["burn_in_fractions"]) != FRACTIONS:
        raise AdaptationError("COLD-PROTO-001 fractions changed")
    stage_c = load_artifact(root, f"{EVAL}/{fold_id}", "predictions", base=EVAL_BASE)  # re-hashes stage C
    folder = Path(root) / EVAL_BASE / EVAL / fold_id / "predictions"
    target = stage_c["target_architecture"]
    memory, manifests = load_frozen_memory(root, fold_id)
    cal, unc = load_artifact(root, "CAL-CS-001", fold_id), load_artifact(root, "UNC-CS-001", fold_id)
    drift_artifact = load_artifact(root, "DRIFT-CS-001", fold_id)
    quorum, cal_spec = unc["quorum"], calibration.load_spec(repo_root)
    minimum = uncertainty.load_spec(repo_root)["expert"]["native_uncertainty"]["minimum"]
    fields, block = drift_artifact["topology_fields"], drift_artifact["block"]

    receipts = manifests["prototypes"]["pass_receipts"]
    native = pl.concat([uncertainty._pass_uncertainty(pass_root, fold_id, e, receipts[e]["evidence_sha256"])
                        .select("unit_id", "native_raw").with_columns(pl.lit(e).alias("expert_id")) for e in EXPERTS])
    buffer = (memory_table(root, fold_id, "buffer_scores", "scores")
              .join(native, on=["expert_id", "unit_id"], how="left", validate="1:1")
              .with_columns(pl.col("target_record_id").str.split(":").list.last().cast(pl.Int64).alias("target_rank")))
    eval_raw = pl.read_parquet(folder / "expert_states.parquet").select("expert_id", "target_rank", "status", "score_raw",
                                                                       "native_raw")
    stats = {n: memory_table(root, fold_id, "statistics", n) for n in ("windows", "events", "nodes", "graphs")}
    stream = load_stream_frame(root, target).select("rank", "effective_ts", "gid", "norm_h", "flags", "segment")
    early = stream.filter(pl.col("segment") == SEG_EARLY).drop("segment").sort("rank")
    view = {t: view_table(root, fold_id, t) for t in ("windows", "events", "graphs", "nodes")}
    windows = pl.read_parquet(folder / "windows.parquet").select("target_rank", "window_id", "sequence_id",
                                                                 "target_effective_ts")
    minima = load_buffer_contract(repo_root).minima  # configs/protocols/target-buffer-v1.yaml lives in the repo

    cuts, frames, units, drifts, window_rows, per_fraction = cut_ranks(stats["windows"]), [], [], [], [], {}
    for fraction in FRACTIONS:
        cut = cuts[fraction]
        entries, references = anchors(buffer, cut, cal_spec), native_references(buffer, cut, minimum)
        buffer_rows = method_rows(states_under(buffer.filter(pl.col("target_rank") < cut), entries, references), quorum)
        limits = {m: (threshold(buffer_rows.filter((pl.col("method") == m) & (pl.col("status") == "SCORED"))["score"]
                                .to_numpy()) if buffer_rows.filter((pl.col("method") == m) & (pl.col("status") == "SCORED"))
                      .height else None) for m in METHODS}
        states = states_under(eval_raw, entries, references)
        rows = (method_rows(states, quorum).with_columns(pl.col("method").replace_strict(limits, return_dtype=pl.Float64)
                                                         .alias("threshold"))
                .with_columns(((pl.col("status") == "SCORED") & (pl.col("score") > pl.col("threshold")))
                              .fill_null(False).alias("alert"))
                .join(windows, on="target_rank", how="left", validate="m:1"))
        counts, drift_limits, reference_blocks = drift_reference(stats, early, cut, block, fields)
        blocks = eval_drift(view, counts, drift_limits, block, fields)
        window_state = uncertainty.window_states(states, quorum)
        unit_col = "sequence_id" if target == "ARCH-HDFS" else "window_id"
        units.append(unit_predictions(rows.drop("sequence_id", "window_id"),
                                      windows.select("target_rank", pl.col(unit_col).alias("unit_id")))
                     .with_columns(pl.lit(fraction).alias("fraction")))
        frames.append(rows.drop("sequence_id").with_columns(pl.lit(fraction).alias("fraction")))
        drifts.append(blocks.with_columns(pl.lit(fraction).alias("fraction")))
        window_rows.append(window_state.with_columns(pl.lit(fraction).alias("fraction")))
        per_fraction[str(fraction)] = {
            "bound_rank_exclusive": None if cut == OPEN else cut,
            "buffer_windows": int((stats["windows"]["target_rank"] < cut).sum()),
            "burn_in_records": int((early["rank"] < cut).sum()),
            "readiness": readiness(early.filter(pl.col("rank") < cut), minima),
            "anchors": {e: {k: a[k] for k in ("status", "n_reference", "low", "high")} for e, a in entries.items()},
            "native_reference": {e: None if r is None else int(r.size) for e, r in references.items()},
            "thresholds": limits, "drift_thresholds": drift_limits, "drift_reference_blocks": reference_blocks,
            "failure_log": {
                "unknown_review_share": dict(rows.group_by("method").agg((pl.col("status") != "SCORED").mean())
                                             .sort("method").iter_rows()),
                "alert_rate": dict(rows.group_by("method").agg(pl.col("alert").mean()).sort("method").iter_rows()),
                "drift_review_share": float((blocks["state"] == "DRIFT_REVIEW").mean())}}

    # the full buffer must reproduce stage C and the frozen P3 artifacts before any shorter buffer is trusted
    full, stored = per_fraction["1.0"], pl.read_parquet(folder / "predictions.parquet")
    expl = dict(pl.read_parquet(Path(root) / ADAPT_ROOT / "EXPL-CS-001" / fold_id / "methods.parquet")
                .select("method", "threshold").iter_rows())
    mine = frames[-1].sort("method", "target_rank")
    theirs = stored.filter(pl.col("method").is_in(list(METHODS))).sort("method", "target_rank")
    stored_blocks = pl.read_parquet(folder / "drift_blocks.parquet")["state"].to_list()
    buffer_report = json.loads((Path(root) / "data/processed/protocol/buffers" / f"BUFFER-{target}.json").read_text())
    checks = {
        "anchors": all(full["anchors"][e]["low"] == cal["experts"][e]["low"] and full["anchors"][e]["high"]
                       == cal["experts"][e]["high"] for e in EXPERTS),
        "thresholds": all(full["thresholds"][m] == expl[m] for m in METHODS),
        "scores": mine["score"].equals(theirs["score"]) and mine["status"].to_list() == theirs["status"].to_list(),
        "alerts": mine["alert"].to_list() == theirs["alert"].to_list(),
        "drift_thresholds": full["drift_thresholds"] == drift_artifact["thresholds"],
        "drift_states": drifts[-1]["state"].to_list() == stored_blocks,
        "readiness": [c["observed"] for c in full["readiness"]["checks"]]
        == [c["observed"] for c in buffer_report["readiness_checks"]]}
    if not all(checks.values()):
        raise AdaptationError(f"{fold_id}: the full buffer does not reproduce stage C ({checks})")

    services = record_services(root, target)
    seen_h = set(early["norm_h"].unique().to_list())
    seen_s = set(services.join(early.select("rank"), on="rank", how="semi")["service"].drop_nulls().unique().to_list())
    unseen = (windows.select("target_rank", "window_id")
              .join(stream.select("rank", "norm_h"), left_on="target_rank", right_on="rank", how="left")
              .join(services, left_on="target_rank", right_on="rank", how="left")
              .with_columns(~pl.col("norm_h").is_in(list(seen_h)).alias("unseen_template"),
                            (pl.col("service").is_not_null() & ~pl.col("service").is_in(list(seen_s))).alias("unseen_service")))

    manifest = {
        "artifact_id": ARTIFACT, "stage": "P4.4_predictions", "fold_id": fold_id, "target_architecture": target,
        "protocol_sha256": spec["sha256"], "stage_c_predictions_sha256": sha256_file(folder / "artifact.json"),
        "memory_sha256": memory["sha256"],
        "inputs_sha256": {n: sha256_file(Path(root) / ADAPT_ROOT / n / fold_id / "artifact.json")
                          for n in ("CAL-CS-001", "UNC-CS-001", "DRIFT-CS-001", "EXPL-CS-001")},
        "buffer_pass_sha256": {e: receipts[e]["evidence_sha256"] for e in EXPERTS}, "quorum": quorum,
        "fractions": per_fraction, "reproduction_checks_full_buffer": checks,
        "unseen_scenario": {"windows": unseen.height, "unseen_template": int(unseen["unseen_template"].sum()),
                            "unseen_service": int(unseen["unseen_service"].sum()), "burn_in_services": sorted(seen_s),
                            "rule": "target norm_h / service absent from every burn-in record"},
        "environment": environment(), "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions",
                   {"predictions": pl.concat(frames), "units": pl.concat(units), "windows": pl.concat(window_rows),
                    "drift_blocks": pl.concat(drifts), "unseen": unseen}, manifest, base=EVAL_BASE)
    return {"reproduction_checks_full_buffer": checks, "unseen_scenario": manifest["unseen_scenario"],
            "fractions": {f: {k: v[k] for k in ("bound_rank_exclusive", "buffer_windows", "burn_in_records", "failure_log")}
                          | {"readiness": v["readiness"]["state"],
                             "calibrated": sum(a["status"] == "CALIBRATED" for a in v["anchors"].values())}
                          for f, v in per_fraction.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--pass-root", required=True, help="Phase 3/P3.2_Memory/buffer_pass (the frozen buffer pass)")
    parser.add_argument("--fold", action="append", required=True)
    args = parser.parse_args()
    for fold_id in args.fold:
        print(json.dumps({fold_id: build_cold_start(args.root, args.repo_root, args.pass_root, fold_id)},
                         indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
