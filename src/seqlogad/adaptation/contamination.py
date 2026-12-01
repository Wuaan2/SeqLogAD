"""ROB-CONTAM-001 (P4.5): the contaminated-buffer predictions of CONTAM-PROTO-001; label-free, before any label is opened.

Spec: configs/protocols/p4.3-p4.5-prereg-v1.yaml (contamination). Three steps:

* `view` (CPU): 10% of the fold's 8,192 scored buffer targets are drawn once with seed 42; their order nests the rates
  (the first 1% of the draw is inside the first 2%, and so on). Each drawn buffer window gets one synthetic copy made
  with the FUS-GATE-001 mutations (FOREIGN_TARGET, SHUFFLED_CONTEXT, FOREIGN_TOPOLOGY; one type per position, seed 42);
  donors are the FUS-GATE-001 source windows of the fold. The copies are written as a view (message rows, graphs).
* `score`: the frozen seed-42 experts score the copies whose input they read (P2.1-P2.3 on a GPU, P2.4 on a CPU), as
  the EVAL-CS-001 pass scores its view, after the same sanity reproduction.
* `predict` (CPU): for each rate the copies replace their windows in the buffer (the expert scores, and the records'
  text and topology the drift reference counts), and the frozen CAL, UNC, DRIFT and EXPL rules are applied again, as in
  ROB-COLD-001. The evaluation windows are unchanged. Rate 0 must reproduce stage C exactly.
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import numpy as np
import polars as pl

from seqlogad.adaptation import calibration, cold_start, uncertainty
from seqlogad.adaptation.ablation import EXPERTS, load_protocol
from seqlogad.adaptation.eval_pass import ARTIFACT as EVAL, EVAL_BASE, view_table
from seqlogad.adaptation.eval_predict import environment, unit_predictions
from seqlogad.adaptation.explanation import threshold
from seqlogad.adaptation.store import (ADAPT_ROOT, AdaptationError, load_artifact, load_frozen_memory, memory_table,
                                       write_artifact)
from seqlogad.adaptation.synthetic import MUTATIONS, READS, base_windows
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity import score as p26
from seqlogad.evidence.contract import validate
from seqlogad.semantic.prepare import hash64

ARTIFACT = "ROB-CONTAM-001"
RATES = (0.01, 0.02, 0.05, 0.10)
SEED, CHUNK = 42, 256
TASK_OF = {"SEMANTIC_LLAMA": "P2.1", "SEQUENCE_LLAMA_REFERENCE": "P2.2", "SEQUENCE_LIGHTWEIGHT": "P2.3",
           "GTAT_STRUCTURAL_TEMPORAL": "P2.4"}


def _folder(root, fold_id, stage):
    return Path(root) / EVAL_BASE / ARTIFACT / fold_id / stage


def check_protocol(repo_root):
    spec = load_protocol(repo_root)
    if tuple(spec["contamination"]["rates"]) != RATES:
        raise AdaptationError("CONTAM-PROTO-001 rates changed")
    return spec


# ---------------------------------------------------------------- view (CPU)

def draw(targets, rng):
    """The nested contamination order: the first round(rate * n) drawn targets are contaminated at that rate."""
    order = rng.permutation(len(targets))[:round(max(RATES) * len(targets))]
    return [targets[i] for i in order]


def plan(rows, donors, rng, total):
    """One mutation and its donor (or permutation) per drawn window; SHUFFLED_CONTEXT only where it changes the order."""
    out = []
    for k, row in enumerate(rows):
        context, order = list(row["context_messages"]), None
        if len(set(context)) >= 2:
            for _ in range(100):  # a permutation that changes the message order, as FUS-GATE-001
                candidate = rng.permutation(len(context)).tolist()
                if [context[i] for i in candidate] != context:
                    order = candidate
                    break
        feasible = [m for m in MUTATIONS if m != "SHUFFLED_CONTEXT" or order is not None]
        mutation = feasible[int(rng.integers(len(feasible)))]
        donor = donors[int(rng.integers(len(donors)))]["window_id"] if mutation != "SHUFFLED_CONTEXT" else None
        out.append({"order": k, "synthetic_id": f"{mutation}:{row['window_id']}", "mutation": mutation,
                    "window_id": row["window_id"], "target_rank": row["target_rank"],
                    "target_record_id": row["target_record_id"], "donor_window_id": donor,
                    "permutation": order if mutation == "SHUFFLED_CONTEXT" else None,
                    **{f"in_{r}": k < round(r * total) for r in RATES}})
    return out


def build_view(root, repo_root, data_root, graph_root, fold_id):
    """Write the drawn positions, the message rows of the copies P2.1-P2.3 read and the GTAT copies; written once."""
    from seqlogad.graph.contracts import load_graph_nodes, load_graph_windows

    spec = check_protocol(repo_root)
    memory, _ = load_frozen_memory(root, fold_id)
    target = memory["memory_key"].split("/")[1]
    scores = memory_table(root, fold_id, "buffer_scores", "scores").with_columns(
        pl.col("target_record_id").str.split(":").list.last().cast(pl.Int64).alias("target_rank"))
    windows = memory_table(root, fold_id, "statistics", "windows")
    scored = windows.filter(pl.col("window_id").is_in(
        scores.filter(pl.col("expert_id") == "SEQUENCE_LIGHTWEIGHT")["unit_id"].implode())).sort("target_rank")
    common = set.intersection(*(set(p["target_rank"].to_list()) for (_,), p in scores.group_by("expert_id")))
    if scored.height != 8192 or set(scored["target_rank"].to_list()) != common:
        raise AdaptationError(f"{fold_id}: the scored buffer windows are not the 8,192 common targets")
    rng = np.random.default_rng(SEED)
    drawn = draw(scored.to_dicts(), rng)
    events = memory_table(root, fold_id, "statistics", "events")
    message = {(target, r): m for r, m in events.select("rank", "normalized_message").iter_rows()}
    rows = p26.hydrate([dict(r) for r in drawn], message)
    donors = base_windows(data_root, fold_id)  # the FUS-GATE-001 source windows of the fold, as hydrated rows
    positions = plan(rows, donors, rng, scored.height)

    by_donor = {d["window_id"]: d for d in donors}
    copies = []
    for row, item in zip(rows, positions):
        if item["mutation"] == "FOREIGN_TOPOLOGY":
            continue  # P2.1-P2.3 read no topology: they keep the original buffer score
        copy = dict(row, window_id=item["synthetic_id"], synthetic_id=item["synthetic_id"], mutation=item["mutation"])
        if item["mutation"] == "FOREIGN_TARGET":
            copy["target_message"] = by_donor[item["donor_window_id"]]["target_message"]
        else:
            copy["context_messages"] = [row["context_messages"][i] for i in item["permutation"]]
        copies.append(copy)

    source_nodes = {(r["architecture_id"], r["rank"]): r for r in load_graph_nodes(graph_root, fold_id)
                    .filter(pl.col("partition") == "SOURCE_VALIDATION").iter_rows(named=True)}
    source_graphs = {r["window_id"]: r for r in load_graph_windows(graph_root, fold_id, "val").iter_rows(named=True)}
    nodes = memory_table(root, fold_id, "statistics", "nodes")
    graphs = memory_table(root, fold_id, "statistics", "graphs")
    node = {r["rank"]: r for r in nodes.iter_rows(named=True)}
    graph = {r["window_id"]: r for r in graphs.iter_rows(named=True)}
    shuffled = {c["synthetic_id"]: c["context_messages"] for c in copies if c["mutation"] == "SHUFFLED_CONTEXT"}
    context_of = {r["window_id"]: r["context_ranks"] for r in rows}
    extra_nodes, extra_graphs = [], []
    for item in positions:  # graph_copies of FUS-GATE-001, on the target buffer graphs
        g = graph[item["window_id"]]
        part, ranks = f"SYN:{item['synthetic_id']}", list(g["context_ranks"] or []) + [g["target_rank"]]
        copy = [dict(node[r], partition=part) for r in ranks]
        if item["mutation"] == "FOREIGN_TARGET":
            donor = source_graphs[item["donor_window_id"]]
            copy[-1]["event_text"] = source_nodes[(donor["architecture_id"], donor["target_rank"])]["event_text"]
        elif item["mutation"] == "SHUFFLED_CONTEXT":
            at = {r: k for k, r in enumerate(ranks)}
            for r, text in zip(context_of[item["window_id"]], shuffled[item["synthetic_id"]]):
                if r in at:
                    copy[at[r]]["event_text"] = text
        else:
            donor = source_graphs[item["donor_window_id"]]
            donor_nodes = [source_nodes[(donor["architecture_id"], r)]
                           for r in list(donor["context_ranks"] or []) + [donor["target_rank"]]]
            for k, record in enumerate(copy):
                record["component_text"] = donor_nodes[k % len(donor_nodes)]["component_text"]
                record["location"] = donor_nodes[k % len(donor_nodes)]["location"]
        extra_nodes.extend(copy)
        extra_graphs.append(dict(g, window_id=item["synthetic_id"], partition=part))

    tables = {"positions": pl.DataFrame(positions, schema_overrides={"permutation": pl.List(pl.Int64),
                                                                     "donor_window_id": pl.String}),
              "rows": pl.DataFrame(copies), "graphs": pl.DataFrame(extra_graphs, schema=graphs.schema),
              "nodes": pl.DataFrame(extra_nodes, schema=nodes.schema)}
    manifest = {"artifact_id": ARTIFACT, "stage": "P4.5_view", "fold_id": fold_id, "target_architecture": target,
                "protocol_sha256": spec["sha256"], "memory_sha256": memory["sha256"], "seed": SEED,
                "drawn": len(positions), "per_rate": {str(r): round(r * scored.height) for r in RATES},
                "mutations": dict(pl.DataFrame(positions).group_by("mutation").len().sort("mutation").iter_rows()),
                "donor_pool": {"windows": len(donors), "rule": "FUS-GATE-001 base windows (source checkpoint-selection)"},
                "message_rows": len(copies), "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "view", tables, manifest, base=EVAL_BASE)
    return {k: manifest[k] for k in ("drawn", "per_rate", "mutations", "message_rows", "donor_pool")}


# ---------------------------------------------------------------- score (one expert, one fold, resumable)

def contam_table(view_root, fold_id, name):
    return pl.read_parquet(_folder(view_root, fold_id, "view") / f"{name}.parquet")


@contextmanager
def copy_graphs(view_root, fold_id):
    """Let the frozen P2.4 scorer see the GTAT copies next to its own validation graphs (for the sanity check)."""
    from seqlogad.graph import contracts

    load_nodes, load_windows = contracts.load_graph_nodes, contracts.load_graph_windows

    def with_nodes(root, fold):
        frame = load_nodes(root, fold)
        return pl.concat([frame, contam_table(view_root, fold_id, "nodes").select(frame.columns)], how="vertical_relaxed")

    def with_windows(root, fold, partition):
        frame = load_windows(root, fold, partition)
        return pl.concat([frame, contam_table(view_root, fold_id, "graphs").select(frame.columns)], how="vertical_relaxed")

    contracts.load_graph_nodes, contracts.load_graph_windows = with_nodes, with_windows
    try:
        yield
    finally:
        contracts.load_graph_nodes, contracts.load_graph_windows = load_nodes, load_windows


def task_rows(view_root, fold_id, task):
    if task == "P2.4":
        return [{"window_id": r["synthetic_id"], "target_record_id": r["target_record_id"]}
                for r in contam_table(view_root, fold_id, "positions").iter_rows(named=True)]
    return contam_table(view_root, fold_id, "rows").filter(pl.col("mutation").is_in(READS[task])).to_dicts()


def score_task(task, target, *, repo_root, view_root, data_root, semantic_root, graph_root, final_zip, output_root,
               work_root, device="cuda"):
    """Score the copies one frozen expert reads after its sanity check; EVID-CS-001 envelopes, resumable."""
    check_protocol(repo_root)
    fold_id, expert = p26.FOLDS[target], p26.TASKS[task]
    load_artifact(view_root, f"{ARTIFACT}/{fold_id}", "view", base=EVAL_BASE)  # re-hashes the view
    folder = Path(output_root) / fold_id
    folder.mkdir(parents=True, exist_ok=True)
    out, receipt_path = folder / f"{expert}.jsonl", folder / f"{expert}.receipt.json"
    if receipt_path.is_file():
        print(f"{task}_{target}=SKIP_COMPLETED", flush=True)
        return p26.read(receipt_path)
    rows = task_rows(view_root, fold_id, task)
    done = p26._done(out)
    remaining = [row for row in rows if row["target_record_id"] not in done]
    run = p26.extract_run(final_zip, task, target, work_root)
    sanity = p26.read(run / "sanity-evidence.json")
    with copy_graphs(view_root, fold_id) if task == "P2.4" else nullcontext():
        if task == "P2.1":
            score, reproduce, model = p26.semantic_scorer(repo_root, run, semantic_root, fold_id)
        elif task == "P2.4":
            score, one, model = p26.gtat_scorer(repo_root, run, graph_root, fold_id, device)
        else:
            score, one, model = p26.sequence_scorer(repo_root, run, lightweight=task == "P2.3")
    if task != "P2.1":  # the run's own stored validation window, as in the P2.6, P3.2, P3.7 and P4.2 passes
        val = pl.read_parquet(Path(data_root) / "folds" / fold_id / "sequence/val/windows.parquet")
        sample = p26.hydrate(val.filter(pl.col("window_id") == sanity["unit_id"]).to_dicts(),
                             p26._messages(data_root, fold_id))
        if len(sample) != 1:
            raise AdaptationError(f"{task} sanity window not found in the sequence bundle")
        reproduce = lambda _: one(sample[0])["score_raw"]  # noqa: E731
    reproduced, expected = reproduce(sanity), sanity["score_raw"]
    check = {"expected": expected, "reproduced": reproduced, "abs_diff": abs(reproduced - expected),
             "pass": math.isclose(reproduced, expected, rel_tol=p26.REL_TOL, abs_tol=p26.ABS_TOL)}
    print(json.dumps({"task": task, "target": target, "sanity_reproduction": check}), flush=True)
    if not check["pass"]:
        raise AdaptationError(f"{task} {target} cannot reproduce its sanity evidence; refusing to score")
    start = time.monotonic()
    with out.open("a", encoding="utf-8") as handle:
        for begin in range(0, len(remaining), CHUNK):
            chunk = remaining[begin:begin + CHUNK]
            for row, native in zip(chunk, score(chunk)):
                envelope = validate(p26.convert(native))
                if envelope["target_record_id"] != row["target_record_id"]:
                    raise AdaptationError("a scored envelope does not match its copy")
                handle.write(json.dumps(envelope, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            print(json.dumps({"task": task, "target": target, "scored": len(rows) - len(remaining) + begin + len(chunk),
                              "of": len(rows)}), flush=True)
    envelopes = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    if sorted(e["target_record_id"] for e in envelopes) != sorted(r["target_record_id"] for r in rows):
        raise AdaptationError(f"{task} {target}: the envelopes do not cover exactly the copies it reads")
    view = _folder(view_root, fold_id, "view")
    receipt = {"schema": "SEQLOGAD-P4.5-CONTAM-SCORING-RECEIPT-1", "task": task, "expert_id": expert, "fold_id": fold_id,
               "final_zip_sha256": p26.FINAL_SHA256[task], "run_id": run.name, "sanity_reproduction": check,
               "windows": len(rows), "reads": list(READS[task]), "view_sha256": sha256_file(view / "artifact.json"),
               "status_counts": {s: sum(e["status"] == s for e in envelopes) for s in ("VALID", "LOW_COVERAGE", "ABSTAIN")},
               "evidence_sha256": sha256_file(out), "seconds_this_session": time.monotonic() - start,
               "seconds_per_window": (time.monotonic() - start) / max(1, len(remaining)), "labels_read": False}
    p26.dump(receipt_path, receipt)
    del model
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass
    print(f"{task}_{target}=CONTAM_SCORED", flush=True)
    return receipt


# ---------------------------------------------------------------- predict (CPU)

def copy_scores(scores_root, root, fold_id):
    """Each expert's copy envelopes, checked against their receipts and the view."""
    view_sha = sha256_file(_folder(root, fold_id, "view") / "artifact.json")
    frames, digests = [], {}
    for expert, task in TASK_OF.items():
        path = Path(scores_root) / fold_id / f"{expert}.jsonl"
        receipt = json.loads((Path(scores_root) / fold_id / f"{expert}.receipt.json").read_text(encoding="utf-8"))
        digests[expert] = sha256_file(path)
        if receipt["evidence_sha256"] != digests[expert] or receipt["view_sha256"] != view_sha \
                or not receipt["sanity_reproduction"]["pass"] or receipt["labels_read"]:
            raise AdaptationError(f"{fold_id}: {path} does not match its receipt or the view")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        frames.append(pl.DataFrame({
            "expert_id": expert, "target_rank": [int(r["target_record_id"].rsplit(":", 1)[1]) for r in rows],
            "copy_status": [r["status"] for r in rows], "copy_score": [r["score_raw"] for r in rows],
            "copy_native": [r["uncertainty"] for r in rows]},
            schema_overrides={"copy_score": pl.Float64, "copy_native": pl.Float64}))
    return pl.concat(frames), digests


