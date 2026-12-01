"""REPORT-CS-001 (P4.8): render the results, claims and limitations of the report from the hashed artifacts.

Every table is read from an evaluation artifact named in the approved claim map (CLAIM-CS-001 `sources`, whose
artifact.json sha256 is checked and whose files are re-hashed), and the claims and limitations are copied verbatim from
that map, so no number in the generated part of the report is typed by hand. `write` replaces the text between the
two markers of docs/reports/REPORT-CS-001.md; `check` exits 1 when that text differs from a fresh rendering.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import polars as pl
import yaml

from seqlogad.adaptation.eval_pass import EVAL_BASE
from seqlogad.adaptation.store import load_artifact
from seqlogad.common.checksum import sha256_file

REPORT = "docs/reports/REPORT-CS-001.md"
MAP = "docs/reports/CLAIM-CS-001.yaml"
BEGIN, END = "<!-- BEGIN GENERATED: seqlogad.adaptation.report -->", "<!-- END GENERATED -->"
FOLDS = {"HDFS": "FOLD-TARGET-ARCH-HDFS", "BGL": "FOLD-TARGET-ARCH-BGL"}
METHODS = ("EQUAL_WEIGHT", "GATE", "SINGLE_SEMANTIC_LLAMA", "SINGLE_SEQUENCE_LLAMA_REFERENCE",
           "SINGLE_SEQUENCE_LIGHTWEIGHT", "SINGLE_GTAT_STRUCTURAL_TEMPORAL", "TRANSFORMER_ENCODER", "ISOLATION_FOREST")
VIEWS = ("EXCLUDED", "COUNTED_AS_ALERT", "COUNTED_AS_NORMAL")
EW, X = "EQUAL_WEIGHT", "EXCLUDED"


def tiny(x):
    return x is not None and not math.isnan(x) and x != 0 and abs(x) < 5e-5


def num(x, signed=False, sci=None):
    """Four decimals, as the claims print them; scientific only where four decimals would show 0; NaN as a dash."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    if tiny(x) if sci is None else sci:
        return f"{x:+.1e}" if signed else f"{x:.1e}"
    return f"{x:+.4f}" if signed else f"{x:.4f}"


def ci(row, key="average_precision", signed=False):
    """Point [lower, upper], all three in one format."""
    if num(row[key]) == "—":
        return "— (every unit UNKNOWN_REVIEW)"
    sci = any(tiny(row[k]) for k in (key, "ci_lower", "ci_upper"))
    return f"{num(row[key], signed, sci)} [{num(row['ci_lower'], signed, sci)}, {num(row['ci_upper'], signed, sci)}]"


def side(row):
    if row["ci_lower"] is None or math.isnan(row["ci_lower"]):
        return "no interval"
    return "above 0" if row["ci_lower"] > 0 else "below 0" if row["ci_upper"] < 0 else "includes 0"


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    return out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [""]


class Artifacts:
    """The claim map's sources, each re-hashed once; `t(name, table, **where)` returns the matching rows."""

    def __init__(self, root, repo):
        self.root, self.repo = Path(root), Path(repo)
        self.map = yaml.safe_load((self.repo / MAP).read_text(encoding="utf-8"))["claim_map"]
        self.manifests = {}

    def manifest(self, name):
        if name not in self.manifests:
            source = self.map["sources"][name]
            if "report" in source:
                path = self.repo / source["report"]
                if sha256_file(path) != source["sha256"]:
                    raise ValueError(f"{name}: {source['report']} is not the recorded file")
                self.manifests[name] = yaml.safe_load(path.read_text(encoding="utf-8"))
            else:
                folder = self.root / EVAL_BASE / source["artifact"]
                if sha256_file(folder / "artifact.json") != source["sha256"]:
                    raise ValueError(f"{name}: {source['artifact']} is not the recorded artifact")
                artifact, stage = source["artifact"].rsplit("/", 1)
                self.manifests[name] = load_artifact(self.root, artifact, stage, base=EVAL_BASE)
        return self.manifests[name]

    def t(self, name, table_name, **where):
        self.manifest(name)
        frame = pl.read_parquet(self.root / EVAL_BASE / self.map["sources"][name]["artifact"] / f"{table_name}.parquet")
        for key, value in where.items():
            frame = frame.filter(pl.col(key) == value)
        return frame.to_dicts()

    def one(self, name, table_name, **where):
        rows = self.t(name, table_name, **where)
        if len(rows) != 1:
            raise ValueError(f"{name}/{table_name}: {len(rows)} rows match {where}")
        return rows[0]


