"""EVAL-CS-001 (P4.2): the view and the scoring pass of the locked target evaluation (EVAL-PROTO-001).

Stage A (`view`, CPU): the label-blind sample of TARGET_EVALUATION windows of each fold (one per chronological
stratum, its position fixed by SHA-256), their messages and their GTAT graphs, built from the frozen stream with the
P2.2 window rule; written once. Stage B (`score`): one frozen expert over the view, resumable, writing EVID-CS-001
envelopes. No label is read here; labels are opened only by the metrics stage, after the prediction manifest is hashed.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import polars as pl
import yaml

from seqlogad.adaptation.store import AdaptationError, load_artifact, write_artifact
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity import score as p26
from seqlogad.evidence.contract import validate
from seqlogad.memory.build import NORMALIZER, normalized_texts
from seqlogad.semantic.contracts import membership
from seqlogad.sequence.prepare import _sequence_id, _window_id

SPEC = "configs/protocols/eval-protocol-v1.yaml"
SIGNATURE = "configs/protocols/p4.1-signature-v1.yaml"
EVAL_BASE = "data/processed/evaluation"
ARTIFACT = "EVAL-CS-001"
PARTITION = "TARGET_EVALUATION"
CONTEXT, CHUNK = 8, 256
TABLES = ("windows", "events", "graphs", "nodes", "rows")


def load_spec(repo_root):
    """The signed EVAL-PROTO-001; an edited protocol is refused (the P4.1 signature binds its SHA-256)."""
    path, signature = Path(repo_root) / SPEC, Path(repo_root) / SIGNATURE
    bound = yaml.safe_load(signature.read_text(encoding="utf-8"))["eval_protocol_signature"]["protocol"]["sha256"]
    if sha256_file(path) != bound:
        raise AdaptationError("EVAL-PROTO-001 changed after it was signed; a change needs a new protocol version")
    return dict(yaml.safe_load(path.read_text(encoding="utf-8"))["eval_protocol"], sha256=bound)


def strata_positions(n, k, fold_id):
    """One position per chronological stratum of n eligible windows, fixed by SHA-256 (no RNG)."""
    if n < k:
        raise AdaptationError(f"{fold_id}: {n} eligible windows, fewer than the {k} strata")
    out = []
    for s in range(k):
        lo, hi = s * n // k, (s + 1) * n // k
        out.append(lo + int(hashlib.sha256(f"EVAL-PROTO-001:{fold_id}:{s}".encode()).hexdigest(), 16) % (hi - lo))
    return out


def sample_windows(frame, architecture, fold_id, k):
    """The sampled windows, with the P2.2 group-tail contexts (8 records) inside the partition; and the eligible count.

    frame: the partition's records (rank, effective_ts, gid). A record is eligible when its group already has a record."""
    frame = frame.sort("rank").with_columns(pl.when(pl.col("gid") >= 0).then(pl.col("gid")).otherwise(-1).alias("group"))
    frame = frame.with_columns(pl.int_range(pl.len()).over("group").alias("position"))
    eligible = frame.filter(pl.col("position") >= 1)
    chosen = eligible.select(pl.all().gather(strata_positions(eligible.height, k, fold_id))).with_row_index("stratum")
    groups = {g: (r, t) for g, r, t in frame.filter(pl.col("group").is_in(chosen["group"].unique().implode()))
              .group_by("group").agg("rank", "effective_ts").iter_rows()}
    rows = []
    for stratum, rank, ts, group, position in chosen.select("stratum", "rank", "effective_ts", "group", "position").iter_rows():
        ranks, stamps = groups[group]
        rows.append({"window_id": _window_id(architecture, PARTITION, rank), "architecture_id": architecture,
                     "partition": PARTITION,
                     "sequence_id": _sequence_id(architecture, PARTITION, f"G{group}" if group >= 0 else "GLOBAL"),
                     "target_rank": rank, "context_ranks": ranks[max(0, position - CONTEXT):position],
                     "context_record_count": min(position, CONTEXT), "target_effective_ts": ts,
                     "context_last_effective_ts": stamps[position - 1], "stratum": stratum})
    return pl.DataFrame(rows, schema_overrides={"context_ranks": pl.List(pl.Int64), "stratum": pl.Int64}), eligible.height


