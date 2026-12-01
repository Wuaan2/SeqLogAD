"""CLAIM-CS-001 (P4.7): check every number of the claim-evidence map against the artifact that holds it.

An evidence item `use`s a named source - an evaluation artifact stage under <root>/data/processed/evaluation (its
artifact.json sha256 is compared first and every file it lists re-hashed) or a committed report - then picks a table
row (`table` + `where`) or a manifest field (`field`, a key list; a list of rows is narrowed by `where`). Each stated
value is written as the claim prints it and must equal the stored value to the last digit it shows. `lint` needs no
data: unique ids, evidence for every kept claim, a reason for every withdrawn one, known limitation ids, and no
forbidden phrase in a kept claim.
"""
from __future__ import annotations

import argparse
import json
import math
import re
from decimal import Decimal
from pathlib import Path

import polars as pl
import yaml

from seqlogad.adaptation.eval_pass import EVAL_BASE
from seqlogad.adaptation.store import load_artifact
from seqlogad.common.checksum import sha256_file

KEPT = ("ALLOWED", "QUALIFIED")
STATUSES = KEPT + ("WITHDRAWN",)


def matches(stated, actual):
    """A stated value equals the stored one to the last digit it shows; text, flags and lists compare exactly."""
    if isinstance(actual, (str, bool, list, dict)) or actual is None or isinstance(stated, bool):
        return stated == actual
    text = str(stated)
    if text.lower() == "nan":
        return math.isnan(actual)
    return abs(float(text) - float(actual)) <= 0.5 * 10 ** Decimal(text).as_tuple().exponent * (1 + 1e-9)


def _row(frame_or_rows, where, label):
    rows = (frame_or_rows.filter(pl.all_horizontal([pl.col(k) == v for k, v in where.items()])).to_dicts()
            if isinstance(frame_or_rows, pl.DataFrame) else [r for r in frame_or_rows
                                                             if all(r.get(k) == v for k, v in where.items())])
    if len(rows) != 1:
        raise ValueError(f"{label}: {len(rows)} rows match {where}")
    return rows[0]


def check_item(root, repo, sources, item):
    """The stated values of one evidence item that differ from the stored ones (empty when all agree)."""
    source = sources[item["use"]]
    if "report" in source:
        path = Path(repo) / source["report"]
        if sha256_file(path) != source["sha256"]:
            return [f"{item['use']}: {source['report']} is not the recorded file"]
        data, folder = yaml.safe_load(path.read_text(encoding="utf-8")), None
    else:
        folder = Path(root) / EVAL_BASE / source["artifact"]
        if sha256_file(folder / "artifact.json") != source["sha256"]:
            return [f"{item['use']}: {source['artifact']} is not the recorded artifact"]
        artifact, stage = source["artifact"].rsplit("/", 1)
        data = load_artifact(root, artifact, stage, base=EVAL_BASE)  # re-hashes every listed file
    label = f"{item['use']}:{item.get('table') or '.'.join(map(str, item.get('field', [])))}"
    if "table" in item:
        row = _row(pl.read_parquet(folder / f"{item['table']}.parquet"), item["where"], label)
    else:
        row = data
        for key in item.get("field", []):
            row = row[key]
        if "where" in item:
            row = _row(row, item["where"], label)
    return [f"{label} {item.get('where', '')} {k}: stated {v!r}, stored {row.get(k)!r}"
            for k, v in item["values"].items() if k not in row or not matches(v, row[k])]


def lint(claim_map):
    """Structural errors of the map; reads no artifact."""
    errors, ids = [], set()
    limits = {lim["id"] for lim in claim_map["limitations"]}
    forbidden = re.compile("|".join(claim_map["forbidden_phrases"]), re.IGNORECASE)
    for claim in claim_map["claims"]:
        cid = claim["id"]
        if cid in ids:
            errors.append(f"{cid}: duplicate id")
        ids.add(cid)
        if claim["status"] not in STATUSES:
            errors.append(f"{cid}: status {claim['status']}")
        if claim["status"] in KEPT and not claim.get("evidence"):
            errors.append(f"{cid}: a kept claim without evidence")
        if claim["status"] in KEPT and forbidden.search(claim["statement"]):
            errors.append(f"{cid}: forbidden phrase '{forbidden.search(claim['statement']).group(0)}'")
        if claim["status"] == "WITHDRAWN" and not claim.get("reason"):
            errors.append(f"{cid}: withdrawn without a reason")
        errors += [f"{cid}: unknown limitation {lim}" for lim in claim.get("limitations", []) if lim not in limits]
        errors += [f"{cid}: unknown source {e['use']}" for e in claim.get("evidence", [])
                   if e["use"] not in claim_map["sources"]]
    return errors


def check(root, repo, path):
    claim_map = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["claim_map"]
    errors = lint(claim_map)
    items = [e for c in claim_map["claims"] + claim_map["limitations"] for e in c.get("evidence", [])]
    for item in items:
        errors += check_item(root, repo, claim_map["sources"], item)
    return {"claims": len(claim_map["claims"]),
            "by_status": {s: sum(c["status"] == s for c in claim_map["claims"]) for s in STATUSES},
            "limitations": len(claim_map["limitations"]), "evidence_items": len(items),
            "values_checked": sum(len(e["values"]) for e in items), "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True, help="the data root holding data/processed/evaluation")
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--map", default="docs/reports/CLAIM-CS-001.yaml")
    args = parser.parse_args()
    result = check(args.root, args.repo_root, Path(args.repo_root) / args.map)
    print(json.dumps(result, indent=1), flush=True)
    raise SystemExit(1 if result["errors"] else 0)


if __name__ == "__main__":
    main()