def results(a):
    lines = ["## 5. Results", "",
             "All tables below are generated from the hashed artifacts (`python -m seqlogad.adaptation.report write`).",
             "AP is the primary metric; intervals are 95% paired cluster-bootstrap percentile intervals (2,000",
             "replicates, seed 42); every result is per fold and the folds are never pooled. GATE is exploratory.", ""]
    lines += ["### 5.1 Per-target results (EXCLUDED view)", ""]
    for fold in FOLDS:
        summary = a.manifest(f"EVAL_{fold}")["summary"]
        lines += [f"**{fold}** - {summary['positive_units']} positive of {summary['units']} sampled units "
                  f"(base rate {num(summary['positive_units'] / summary['units'])}), power {summary['power']}.", ""]
        rows = []
        for m in METHODS:
            met, interval = a.one(f"EVAL_{fold}", "metrics", method=m, view=X), a.one(f"EVAL_{fold}", "ap_intervals", method=m, view=X)
            rows.append([m + (" (exploratory)" if m == "GATE" else ""), ci(interval), num(met["auroc"]),
                         num(met["far_at_threshold"]), f"{met['alerted_units']} ({met['alerted_positive_units']})",
                         num(met["unknown_review_share"])])
        lines += table(["Method", "AP [95% CI]", "AUROC", "FAR at threshold", "Alerted units (positive)",
                        "UNKNOWN_REVIEW share"], rows)
    lines += ["### 5.2 Equal-weight comparisons (EXCLUDED view)", "",
              "The best single is chosen with the labels and is an upper bound only.", ""]
    for fold in FOLDS:
        oracle = a.manifest(f"EVAL_{fold}")["summary"]["oracle_best_single"][X]
        rows = [[r["comparison"] + (" (exploratory)" if r["exploratory"] else ""), ci(r, "delta_ap", True), side(r)]
                for r in a.t(f"EVAL_{fold}", "comparisons", view=X)]
        lines += [f"**{fold}** (best single: {oracle})", ""] + table(["Comparison", "ΔAP [95% CI]", "Interval"], rows)
    lines += ["### 5.3 Abstention views (AP)", ""]
    for fold in FOLDS:
        rows = [[m] + [num(a.one(f"EVAL_{fold}", "metrics", method=m, view=v)["average_precision"]) for v in VIEWS]
                for m in METHODS]
        lines += [f"**{fold}**", ""] + table(["Method", *VIEWS], rows)
    lines += ["### 5.4 Detection time and latency", "",
              "Detection time is an upper bound set by the sampling. Equal-weight and gate latency is the sum of the four",
              "experts' seconds per window, measured on different devices.", ""]
    for fold in FOLDS:
        summary = a.manifest(f"EVAL_{fold}")["summary"]
        rows = []
        for m in METHODS:
            ttd = summary["time_to_detect"][m]
            median = ttd.get("median_ttd_seconds")
            rows.append([m, f"{ttd['detected']} / {ttd['incidents_with_sampled_window']}",
                         "—" if median is None else f"{median:.2f}", num(summary["latency_seconds_per_window"][m]),
                         summary["latency_hardware"][m]])
        lines += [f"**{fold}**", ""] + table(["Method", "Detected / incidents with a sampled window",
                                               "Median TTD (s)", "Seconds per window", "Device"], rows)
    lines += ["### 5.5 Ablation (ABL-CS-001)", "",
              "A component CONTRIBUTES only when removing it lowers AP with an interval entirely below 0.", ""]
    for fold in FOLDS:
        rows = [[EW + " (reference)", ci(a.one(f"ABL_{fold}", "ap_intervals", method=EW)), "", ""]]
        for r in a.t(f"ABL_{fold}", "comparisons", view=X):
            rows.append([r["method"], ci(a.one(f"ABL_{fold}", "ap_intervals", method=r["method"])),
                         ci(r, "delta_ap", True), side(r)])
        summary = a.manifest(f"ABL_{fold}")["summary"]
        verdicts = ", ".join(f"{k} {v}" for k, v in summary["contribution"].items())
        optional = ", ".join(f"{k} {v}" for k, v in summary["optional_variants"].items())
        lines += [f"**{fold}**", ""] + table(["Variant", "AP [95% CI]", "ΔAP vs reference [95% CI]", "Interval"], rows)
        lines += [f"Contribution: {verdicts}. Optional variants: {optional}.", ""]
    lines += ["### 5.6 Cold start (ROB-COLD-001)", ""]
    for fold in FOLDS:
        fractions = a.manifest(f"COLD_PRED_{fold}")["fractions"]
        rows = []
        for r in sorted(a.t(f"COLD_{fold}", "ap_intervals", method=EW), key=lambda r: r["fraction"]):
            f = r["fraction"]
            delta = a.t(f"COLD_{fold}", "comparisons", method=EW, fraction=f, view=X)
            met = a.one(f"COLD_{fold}", "metrics", method=EW, fraction=f, view=X)
            rows.append([f, fractions[str(f)]["buffer_windows"], fractions[str(f)]["readiness"]["state"], ci(r),
                         ci(delta[0], "delta_ap", True) if delta else "reference", num(met["unknown_review_share"])])
        threshold = a.manifest(f"COLD_{fold}")["summary"]["readiness_threshold"]["fraction"]
        lines += [f"**{fold}** (readiness threshold {threshold})", ""] + table(
            ["Buffer fraction", "Buffer windows", "Readiness", "EW AP [95% CI]", "ΔAP vs full buffer [95% CI]",
             "EW UNKNOWN_REVIEW share"], rows)
    lines += ["Unseen scenario at the full buffer (point metrics; below 20 positives no comparison is made):", ""]
    rows = [[fold, r["subset"], r["subset_units"], r["positives"], num(r["average_precision"]), r["power"]]
            for fold in FOLDS for r in a.t(f"COLD_{fold}", "unseen", method=EW)]
    lines += table(["Fold", "Subset", "Units", "Positive units", "EW AP", "Power"], rows)
    lines += ["### 5.7 Buffer contamination and controlled drift (ROB-CONTAM-001)", ""]
    for fold in FOLDS:
        rows = []
        for r in sorted(a.t(f"CONTAM_{fold}", "ap_intervals", method=EW), key=lambda r: r["rate"]):
            delta = a.t(f"CONTAM_{fold}", "comparisons", method=EW, rate=r["rate"], view=X)
            rows.append([r["rate"], ci(r), ci(delta[0], "delta_ap", True) if delta else "reference",
                         side(delta[0]) if delta else ""])
        realised = a.manifest(f"CONTAM_{fold}")["summary"]["realised_contamination"]["buffer_window_targets"]
        lines += [f"**{fold}** - the clean buffer already held {realised['positive']} anomalous of {realised['total']} "
                  f"window targets ({num(realised['positive_share'])}).", ""]
        lines += table(["Synthetic rate", "EW AP [95% CI]", "ΔAP vs clean [95% CI]", "Interval"], rows)
    rows = [[fold, r["subset"], r["subset_units"], r["positives"], num(r["average_precision"]), r["power"]]
            for fold in FOLDS for r in a.t(f"CONTAM_{fold}", "controlled_drift", method=EW)]
    lines += ["Controlled drift at the clean buffer (point metrics):", ""] + table(
        ["Fold", "Subset", "Units", "Positive units", "EW AP", "Power"], rows)
    repro, rerun = a.manifest("REPRO"), a.manifest("REPRO_RUN")["repro_run"]["receipts"]["rerun"]
    lines += ["### 5.8 Reproducibility (REPRO-CS-001)", "",
              *table(["Check", "Result"], [
                  ["Artifact manifests re-hashed", len(repro["artifacts"])],
                  ["Unresolved digests", len(repro["unresolved"])],
                  ["Metrics artifacts not recorded in a committed file", len(repro["metrics_not_recorded_in_a_committed_file"])],
                  ["Artifacts changed after they were written", len(repro["files_changed_after_write"])],
                  ["Raw datasets against their manifests", ", ".join(f"{k} {'VALID' if v['valid'] else 'INVALID'}"
                                                                    for k, v in repro["datasets"].items())],
                  [f"Clean-checkout rerun ({rerun['fold']})", rerun["result"]]])]
    return lines