def build_view(root, repo_root, fold_id):
    """Stage A for one fold: sample, messages (checked against the stream norm_h) and GTAT graphs; written once."""
    from seqlogad.graph.prepare import _attach_fields, _scan, build_partition_graphs, declared_files, load_graph_view
    from seqlogad.protocol.architectures import ADAPTERS, ARCHITECTURES
    from seqlogad.protocol.chronology import SEG_LATE, SEG_MID, load_stream_frame

    spec = load_spec(repo_root)
    fold = json.loads((Path(root) / "data/processed/protocol/folds" / f"{fold_id}.json").read_text(encoding="utf-8"))
    member = fold["partitions"][PARTITION]["members"][0]
    target = member["architecture_id"]
    if fold["target_labels_read"] is not False or spec["folds"][fold_id]["target"] != target:
        raise AdaptationError(f"{fold_id}: the fold does not match EVAL-PROTO-001")
    frame = load_stream_frame(root, target).filter(pl.col("segment").is_in([SEG_MID, SEG_LATE])).sort("rank")
    if membership(frame["rank"]) != member["membership_sha256"]:
        raise AdaptationError(f"{fold_id}: stream MID/LATE ranks differ from the frozen TARGET_EVALUATION")
    windows, eligible = sample_windows(frame.select("rank", "effective_ts", "gid"), target, fold_id,
                                       spec["selection"]["windows"])
    arch = ARCHITECTURES[target]
    files = declared_files(target, Path(root) / arch.raw_root)
    scanned, _ = _scan(files, ADAPTERS[arch.adapter])
    members = scanned.join(frame.select("rank"), on="rank", how="semi").sort("rank")
    if not members.select("rank", "effective_ts", "gid").equals(frame.select("rank", "effective_ts", "gid")):
        raise AdaptationError(f"{target}: raw chronology differs from the frozen stream")
    _, graph_view = load_graph_view(Path(root))
    graphs, keys = build_partition_graphs(target, PARTITION, members.drop("file_position"), windows.drop("stratum"),
                                          graph_view)
    sequence = set(windows["target_rank"].to_list()) | {r for c in windows["context_ranks"].to_list() for r in c}
    positions = members.filter(pl.col("rank").is_in(list(sequence | set(keys["rank"].to_list())))).select(
        "rank", "file_position")
    texts = normalized_texts(root, target, positions, frame.select("rank", "norm_h"))
    events = frame.select("rank", "effective_ts", "gid").filter(pl.col("rank").is_in(list(sequence))).join(
        texts, on="rank", how="inner", validate="1:1").sort("rank").with_columns(
        pl.lit(target).alias("architecture_id"), pl.lit(PARTITION).alias("partition"),
        pl.concat_str([pl.lit(target), pl.lit(":"), pl.col("rank")]).alias("record_id"))
    if events.height != len(sequence):
        raise AdaptationError(f"{target}: a window references a record with no text")
    nodes = keys.join(members.select("rank", "file_position", "effective_ts"), on="rank", how="left").join(
        texts, on="rank", how="left").with_columns(pl.lit(PARTITION).alias("partition"))
    nodes = _attach_fields(target, files, nodes, graph_view, Path(root) / NORMALIZER, Path(root))
    message = {(target, r): m for r, m in events.select("rank", "normalized_message").iter_rows()}
    rows = pl.DataFrame(p26.hydrate(windows.drop("stratum").to_dicts(), message))
    span = windows.select(pl.col("target_effective_ts").min().alias("first"), pl.col("target_effective_ts").max().alias("last"))
    manifest = {"artifact_id": ARTIFACT, "stage": "A_view", "fold_id": fold_id, "target_architecture": target,
                "partition": PARTITION, "membership_sha256": member["membership_sha256"], "records": frame.height,
                "eligible_windows": eligible, "windows": windows.height, "graphs_scored": int((graphs["status"] == "SCORED").sum()),
                "target_ts_span_us": span.row(0), "rule": spec["selection"]["rule"], "spec_sha256": spec["sha256"],
                "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "view",
                   {"windows": windows, "events": events.drop("gid"), "graphs": graphs, "nodes": nodes, "rows": rows},
                   manifest, base=EVAL_BASE)
    return {k: manifest[k] for k in ("records", "eligible_windows", "windows", "graphs_scored", "target_ts_span_us")}


# ---------------------------------------------------------------- stage B

def view_table(view_root, fold_id, name):
    return pl.read_parquet(Path(view_root) / EVAL_BASE / ARTIFACT / fold_id / "view" / f"{name}.parquet")


@contextmanager
def view_graphs(view_root, fold_id):
    """Let the frozen P2.4 scorer see the evaluation graphs next to its own validation graphs (for the sanity check)."""
    from seqlogad.graph import contracts

    load_nodes, load_windows = contracts.load_graph_nodes, contracts.load_graph_windows

    def with_nodes(root, fold):
        frame = load_nodes(root, fold)
        return pl.concat([frame, view_table(view_root, fold_id, "nodes").select(frame.columns)], how="vertical_relaxed")

    def with_windows(root, fold, partition):
        frame = load_windows(root, fold, partition)
        return pl.concat([frame, view_table(view_root, fold_id, "graphs").select(frame.columns)], how="vertical_relaxed")

    contracts.load_graph_nodes, contracts.load_graph_windows = with_nodes, with_windows
    try:
        yield
    finally:
        contracts.load_graph_nodes, contracts.load_graph_windows = load_nodes, load_windows


