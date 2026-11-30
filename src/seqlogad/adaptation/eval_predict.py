"""EVAL-CS-001 (P4.2) stage C: the frozen P3 artifacts applied to the scored evaluation windows. No label is read.

Each fold's four stage-B envelope files go through CAL-CS-001, UNC-CS-001, FUS-BASE-001 (singles, equal weight, the
buffer-trained encoder and the Isolation Forest refit on the buffer), FUS-GATE-001 (exploratory) and the EXPL-CS-001
thresholds. DRIFT-CS-001 block states are computed on 512 consecutive sampled windows. Nothing is fitted on an
evaluation record: the forest refit, the encoder and the gate must first reproduce their frozen buffer outputs. Every
method's window and unit predictions are written once; the SHA-256 of the artifact.json is the prediction-manifest hash
that the label step records before it opens any label.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import numpy as np
import polars as pl

from seqlogad.adaptation import baselines, calibration, drift, explanation, gate, uncertainty
from seqlogad.adaptation.eval_pass import ARTIFACT, EVAL_BASE, load_spec, view_table
from seqlogad.adaptation.store import (ADAPT_ROOT, AdaptationError, load_artifact, load_frozen_memory, memory_table,
                                       write_artifact)
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity.comparators import _chains, _features
from seqlogad.semantic.prepare import hash64

EXPERTS = tuple(gate.TASK_OF)
INPUTS = ("CAL-CS-001", "UNC-CS-001", "FUS-BASE-001", "FUS-GATE-001", "DRIFT-CS-001", "EXPL-CS-001")
UNIT_RULE = {"score": "MEAN_OF_SCORED_SAMPLED_WINDOWS", "status": "UNKNOWN_REVIEW_WHEN_NO_SAMPLED_WINDOW_IS_SCORED",
             "alert": "ANY_SAMPLED_WINDOW_ALERTED", "HDFS_unit": "sequence_id (block)", "BGL_unit": "window_id (line)"}
TOLERANCE = 1e-5  # encoder and gate reproduction of their frozen buffer outputs (the forest must be exact, F3)


def environment():
    """Library versions of this run; the reproduction checks decide whether they reproduce the frozen artifacts."""
    import platform

    import sklearn
    import torch

    return {"python": platform.python_version(), "torch": torch.__version__, "sklearn": sklearn.__version__,
            "polars": pl.__version__, "numpy": np.__version__}


def envelopes(scores_root, root, fold_id):
    """The four stage-B envelope files, accepted only as their receipts and the stage-A view bind them."""
    view = sha256_file(Path(root) / EVAL_BASE / ARTIFACT / fold_id / "view" / "artifact.json")
    rows, digests = [], {}
    for expert in EXPERTS:
        path = Path(scores_root) / fold_id / f"{expert}.jsonl"
        receipt = json.loads(path.with_suffix(".receipt.json").read_text(encoding="utf-8"))
        digest = sha256_file(path)
        if (receipt["evidence_sha256"] != digest or receipt["view_sha256"] != view or receipt["labels_read"] is not False
                or not receipt["sanity_reproduction"]["pass"] or receipt["expert_id"] != expert):
            raise AdaptationError(f"{fold_id} {expert}: scores do not match their receipt or the view")
        digests[expert] = digest
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return rows, digests


def expert_states(rows, cal, unc, unc_reference):
    """One row per (expert, window): CAL-CS-001 calibrated score and the UNC-CS-001 state and uncertainties."""
    frame = pl.DataFrame({
        "expert_id": [r["expert_id"] for r in rows], "unit_id": [r["unit_id"] for r in rows],
        "target_rank": [int(r["target_record_id"].rsplit(":", 1)[1]) for r in rows],
        "status": [r["status"] for r in rows], "coverage": [r["coverage"] for r in rows],
        "score_raw": [r["score_raw"] for r in rows], "native_raw": [r["uncertainty"] for r in rows],
        "evidence": [json.dumps(r["evidence"]) for r in rows]},
        schema_overrides={"coverage": pl.Float64, "score_raw": pl.Float64, "native_raw": pl.Float64})
    parts = []
    for (expert,), part in frame.group_by("expert_id", maintain_order=True):
        entry = cal["experts"][expert]
        pairs = [uncertainty.expert_state(s, entry["status"]) for s in part["status"]]
        reference = unc_reference.get(expert) if unc["experts"][expert]["native_uncertainty"] == "AVAILABLE" else None
        parts.append(part.with_columns(
            pl.Series("score_calibrated", calibration.calibrate(entry, part["score_raw"].to_list()), dtype=pl.Float64),
            pl.Series("expert_state", [p[0] for p in pairs]), pl.Series("reason", [p[1] for p in pairs], dtype=pl.String),
            (1 - pl.col("coverage")).alias("input_uncertainty"),
            pl.Series("native_uncertainty", uncertainty.normalise(reference, part["native_raw"].to_list()),
                      dtype=pl.Float64)))
    return pl.concat(parts).sort("expert_id", "target_rank")


def classic_baselines(root, repo_root, fold_id, eval_chains):
    """Encoder and Isolation Forest scores of the evaluation windows, after both reproduce FUS-BASE-001 on the buffer."""
    import torch
    from sklearn.ensemble import IsolationForest

    spec = baselines.load_spec(repo_root)["baselines"]
    folder = Path(root) / ADAPT_ROOT / "FUS-BASE-001" / fold_id
    windows = memory_table(root, fold_id, "statistics", "windows").sort("target_rank")
    messages = dict(memory_table(root, fold_id, "statistics", "events").select("rank", "normalized_message").iter_rows())
    chains, vocab = _chains(windows, messages), baselines.vocabulary(messages.values())
    stored = pl.read_parquet(folder / "predictions.parquet")

    def frozen(name):
        part = stored.filter(pl.col("baseline_id") == name).sort("target_rank")
        return windows["target_rank"].is_in(part["target_rank"].implode()).to_numpy(), part["score_raw"].to_numpy()

    model = baselines._model(len(vocab) + 3, spec["TRANSFORMER_ENCODER"]["model"])
    model.load_state_dict(torch.load(io.BytesIO((folder / "encoder.pt").read_bytes())))
    keep, values = frozen("TRANSFORMER_ENCODER")
    encoder_diff = float(np.abs(baselines.score_encoder(model, baselines.encode(chains, vocab)[keep]) - values).max())
    if encoder_diff > TOLERANCE:
        raise AdaptationError(f"{fold_id}: encoder.pt does not reproduce FUS-BASE-001 ({encoder_diff})")
    cfg = spec["ISOLATION_FOREST"]["config"]
    forest = IsolationForest(n_estimators=cfg["n_estimators"], random_state=cfg["random_state"])
    forest.fit(_features(chains, cfg["buckets"]))
    keep, values = frozen("ISOLATION_FOREST")
    if not np.array_equal(-forest.score_samples(_features(chains, cfg["buckets"]))[keep], values):
        raise AdaptationError(f"{fold_id}: the refit Isolation Forest does not reproduce FUS-BASE-001; the run stops (F3)")
    scores = {"TRANSFORMER_ENCODER": baselines.score_encoder(model, baselines.encode(eval_chains, vocab)),
              "ISOLATION_FOREST": -forest.score_samples(_features(eval_chains, cfg["buckets"]))}
    return scores, {"encoder_max_abs_diff": encoder_diff, "forest_refit_exact": True}


def window_features(root, fold_id, view):
    """DRIFT-CS-001 window coverage of each evaluation window against the frozen buffer statistics (gate features)."""
    stats = {n: memory_table(root, fold_id, "statistics", n) for n in ("unigrams", "transitions", "node_attributes")}
    unigrams = dict(stats["unigrams"].select("norm_h", "count").iter_rows())
    transitions = set(stats["transitions"].select("prev_h", "next_h").iter_rows())
    attributes = {(f, v): c for f, v, c in stats["node_attributes"].select("field", "value", "count").iter_rows()
                  if f in gate.TOPOLOGY}
    message = dict(view["events"].select("rank", "normalized_message").iter_rows())
    node = {r["rank"]: r for r in view["nodes"].iter_rows(named=True)}
    graph = dict(view["graphs"].select("target_rank", "context_ranks").iter_rows())
    rows = []
    for context, target in view["windows"].sort("target_rank").select("context_ranks", "target_rank").iter_rows():
        gnodes = [node[r] for r in [*(graph.get(target) or []), target] if r in node]
        event, transition, topology = gate.window_coverage([message[r] for r in [*context, target]], gnodes,
                                                           unigrams, transitions, attributes)
        rows.append({"unit": target, "event_coverage": event, "transition_coverage": transition,
                     "topology_coverage": topology, "context_length": (len(context) + 1) / 9})
    return pl.DataFrame(rows).sort("unit")


def gate_predictions(root, fold_id, states, features):
    """FUS-GATE-001 weights and scores of the evaluation windows, after the gate reproduces its buffer outputs."""
    import torch

    model = gate._gate()
    model.load_state_dict(torch.load(io.BytesIO((Path(root) / ADAPT_ROOT / "FUS-GATE-001" / fold_id / "gate.pt").read_bytes())))
    bx, bs, bm, ranks, *_ = gate.buffer_inputs(root, fold_id)
    stored = pl.read_parquet(Path(root) / ADAPT_ROOT / "FUS-GATE-001" / fold_id / "buffer_predictions.parquet")
    with torch.no_grad():
        _, bf = gate.fused(model, bx, bs, bm)
    if stored["target_rank"].to_list() != list(ranks):
        raise AdaptationError(f"{fold_id}: the gate buffer windows differ from FUS-GATE-001")
    gate_diff = float(np.nanmax(np.abs(np.where(bm.sum(axis=1) >= 2, bf.numpy(), np.nan) - stored["score"].to_numpy())))
    if gate_diff > TOLERANCE:
        raise AdaptationError(f"{fold_id}: gate.pt does not reproduce FUS-GATE-001 ({gate_diff})")
    experts = states.select(pl.col("target_rank").alias("unit"), "expert_id",
                            (pl.col("expert_state") == "SCORED").alias("scored"),
                            pl.col("score_calibrated").alias("score"), pl.col("native_uncertainty").alias("native"),
                            "coverage")
    x, s, m, units = gate.assemble(experts, features)
    with torch.no_grad():
        weights, f = gate.fused(model, x, s, m)
    quorum = m.sum(axis=1) >= 2  # as in the frozen buffer outputs: at least two families with a score
    frame = pl.DataFrame({"target_rank": units, **{f"weight_{fam}": weights[:, k].numpy() for k, fam in enumerate(gate.FAMILIES)},
                          "score": np.where(quorum, f.numpy(), np.nan), "status": np.where(quorum, "SCORED", uncertainty.REVIEW)})
    return frame.with_columns(pl.col("score").fill_nan(None).cast(pl.Float64)), gate_diff


def drift_blocks(root, fold_id, view, artifact, fields):
    """DRIFT-CS-001 statistics and state of each full block of 512 consecutive sampled windows (target-rank order)."""
    stats = {n: memory_table(root, fold_id, "statistics", n) for n in ("unigrams", "node_attributes")}
    unigrams, attributes = drift.reference_counts(stats, fields)
    text_h = {r: hash64(m.encode()) for r, m in view["events"].select("rank", "normalized_message").iter_rows()}
    node_values = {row[0]: [(f, drift._value(v)) for f, v in zip(fields, row[1:])]
                   for row in view["nodes"].select("rank", *fields).iter_rows()}
    graph_ranks = {w: [*c, t] for w, c, t in view["graphs"].select("window_id", "context_ranks", "target_rank").iter_rows()}
    windows, block, rows = view["windows"].sort("target_rank"), artifact["block"], []
    for start in range(0, windows.height - block + 1, block):
        part = windows.slice(start, block)
        records = sorted({r for c, t in part.select("context_ranks", "target_rank").iter_rows() for r in (*c, t)})
        nodes = sorted({r for w in part["window_id"] for r in graph_ranks[w]})
        values = [v for r in nodes for v in node_values[r]]
        statistics = drift.block_statistics([text_h[t] for t in part["target_rank"]], [text_h[r] for r in records],
                                            values, unigrams, attributes)
        rows.append({"block": start // block, "first_target_rank": part["target_rank"][0],
                     "last_target_rank": part["target_rank"][-1], "records": len(records), "nodes": len(nodes),
                     "node_values": len(values), **statistics, "state": drift.state(statistics, artifact["thresholds"])})
    return pl.DataFrame(rows)


def unit_predictions(predictions, units):
    """Per method and labeled unit: mean of its SCORED sampled windows, review without one, alert if any window alerted.

    predictions: method, target_rank, score, status, alert, target_effective_ts; units: target_rank, unit_id."""
    joined = predictions.join(units, on="target_rank", how="inner", validate="m:1")
    scored = pl.col("status") == "SCORED"
    return (joined.group_by("method", "unit_id")
            .agg(pl.len().alias("windows"), scored.sum().alias("scored_windows"),
                 pl.col("score").filter(scored).mean().alias("score"), pl.col("alert").any().alias("alert"),
                 pl.col("target_effective_ts").filter(pl.col("alert")).min().alias("first_alert_ts"),
                 pl.col("target_effective_ts").min().alias("first_window_ts"))
            .with_columns(pl.when(pl.col("scored_windows") > 0).then(pl.lit("SCORED"))
                          .otherwise(pl.lit(uncertainty.REVIEW)).alias("status"))
            .sort("method", "unit_id"))


def explanations(spec_methods, fold_id, architecture, predictions, gate_rows, states, windows):
    """EXPL-CS-001 records of every ALERT and UNKNOWN_REVIEW window of the explained methods, each validated."""
    by_window = {}
    for expert, rank, state, reason, value, evidence in states.select(
            "expert_id", "target_rank", "expert_state", "reason", "score_calibrated", "evidence").iter_rows():
        by_window.setdefault(rank, []).append((expert, state, reason, value, json.loads(evidence)))
    context = dict(windows.select("target_rank", "context_ranks").iter_rows())
    gate_by_rank = {r["target_rank"]: r for r in gate_rows.iter_rows(named=True)}
    records = []
    for method in spec_methods:
        frame = predictions.filter(pl.col("method") == method)
        for rank, score, status, alert, limit in frame.select("target_rank", "score", "status", "alert", "threshold").iter_rows():
            if status == "SCORED" and not alert:
                continue
            experts = by_window[rank]
            scored = [e for e, s, *_ in experts if s == "SCORED"]
            records.append(explanation.validate(explanation.explain(
                method, fold_id, rank, [f"{architecture}:{r}" for r in [*context[rank], rank]],
                "ALERT" if alert else "UNKNOWN_REVIEW", float(score) if alert else None, limit,
                explanation._weights(method, scored, gate_by_rank.get(rank)) if alert else {},
                {e: v for e, s, _, v, _ in experts if s == "SCORED"},
                {e: ev for e, s, _, _, ev in experts if s == "SCORED"},
                {e: r for e, s, r, _, _ in experts if s != "SCORED"})))
    return pl.DataFrame(records, schema={k: (pl.Float64 if k in ("score", "threshold") else pl.String)
                                         for k in explanation.FIELDS})


def build_predictions(root, repo_root, scores_root, fold_id):
    """Stage C for one fold: every method's predictions, the unit table, drift blocks and explanations; written once."""
    spec = load_spec(repo_root)
    view_manifest = load_artifact(root, f"{ARTIFACT}/{fold_id}", "view", base=EVAL_BASE)
    view = {t: view_table(root, fold_id, t) for t in ("windows", "events", "graphs", "nodes")}
    architecture = view_manifest["target_architecture"]
    memory, _ = load_frozen_memory(root, fold_id)
    inputs = {name: load_artifact(root, name, fold_id) for name in INPUTS}
    if {m["memory_sha256"] for m in inputs.values()} != {memory["sha256"]}:
        raise AdaptationError(f"{fold_id}: an input artifact was built on another memory")
    cal, unc, drift_artifact = inputs["CAL-CS-001"], inputs["UNC-CS-001"], inputs["DRIFT-CS-001"]
    rows, digests = envelopes(scores_root, root, fold_id)
    reference = pl.read_parquet(Path(root) / ADAPT_ROOT / "UNC-CS-001" / fold_id / "reference.parquet")
    states = expert_states(rows, cal, unc, {e: np.sort(p["native_raw"].to_numpy())
                                            for (e,), p in reference.group_by("expert_id")})
    windows = view["windows"].sort("target_rank")
    if states.group_by("expert_id").len()["len"].to_list() != [windows.height] * len(EXPERTS) \
            or set(states["target_rank"].to_list()) != set(windows["target_rank"].to_list()):
        raise AdaptationError(f"{fold_id}: the envelopes do not cover exactly the view windows")

    fused = baselines.fusion_predictions(
        states.select("expert_id", "target_rank", "expert_state", "reason", "score_calibrated"), unc["quorum"])
    messages = dict(view["events"].select("rank", "normalized_message").iter_rows())
    classic, checks = classic_baselines(root, repo_root, fold_id, _chains(windows, messages))
    features = window_features(root, fold_id, view)
    gate_rows, checks["gate_max_abs_diff"] = gate_predictions(root, fold_id, states, features)
    ranks = windows["target_rank"].to_list()
    thresholds = dict(pl.read_parquet(Path(root) / ADAPT_ROOT / "EXPL-CS-001" / fold_id / "methods.parquet")
                      .select("method", "threshold").iter_rows())
    predictions = pl.concat([
        fused.select(pl.col("baseline_id").alias("method"), "target_rank", pl.col("score_raw").alias("score"), "status",
                     "reason"),
        *[pl.DataFrame({"method": name, "target_rank": ranks, "score": values.tolist(), "status": "SCORED", "reason": None},
                       schema_overrides={"reason": pl.String, "score": pl.Float64}) for name, values in classic.items()],
        gate_rows.select(pl.lit("GATE").alias("method"), "target_rank", "score", "status",
                         pl.when(pl.col("status") == "SCORED").then(None).otherwise(pl.lit("QUORUM")).cast(pl.String)
                         .alias("reason"))])
    if set(predictions["method"].unique()) != set(thresholds):
        raise AdaptationError(f"{fold_id}: the methods differ from the EXPL-CS-001 thresholds")
    predictions = (predictions.with_columns(pl.col("method").replace_strict(thresholds).alias("threshold"))
                   .with_columns(((pl.col("status") == "SCORED") & (pl.col("score") > pl.col("threshold")))
                                 .fill_null(False).alias("alert"))
                   .join(windows.select("target_rank", "window_id", "stratum", "target_effective_ts"), on="target_rank",
                         how="left", validate="m:1")
                   .with_columns((pl.lit(architecture + ":") + pl.col("target_rank").cast(pl.String)).alias("target_record_id"))
                   .sort("method", "target_rank"))
    if not predictions.filter(pl.col("status") == "SCORED")["score"].is_finite().all():
        raise AdaptationError(f"{fold_id}: a non-finite score")

    unit_col = "sequence_id" if architecture == "ARCH-HDFS" else "window_id"
    units = unit_predictions(predictions, windows.select("target_rank", pl.col(unit_col).alias("unit_id")))
    blocks = drift_blocks(root, fold_id, view, drift_artifact, drift.load_spec(repo_root)["topology_fields"])
    window_state = uncertainty.window_states(states, unc["quorum"])
    block_of = pl.DataFrame({"target_rank": ranks, "drift_block": [i // drift_artifact["block"] for i in range(len(ranks))]})
    window_table = (windows.select("target_rank", "window_id", "sequence_id", "stratum", "target_effective_ts",
                                   "context_record_count")
                    .join(window_state, on="target_rank", how="left", validate="1:1")
                    .join(features.rename({"unit": "target_rank"}), on="target_rank", how="left", validate="1:1")
                    .join(block_of, on="target_rank", how="left", validate="1:1")
                    .join(blocks.select(pl.col("block").alias("drift_block"), pl.col("state").alias("drift_state")),
                          on="drift_block", how="left"))
    explained = explanations(explanation.load_spec(repo_root)["explanation"]["methods"], fold_id, architecture,
                             predictions, gate_rows, states, windows)

    summary = (predictions.group_by("method").agg(
        (pl.col("status") == "SCORED").sum().alias("scored"), (pl.col("status") != "SCORED").sum().alias("unknown_review"),
        pl.col("alert").sum().alias("alerts")).sort("method").to_dicts())
    manifest = {
        "artifact_id": ARTIFACT, "stage": "C_predictions", "fold_id": fold_id, "target_architecture": architecture,
        "memory_key": memory["memory_key"], "memory_sha256": memory["sha256"],
        "view_sha256": sha256_file(Path(root) / EVAL_BASE / ARTIFACT / fold_id / "view" / "artifact.json"),
        "evidence_sha256": digests,
        "inputs_sha256": {n: sha256_file(Path(root) / ADAPT_ROOT / n / fold_id / "artifact.json") for n in INPUTS},
        "spec_sha256": spec["sha256"], "builder_sha256": sha256_file(Path(__file__)),
        "label_free_audit": {k: view_manifest[k] for k in ("records", "eligible_windows", "windows", "target_ts_span_us", "rule")},
        "reproduction_checks": checks, "environment": environment(), "unit_rule": UNIT_RULE, "units": units["unit_id"].n_unique(),
        "methods": summary, "gate_mode": "EXPLORATORY",
        "drift": {"blocks": blocks.height, "drift_review": int((blocks["state"] == "DRIFT_REVIEW").sum())},
        "window_unknown_review": int((window_state["window_state"] == uncertainty.REVIEW).sum()),
        "explanations": dict(explained.group_by("method", "state").len()
                             .select(pl.concat_str("method", "state", separator="/"), "len").iter_rows()),
        "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions",
                   {"predictions": predictions, "units": units, "windows": window_table, "expert_states": states.drop("evidence"),
                    "gate_weights": gate_rows, "drift_blocks": blocks, "explanations": explained}, manifest, base=EVAL_BASE)
    return {k: manifest[k] for k in ("reproduction_checks", "units", "methods", "drift", "window_unknown_review",
                                     "explanations")}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="stage C: write the label-blind predictions of each fold")
    build.add_argument("--root", required=True, help="data root holding data/processed/{memory,adaptation,evaluation}")
    build.add_argument("--repo-root", required=True)
    build.add_argument("--scores-root", required=True, help="folder holding <fold>/<EXPERT>.jsonl and their receipts")
    args = parser.parse_args()
    spec = load_spec(args.repo_root)
    print(json.dumps({f: build_predictions(args.root, args.repo_root, args.scores_root, f)
                      for f in spec["folds"] if f != "excluded"}, indent=2, default=str))


if __name__ == "__main__":
    main()
