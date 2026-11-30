"""EVAL-CS-001 (P4.2) stage A: the label-blind strata sample keeps the P2.2 window rule."""
from pathlib import Path

import polars as pl
import pytest

from seqlogad.adaptation import eval_pass
from seqlogad.sequence.prepare import _bounded_windows

ROOT = Path(__file__).resolve().parents[1]


def test_the_signed_protocol_is_the_one_loaded():
    spec = eval_pass.load_spec(ROOT)
    assert spec["id"] == "EVAL-PROTO-001" and spec["selection"]["windows"] == 8192


def test_strata_cover_the_stream_once_each_and_are_fixed():
    positions = eval_pass.strata_positions(1000, 64, "F")
    assert positions == eval_pass.strata_positions(1000, 64, "F") and len(set(positions)) == 64
    assert all(s * 1000 // 64 <= p < (s + 1) * 1000 // 64 for s, p in enumerate(positions))
    with pytest.raises(eval_pass.AdaptationError):
        eval_pass.strata_positions(10, 64, "F")


def test_sampled_contexts_are_the_p2_2_group_tails():
    gids = [7, 7, -1, 8, 7, -1, 8, 7, 7, 7, 7, 7, 7, 7, 7, 7, -1, 8]
    frame = pl.DataFrame({"rank": list(range(100, 100 + len(gids))), "effective_ts": [10 * i for i in range(len(gids))],
                          "gid": gids})
    windows, eligible = eval_pass.sample_windows(frame, "ARCH-X", "F", 5)
    reference, count = _bounded_windows(frame, "ARCH-X", eval_pass.PARTITION, 10_000, eval_pass.CONTEXT)
    assert eligible == count == len(gids) - 3  # the first record of groups 7, 8 and GLOBAL has no window
    expected = {r: c for r, c in reference.select("target_rank", "context_ranks").iter_rows()}
    for rank, context, window_id, sequence in windows.select("target_rank", "context_ranks", "window_id", "sequence_id").iter_rows():
        assert context == expected[rank] and len(context) <= eval_pass.CONTEXT
        row = reference.filter(pl.col("target_rank") == rank).row(0, named=True)
        assert window_id == row["window_id"] and sequence == row["sequence_id"]
    assert windows["stratum"].to_list() == list(range(5))