def contaminated(buffer, copies, positions, rate):
    """Buffer expert rows with the copies of the rate in place of their windows (only for experts that read them)."""
    kept = positions.filter(pl.col(f"in_{rate}"))
    read = pl.concat([kept.select("target_rank", "mutation").with_columns(pl.lit(e).alias("expert_id"))
                      .filter(pl.col("mutation").is_in(READS[t])) for e, t in TASK_OF.items()])
    swap = read.join(copies, on=["expert_id", "target_rank"], how="left", validate="1:1")
    if swap["copy_status"].null_count():
        raise AdaptationError("a copy an expert reads has no score")
    return (buffer.join(swap.drop("mutation"), on=["expert_id", "target_rank"], how="left")
            .with_columns(pl.coalesce("copy_status", "status").alias("status"),
                          pl.when(pl.col("copy_status").is_not_null()).then(pl.col("copy_score"))
                          .otherwise(pl.col("score_raw")).alias("score_raw"),
                          pl.when(pl.col("copy_status").is_not_null()).then(pl.col("copy_native"))
                          .otherwise(pl.col("native_raw")).alias("native_raw"))
            .drop("copy_status", "copy_score", "copy_native"))


def contaminated_statistics(stats, early, view, positions, rate, donors):
    """The burn-in text and topology the drift reference counts, with the copies of the rate in place."""
    kept = positions.filter(pl.col(f"in_{rate}"))
    foreign = kept.filter(pl.col("mutation") == "FOREIGN_TARGET")
    text = dict(zip(foreign["target_rank"].to_list(), [donors[d] for d in foreign["donor_window_id"].to_list()]))
    events = stats["events"].with_columns(pl.col("rank").replace_strict(text, default=None, return_dtype=pl.String)
                                          .fill_null(pl.col("normalized_message")).alias("normalized_message"))
    early = early.with_columns(pl.col("rank").replace_strict({r: hash64(m.encode()) for r, m in text.items()},
                                                             default=None, return_dtype=early["norm_h"].dtype)
                               .fill_null(pl.col("norm_h")).alias("norm_h"))
    topology = view["nodes"].filter(pl.col("partition").is_in(
        [f"SYN:{s}" for s in kept.filter(pl.col("mutation") == "FOREIGN_TOPOLOGY")["synthetic_id"].to_list()]))
    changed = {r: (c, l) for r, c, l in topology.select("rank", "component_text", "location").iter_rows()}
    nodes = stats["nodes"].with_columns(
        pl.col("rank").replace_strict({r: v[0] for r, v in changed.items()}, default=None, return_dtype=pl.String)
        .fill_null(pl.col("component_text")).alias("component_text"),
        pl.col("rank").replace_strict({r: v[1] for r, v in changed.items()}, default=None, return_dtype=pl.String)
        .fill_null(pl.col("location")).alias("location")) if changed else stats["nodes"]
    return dict(stats, events=events, nodes=nodes), early