def score_task(task, target, *, repo_root, view_root, data_root, semantic_root, graph_root, final_zip, output_root,
               work_root, device="cuda"):
    """Score the view with one frozen expert after its sanity check; EVID-CS-001 envelopes, resumable."""
    load_spec(repo_root)
    fold_id, expert = p26.FOLDS[target], p26.TASKS[task]
    load_artifact(view_root, f"{ARTIFACT}/{fold_id}", "view", base=EVAL_BASE)  # re-hashes the view
    folder = Path(output_root) / fold_id
    folder.mkdir(parents=True, exist_ok=True)
    out, receipt_path = folder / f"{expert}.jsonl", folder / f"{expert}.receipt.json"
    if receipt_path.is_file():
        print(f"{task}_{target}=SKIP_COMPLETED", flush=True)
        return p26.read(receipt_path)
    rows = view_table(view_root, fold_id, "rows").to_dicts()
    done = p26._done(out)
    remaining = [row for row in rows if row["target_record_id"] not in done]
    run = p26.extract_run(final_zip, task, target, work_root)
    sanity = p26.read(run / "sanity-evidence.json")
    with view_graphs(view_root, fold_id) if task == "P2.4" else nullcontext():
        if task == "P2.1":
            score, reproduce, model = p26.semantic_scorer(repo_root, run, semantic_root, fold_id)
        elif task == "P2.4":
            score, one, model = p26.gtat_scorer(repo_root, run, graph_root, fold_id, device)
        else:
            score, one, model = p26.sequence_scorer(repo_root, run, lightweight=task == "P2.3")
    if task != "P2.1":  # the run's own stored validation window, as in the P2.6, P3.2 and P3.7 passes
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
                    raise AdaptationError("a scored envelope does not match its evaluation window")
                handle.write(json.dumps(envelope, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            print(json.dumps({"task": task, "target": target, "scored": len(rows) - len(remaining) + begin + len(chunk),
                              "of": len(rows)}), flush=True)
    envelopes = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    if sorted(e["target_record_id"] for e in envelopes) != sorted(r["target_record_id"] for r in rows):
        raise AdaptationError(f"{task} {target}: the envelopes do not cover exactly the view")
    view = Path(view_root) / EVAL_BASE / ARTIFACT / fold_id / "view"
    receipt = {"schema": "SEQLOGAD-P4.2-EVAL-SCORING-RECEIPT-1", "task": task, "expert_id": expert, "fold_id": fold_id,
               "final_zip_sha256": p26.FINAL_SHA256[task], "run_id": run.name, "sanity_reproduction": check,
               "windows": len(rows), "view_sha256": sha256_file(view / "artifact.json"),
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
    print(f"{task}_{target}=EVAL_SCORED", flush=True)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    view = sub.add_parser("view", help="stage A: build the evaluation view of each fold (CPU)")
    view.add_argument("--root", required=True)
    view.add_argument("--repo-root", required=True)
    run = sub.add_parser("score", help="stage B: score the view with frozen experts")
    for name in ("--repo-root", "--view-root", "--data-root", "--output-root", "--work-root"):
        run.add_argument(name, required=True)
    run.add_argument("--semantic-root")
    run.add_argument("--graph-root")
    run.add_argument("--final", action="append", required=True, help="TASK=path to its seed-42 FINAL ZIP")
    run.add_argument("--tasks", default="P2.3,P2.2,P2.1")
    run.add_argument("--targets", default="BGL,HDFS")
    run.add_argument("--device", default="cuda")
    args = parser.parse_args()
    if args.command == "view":
        spec = load_spec(args.repo_root)
        print(json.dumps({f: build_view(args.root, args.repo_root, f) for f in spec["folds"] if f != "excluded"},
                         indent=2, default=str))
        return
    finals = dict(item.split("=", 1) for item in args.final)
    for task in args.tasks.split(","):
        for target in args.targets.split(","):
            score_task(task, target, repo_root=args.repo_root, view_root=args.view_root, data_root=args.data_root,
                       semantic_root=args.semantic_root, graph_root=args.graph_root, final_zip=finals[task],
                       output_root=args.output_root, work_root=args.work_root, device=args.device)
    print("P4.2_EVAL_SCORING=COMPLETE", flush=True)


if __name__ == "__main__":
    main()
