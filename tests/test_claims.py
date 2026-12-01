"""CLAIM-CS-001 checker on a tiny write-once artifact, and the lint of the committed claim map (no real data read)."""
import copy
from pathlib import Path

import polars as pl
import yaml

from seqlogad.adaptation.claims import check_item, lint, matches
from seqlogad.adaptation.eval_pass import EVAL_BASE
from seqlogad.adaptation.store import write_artifact
from seqlogad.common.checksum import sha256_file

MAP = yaml.safe_load((Path(__file__).resolve().parents[1] / "docs/reports/CLAIM-CS-001.yaml")
                     .read_text(encoding="utf-8"))["claim_map"]


def test_a_stated_value_matches_to_its_last_printed_digit():
    assert matches("0.1090", 0.10903) and matches("0.1090", 0.10896) and not matches("0.1091", 0.10903)
    assert matches("-4.6e-05", -4.63e-05) and not matches("-4.6e-05", -4.7e-05)
    assert matches(440, 440) and not matches(440, 441) and matches("NaN", float("nan"))
    assert matches("READY", "READY") and not matches("READY", "NOT_READY") and matches([], [])


def test_check_item_reads_rows_and_fields_and_flags_what_differs(tmp_path):
    out = write_artifact(tmp_path, "ART/FOLD", "metrics", {"m": pl.DataFrame({"method": ["A", "B"], "ap": [0.12, 0.3]})},
                         {"summary": {"rows": [{"method": "A", "n": 7}]}}, base=EVAL_BASE)
    sources = {"S": {"artifact": "ART/FOLD/metrics", "sha256": sha256_file(out / "artifact.json")}}
    assert check_item(tmp_path, tmp_path, sources, {"use": "S", "table": "m", "where": {"method": "A"},
                                                    "values": {"ap": "0.120"}}) == []
    assert check_item(tmp_path, tmp_path, sources, {"use": "S", "field": ["summary", "rows"], "where": {"method": "A"},
                                                    "values": {"n": 7}}) == []
    assert len(check_item(tmp_path, tmp_path, sources, {"use": "S", "table": "m", "where": {"method": "A"},
                                                        "values": {"ap": "0.13"}})) == 1
    sources["S"]["sha256"] = "0" * 64
    assert "not the recorded artifact" in check_item(tmp_path, tmp_path, sources, {"use": "S", "field": [], "values": {}})[0]


def test_the_committed_claim_map_passes_its_lint_and_a_forbidden_phrase_fails_it():
    assert lint(MAP) == []
    assert {c["rq"] for c in MAP["claims"]} == {"RQ1", "RQ2", "RQ3", "RQ4", "RQ5"}
    broken = copy.deepcopy(MAP)
    kept = next(c for c in broken["claims"] if c["status"] == "ALLOWED")
    kept["statement"] += " Fusion is superior."
    withdrawn = next(c for c in broken["claims"] if c["status"] == "WITHDRAWN")
    withdrawn.pop("reason")
    errors = lint(broken)
    assert any("forbidden phrase 'superior'" in e for e in errors) and any("without a reason" in e for e in errors)