def build_predictions(root, repo_root, pass_root, scores_root, data_root, fold_id):
    """Rate 0 (the clean buffer, which must reproduce stage C) and every CONTAM-PROTO-001 rate; written once."""
    from seqlogad.protocol.buffer import load_buffer_contract
    from seqlogad.protocol.chronology import SEG_EARLY, load_stream_frame

    spec = check_protocol(repo_root)
    view_manifest = load_artifact(root, f"{ARTIFACT}/{fold_id}", "view", base=EVAL_BASE)
    view = {t: contam_table(root, fold_id, t) for t in ("positions", "nodes")}
    positions = view["positions"]
    stage_c = load_artifact(root, f"{EVAL}/{fold_id}", "predictions", base=EVAL_BASE)
    folder = Path(root) / EVAL_BASE / EVAL / fold_id / "predictions"
    target = stage_c["target_architecture"]
    memory, manifests = load_frozen_memory(root, fold_id)
    unc, drift_artifact = load_artifact(root, "UNC-CS-001", fold_id), load_artifact(root, "DRIFT-CS-001", fold_id)
    quorum, cal_spec = unc["quorum"], calibration.load_spec(repo_root)
    minimum = uncertainty.load_spec(repo_root)["expert"]["native_uncertainty"]["minimum"]
    fields, block = drift_artifact["topology_fields"], drift_artifact["block"]
    receipts = manifests["prototypes"]["pass_receipts"]
    native = pl.concat([uncertainty._pass_uncertainty(pass_root, fold_id, e, receipts[e]["evidence_sha256"])
                        .select("unit_id", "native_raw").with_columns(pl.lit(e).alias("expert_id")) for e in EXPERTS])
    buffer = (memory_table(root, fold_id, "buffer_scores", "scores")
              .join(native, on=["expert_id", "unit_id"], how="left", validate="1:1")
              .with_columns(pl.col("target_record_id").str.split(":").list.last().cast(pl.Int64).alias("target_rank")))
    copies, digests = copy_scores(scores_root, root, fold_id)
    eval_raw = pl.read_parquet(folder / "expert_states.parquet").select("expert_id", "target_rank", "status", "score_raw",
                                                                       "native_raw")
    stats = {n: memory_table(root, fold_id, "statistics", n) for n in ("windows", "events", "nodes", "graphs")}
    stream = load_stream_frame(root, target).select("rank", "effective_ts", "gid", "norm_h", "flags", "segment")
    early = stream.filter(pl.col("segment") == SEG_EARLY).drop("segment").sort("rank")
    donors = {d["window_id"]: d["target_message"] for d in base_windows(data_root, fold_id)}
    eval_view = {t: view_table(root, fold_id, t) for t in ("windows", "events", "graphs", "nodes")}
    windows = pl.read_parquet(folder / "windows.parquet").select("target_rank", "window_id", "sequence_id",
                                                                 "target_effective_ts")
    minima = load_buffer_contract(repo_root).minima
    unit_col = "sequence_id" if target == "ARCH-HDFS" else "window_id"

    frames, units, drifts, window_rows, per_rate = [], [], [], [], {}
    for rate in (0.0, *RATES):
        part = buffer if rate == 0.0 else contaminated(buffer, copies, positions, rate)
        part_stats, part_early = (stats, early) if rate == 0.0 else contaminated_statistics(
            stats, early, view, positions, rate, donors)
        entries = cold_start.anchors(part, cold_start.OPEN, cal_spec)
        references = cold_start.native_references(part, cold_start.OPEN, minimum)
        buffer_rows = cold_start.method_rows(cold_start.states_under(part, entries, references), quorum)
        limits = {}
        for m in cold_start.METHODS:
            values = buffer_rows.filter((pl.col("method") == m) & (pl.col("status") == "SCORED"))["score"].to_numpy()
            limits[m] = threshold(values) if values.size else None
        states = cold_start.states_under(eval_raw, entries, references)
        rows = (cold_start.method_rows(states, quorum)
                .with_columns(pl.col("method").replace_strict(limits, return_dtype=pl.Float64).alias("threshold"))
                .with_columns(((pl.col("status") == "SCORED") & (pl.col("score") > pl.col("threshold")))
                              .fill_null(False).alias("alert"))
                .join(windows, on="target_rank", how="left", validate="m:1"))
        counts, drift_limits, _ = cold_start.drift_reference(part_stats, part_early, cold_start.OPEN, block, fields)
        blocks = cold_start.eval_drift(eval_view, counts, drift_limits, block, fields)
        units.append(unit_predictions(rows.drop("sequence_id", "window_id"),
                                      windows.select("target_rank", pl.col(unit_col).alias("unit_id")))
                     .with_columns(pl.lit(rate).alias("rate")))
        frames.append(rows.drop("sequence_id").with_columns(pl.lit(rate).alias("rate")))
        drifts.append(blocks.with_columns(pl.lit(rate).alias("rate")))
        window_rows.append(uncertainty.window_states(states, quorum).with_columns(pl.lit(rate).alias("rate")))
        per_rate[str(rate)] = {
            "contaminated_targets": 0 if rate == 0.0 else int(positions[f"in_{rate}"].sum()),
            "readiness": cold_start.readiness(part_early, minima),
            "anchors": {e: {k: a[k] for k in ("status", "n_reference", "low", "high")} for e, a in entries.items()},
            "thresholds": limits, "drift_thresholds": drift_limits,
            "failure_log": {
                "unknown_review_share": dict(rows.group_by("method").agg((pl.col("status") != "SCORED").mean())
                                             .sort("method").iter_rows()),
                "alert_rate": dict(rows.group_by("method").agg(pl.col("alert").mean()).sort("method").iter_rows()),
                "drift_review_share": float((blocks["state"] == "DRIFT_REVIEW").mean())}}

    cal = load_artifact(root, "CAL-CS-001", fold_id)
    expl = dict(pl.read_parquet(Path(root) / ADAPT_ROOT / "EXPL-CS-001" / fold_id / "methods.parquet")
                .select("method", "threshold").iter_rows())
    clean, mine = per_rate["0.0"], frames[0].sort("method", "target_rank")
    theirs = pl.read_parquet(folder / "predictions.parquet").filter(pl.col("method").is_in(list(cold_start.METHODS))) \
        .sort("method", "target_rank")
    checks = {"anchors": all(clean["anchors"][e]["low"] == cal["experts"][e]["low"]
                             and clean["anchors"][e]["high"] == cal["experts"][e]["high"] for e in EXPERTS),
              "thresholds": all(clean["thresholds"][m] == expl[m] for m in cold_start.METHODS),
              "scores": mine["score"].equals(theirs["score"]) and mine["status"].to_list() == theirs["status"].to_list(),
              "alerts": mine["alert"].to_list() == theirs["alert"].to_list(),
              "drift_thresholds": clean["drift_thresholds"] == drift_artifact["thresholds"],
              "drift_states": drifts[0]["state"].to_list()
              == pl.read_parquet(folder / "drift_blocks.parquet")["state"].to_list()}
    if not all(checks.values()):
        raise AdaptationError(f"{fold_id}: the clean buffer does not reproduce stage C ({checks})")
    manifest = {
        "artifact_id": ARTIFACT, "stage": "P4.5_predictions", "fold_id": fold_id, "target_architecture": target,
        "protocol_sha256": spec["sha256"], "view_sha256": sha256_file(_folder(root, fold_id, "view") / "artifact.json"),
        "stage_c_predictions_sha256": sha256_file(folder / "artifact.json"), "copy_scores_sha256": digests,
        "memory_sha256": memory["sha256"], "rates": per_rate, "reproduction_checks_clean_buffer": checks,
        "view": {k: view_manifest[k] for k in ("drawn", "per_rate", "mutations")},
        "controlled_drift": "metrics stage: EW AP and FAR on the EVAL-CS-001 DRIFT_REVIEW blocks vs the others",
        "environment": environment(), "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions",
                   {"predictions": pl.concat(frames), "units": pl.concat(units), "windows": pl.concat(window_rows),
                    "drift_blocks": pl.concat(drifts)}, manifest, base=EVAL_BASE)
    return {"reproduction_checks_clean_buffer": checks,
            "rates": {r: {"contaminated_targets": v["contaminated_targets"], "readiness": v["readiness"]["state"],
                          **v["failure_log"]} for r, v in per_rate.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("view", help="draw the positions and write the copies (CPU)")
    for name in ("--root", "--repo-root", "--data-root", "--graph-root"):
        make.add_argument(name, required=True)
    make.add_argument("--fold", action="append", required=True)
    run = sub.add_parser("score", help="score the copies with frozen experts")
    for name in ("--repo-root", "--view-root", "--data-root", "--output-root", "--work-root"):
        run.add_argument(name, required=True)
    run.add_argument("--semantic-root")
    run.add_argument("--graph-root")
    run.add_argument("--final", action="append", required=True, help="TASK=path to its seed-42 FINAL ZIP")
    run.add_argument("--tasks", default="P2.3,P2.2,P2.1")
    run.add_argument("--targets", default="BGL,HDFS")
    run.add_argument("--device", default="cuda")
    predict = sub.add_parser("predict", help="rebuild the adaptation layer for every rate (CPU)")
    for name in ("--root", "--repo-root", "--pass-root", "--scores-root", "--data-root"):
        predict.add_argument(name, required=True)
    predict.add_argument("--fold", action="append", required=True)
    args = parser.parse_args()
    if args.command == "view":
        for fold_id in args.fold:
            print(json.dumps({fold_id: build_view(args.root, args.repo_root, args.data_root, args.graph_root, fold_id)},
                             indent=1, default=str), flush=True)
    elif args.command == "score":
        finals = dict(item.split("=", 1) for item in args.final)
        for task in args.tasks.split(","):
            for target in args.targets.split(","):
                score_task(task, target, repo_root=args.repo_root, view_root=args.view_root, data_root=args.data_root,
                           semantic_root=args.semantic_root, graph_root=args.graph_root, final_zip=finals[task],
                           output_root=args.output_root, work_root=args.work_root, device=args.device)
        print("P4.5_CONTAM_SCORING=COMPLETE", flush=True)
    else:
        for fold_id in args.fold:
            print(json.dumps({fold_id: build_predictions(args.root, args.repo_root, args.pass_root, args.scores_root,
                                                         args.data_root, fold_id)}, indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
