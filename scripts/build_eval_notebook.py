"""Generate colab/P4.2_Eval/P4.2_Eval.ipynb from the P3.7 synthetic-scoring notebook (same setup cells).

Usage: python scripts/build_eval_notebook.py <code_zip_sha256> <view_zip_sha256>
"""
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "colab/P3.7_Gate/P3.7_Synthetic.ipynb"
OUT = REPO / "colab/P4.2_Eval/P4.2_Eval.ipynb"
OLD_CODE = "62ca1fe59cadb36f086c2ffc52ee01a4e3c159419569f0fae5b7bbac63c9d054"
OLD_VIEW = "d67204e8cd0c4e1015ef907778f29d7c52fe944f702d5676bedc99bf1f4399db"

INTRO = """# P4.2 — Locked target evaluation: scoring pass (EVAL-CS-001)

Runs the frozen seed-42 experts **P2.1 Semantic**, **P2.2 Sequence reference** and **P2.3 Sequence lightweight**
(P2-FREEZE-001) on the 8,192 label-blind target evaluation windows of each fold, as the signed protocol EVAL-PROTO-001
fixes them. Each expert first reproduces its stored sanity score, then writes one EVID-CS-001 envelope per window.
Nothing is trained and **no label is read**: the labels are opened later, once, on a local machine, after every
prediction is hashed. P2.4 GTAT runs on a local CPU. Spec: `configs/protocols/eval-protocol-v1.yaml`.

## Setup

1. In Colab, choose **Runtime → Change runtime type** and select an **L4** (native BF16, at least 20 GiB).
2. Upload `seqlogad-code-eval-v1.zip` and `p4.2-eval-view-v1.zip` to `MyDrive/SeqLogAD/P4.2_Eval/uploads/`.
3. The seed-42 FINAL ZIPs and the data ZIPs must be where the P3.2 and P3.7 passes read them.
4. Keep the Hugging Face token in **Colab Secrets** as `HF_TOKEN` with notebook access. Never paste it into a cell.
5. Choose **Runtime → Run all**. Expect about 3.5 hours on an L4.

Progress is saved on Drive every 256 windows. If Colab disconnects, run the notebook again: finished windows and
experts are skipped. Download `MyDrive/SeqLogAD/P4.2_Eval/P4.2_eval_scores.zip` and its `.sha256` only after
`SAFE_TO_DISCONNECT_COLAB=YES`.
"""

SWAPS = [  # (old, new) applied to every cell after the intro, in order
    (OLD_CODE, None), (OLD_VIEW, None),
    ("FUS-GATE-001 (configs/protocols/fus-gate-v1.yaml); EXPLORATORY.", "EVAL-PROTO-001 (configs/protocols/eval-protocol-v1.yaml); signed."),
    ('TASK_ID = "P3.7"', 'TASK_ID = "P4.2"'),
    ("P3.7_Gate", "P4.2_Eval"),
    ("# the P3.7 code ZIP and the synthetic view ZIP", "# the P4.2 code ZIP and the evaluation view ZIP"),
    ("# P2.4 and the gate run on a local CPU", "# P2.4 and every CPU step run locally"),
    ('"runtime" / "gate-', '"runtime" / "eval-'),
    ("seqlogad_code_gate", "seqlogad_code_eval"),
    ("# holds synthetic/FUS-GATE-001/<fold>/{mutations,rows}.parquet", "# holds data/processed/evaluation/EVAL-CS-001/<fold>/view"),
    ('DRIVE_ROOT / "synthetic_scores"', 'DRIVE_ROOT / "eval_scores"'),
    ('"p3.7-work"', '"p4.2-work"'),
    ('(partial / "synthetic/FUS-GATE-001").is_dir()', '(partial / "data/processed/evaluation/EVAL-CS-001").is_dir()'),
    ("The P3.7 pass of P2.1/P2.2 requires", "The P4.2 pass of P2.1/P2.2 requires"),
    ("# Scores the synthetic copies; one progress line per chunk of 256 copies.",
     "# Scores the evaluation windows; one progress line per chunk of 256 windows."),
    ('"seqlogad.adaptation.synthetic"', '"seqlogad.adaptation.eval_pass"'),
    ('"P3.7_synthetic_scores.zip"', '"P4.2_eval_scores.zip"'),
    ('receipt["scores_sha256"]', 'receipt["evidence_sha256"]'),
    ('f"synthetic_scores/{fold}/', 'f"eval_scores/{fold}/'),
    ('receipt["copies"]', 'receipt["windows"]'),
    ("P3.7 SYNTHETIC SCORING", "P4.2 EVALUATION SCORING"),
    ("SYNTHETIC_SCORES_ZIP", "EVAL_SCORES_ZIP"),
]


def main(code_sha, view_sha):
    assert re.fullmatch(r"[0-9a-f]{64}", code_sha) and re.fullmatch(r"[0-9a-f]{64}", view_sha)
    nb = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    text = ["".join(cell["source"]) for cell in nb["cells"]]
    text[0] = INTRO
    swaps = [(OLD_CODE, code_sha), (OLD_VIEW, view_sha)] + SWAPS[2:]
    for i in range(1, len(text)):
        for old, new in swaps:
            text[i] = text[i].replace(old, new)
    text[7] = "## Evaluation scoring pass (resumable; progress persists on Drive)"
    joined = "".join(text[1:])
    for leftover in ("synthetic", "P3.7", "FUS-GATE", "copies", OLD_CODE, OLD_VIEW):
        assert leftover not in joined, f"template leftover: {leftover}"
    assert code_sha in joined and view_sha in joined and "seqlogad.adaptation.eval_pass" in joined
    for cell, value in zip(nb["cells"], text):
        cell["source"] = value.splitlines(keepends=True)
        if cell["cell_type"] == "code":
            cell["outputs"], cell["execution_count"] = [], None
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(OUT.relative_to(REPO))


if __name__ == "__main__":
    main(*sys.argv[1:3])