def claims(a):
    lines = ["## 6. Claims and limitations (CLAIM-CS-001)", "",
             f"Copied from the approved claim map ({a.map['status']}, {a.map['approval']['approved_on']}); each number in a",
             "claim is checked against its artifact by `python -m seqlogad.adaptation.claims`.", ""]
    for claim in a.map["claims"]:
        note = claim.get("qualifier") or claim.get("reason")
        lines += [f"- **{claim['id']}** ({claim['rq']}, {claim['status']}) {claim['statement']}"
                  + (f" *{'Qualifier' if claim['status'] == 'QUALIFIED' else 'Reason'}: {note}.*" if note else "")]
    lines += ["", "Limitations:", ""]
    lines += [f"- **{lim['id']}** ({lim['area']}) {lim['text']}" for lim in a.map["limitations"]]
    return lines + [""]


def render(root, repo):
    a = Artifacts(root, repo)
    return "\n".join([BEGIN, "", *results(a), *claims(a), END])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("write", "check"))
    parser.add_argument("--root", required=True, help="the data root holding data/processed/evaluation")
    parser.add_argument("--repo-root", required=True)
    args = parser.parse_args()
    path = Path(args.repo_root) / REPORT
    text = path.read_text(encoding="utf-8")
    head, rest = text.split(BEGIN, 1)
    current, tail = rest.split(END, 1)
    fresh = render(args.root, args.repo_root)
    if args.command == "write":
        path.write_text(head + fresh + tail, encoding="utf-8")
    same = BEGIN + current + END == fresh
    print(json.dumps({"report": REPORT, "generated_part_up_to_date": same or args.command == "write"}), flush=True)
    raise SystemExit(0 if same or args.command == "write" else 1)


if __name__ == "__main__":
    main()
