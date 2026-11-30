"""EVAL-CS-001 latency of the two CPU baselines on the evaluation windows (EVAL-PROTO-001 metric LATENCY).

FUS-BASE-001 timed the encoder on the buffer only and never timed the Isolation Forest. This times both scoring
passes on the fold's 8,192 evaluation windows on the local CPU, after checking that each pass reproduces the stage-C
scores. Label-free: it reads no label, writes no score and changes no prediction; written once.
"""
from __future__ import annotations

import argparse
import io
import json
import platform
import time
from pathlib import Path

import numpy as np
import polars as pl
import torch
from sklearn.ensemble import IsolationForest

from seqlogad.adaptation import baselines
from seqlogad.adaptation.eval_pass import ARTIFACT, EVAL_BASE, view_table
from seqlogad.adaptation.eval_predict import TOLERANCE, environment
from seqlogad.adaptation.store import (ADAPT_ROOT, AdaptationError, load_artifact, memory_table, write_artifact)
from seqlogad.common.checksum import sha256_file
from seqlogad.diversity.comparators import _chains, _features

REPEATS = 3  # the median of three timed passes


def _timed(fn, windows):
    out, seconds = None, []
    for _ in range(REPEATS):
        start = time.perf_counter()
        out = fn()
        seconds.append(time.perf_counter() - start)
    return out, float(np.median(seconds)) / windows


def baseline_latency(root, repo_root, fold_id):
    spec = baselines.load_spec(repo_root)["baselines"]
    folder = Path(root) / ADAPT_ROOT / "FUS-BASE-001" / fold_id
    buffer = memory_table(root, fold_id, "statistics", "windows").sort("target_rank")
    buffer_messages = dict(memory_table(root, fold_id, "statistics", "events")
                           .select("rank", "normalized_message").iter_rows())
    vocab = baselines.vocabulary(buffer_messages.values())
    windows = view_table(root, fold_id, "windows").sort("target_rank")
    chains = _chains(windows, dict(view_table(root, fold_id, "events").select("rank", "normalized_message").iter_rows()))

    model = baselines._model(len(vocab) + 3, spec["TRANSFORMER_ENCODER"]["model"])
    model.load_state_dict(torch.load(io.BytesIO((folder / "encoder.pt").read_bytes())))
    cfg = spec["ISOLATION_FOREST"]["config"]
    forest = IsolationForest(n_estimators=cfg["n_estimators"], random_state=cfg["random_state"])
    forest.fit(_features(_chains(buffer, buffer_messages), cfg["buckets"]))

    # each timed pass is the full scoring step: featurisation (encoding) plus the model
    encoder, encoder_spw = _timed(lambda: baselines.score_encoder(model, baselines.encode(chains, vocab)), len(chains))
    forest_scores, forest_spw = _timed(lambda: -forest.score_samples(_features(chains, cfg["buckets"])), len(chains))

    stored = pl.read_parquet(Path(root) / EVAL_BASE / ARTIFACT / fold_id / "predictions" / "predictions.parquet")
    ranks = windows["target_rank"]

    def stage_c(method):
        part = stored.filter(pl.col("method") == method).sort("target_rank")
        if part["target_rank"].to_list() != ranks.to_list():
            raise AdaptationError(f"{fold_id}: {method} stage-C windows differ from the view")
        return part["score"].to_numpy()

    encoder_diff = float(np.abs(encoder - stage_c("TRANSFORMER_ENCODER")).max())
    if encoder_diff > TOLERANCE or not np.array_equal(forest_scores, stage_c("ISOLATION_FOREST")):
        raise AdaptationError(f"{fold_id}: the timed passes do not reproduce the stage-C scores")
    return {"TRANSFORMER_ENCODER": encoder_spw, "ISOLATION_FOREST": forest_spw}, encoder_diff, len(chains)


def build_latency(root, repo_root, fold_id):
    load_artifact(root, f"{ARTIFACT}/{fold_id}", "predictions", base=EVAL_BASE)  # re-hashes stage C before reading it
    seconds, encoder_diff, windows = baseline_latency(root, repo_root, fold_id)
    table = pl.DataFrame({"method": list(seconds), "seconds_per_window": list(seconds.values())})
    manifest = {"artifact_id": ARTIFACT, "stage": "C_latency", "fold_id": fold_id, "windows": windows,
                "repeats": REPEATS, "statistic": "MEDIAN_OF_REPEATS_DIVIDED_BY_WINDOWS",
                "scope": "full scoring step (featurisation and model) on the local CPU, batch of all windows",
                "hardware": {"machine": platform.machine(), "processor": platform.processor(),
                             "torch_threads": torch.get_num_threads()},
                "reproduces_stage_c": {"encoder_max_abs_diff": encoder_diff, "forest_exact": True},
                "seconds_per_window": seconds, "environment": environment(),
                "builder_sha256": sha256_file(Path(__file__)), "target_labels_read": False}
    write_artifact(root, f"{ARTIFACT}/{fold_id}", "latency", {"latency": table}, manifest, base=EVAL_BASE)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--fold", action="append", required=True)
    args = parser.parse_args()
    for fold_id in args.fold:
        print(json.dumps(build_latency(args.root, args.repo_root, fold_id), indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
