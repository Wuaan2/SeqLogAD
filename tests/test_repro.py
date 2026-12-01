"""REPRO-CS-001 helpers on tiny write-once artifacts in a temporary root (no real artifact or label is read)."""
import polars as pl
import pytest

from seqlogad.adaptation.repro import PROCESSED, compare, references, scratch
from seqlogad.adaptation.store import write_artifact

FOLD = "FOLD-X"
BASE = (PROCESSED / "evaluation").as_posix()


def _stage(root, name, value):
    write_artifact(root, f"ART/{FOLD}", name, {"t": pl.DataFrame({"v": [value]})}, {"seed": 42}, base=BASE)
    return f"{BASE}/ART/{FOLD}/{name}"


def test_references_skip_the_file_list_and_keep_nested_digests():
    digest = "a" * 64
    manifest = {"files": {"t.parquet": digest}, "builder_sha256": digest, "inputs_sha256": {"CAL": digest},
                "note": "not a digest"}
    assert sorted(references(manifest)) == [("builder_sha256", digest), ("inputs_sha256.CAL", digest)]


def test_scratch_links_inputs_only_and_compare_flags_a_changed_table(tmp_path):
    frozen, rerun = tmp_path / "frozen", tmp_path / "rerun"
    view, metrics = _stage(frozen, "view", 1.0), _stage(frozen, "metrics", 0.5)
    assert scratch(frozen, rerun, FOLD, [metrics]) == [view]
    assert (rerun / view / "artifact.json").exists() and not (rerun / metrics).exists()
    _stage(rerun, "metrics", 0.5)
    assert compare(frozen, rerun, [metrics])["all_identical"]
    with pytest.raises(FileExistsError):
        scratch(frozen, rerun, FOLD, [metrics])
    other = tmp_path / "other"
    scratch(frozen, other, FOLD, [metrics])
    _stage(other, "metrics", 0.6)
    row = compare(frozen, other, [metrics])["stages"][0]
    assert not row["artifact_json_identical"] and row["differing_files"] == ["t.parquet"]
