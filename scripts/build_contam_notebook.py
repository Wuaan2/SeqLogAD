"""Generate colab/P4.5_Contam/P4.5_Contam.ipynb from the P4.2 evaluation-scoring notebook (same setup cells).

Usage: python scripts/build_contam_notebook.py <code_zip_sha256> <view_zip_sha256>
"""
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "colab/P4.2_Eval/P4.2_Eval.ipynb"
OUT = REPO / "colab/P4.5_Contam/P4.5_Contam.ipynb"
OLD_CODE = "b1b6972c06a4df359c323829988c2f75aa4ccc8fd718c7bce243b84402ad6cb8"
OLD_VIEW = "9ab8803d4dee88b3fce2c2e16e67a07bafc7206d4824f4a026015e04c6c3997b"

INTRO = """# P4.5 — Contaminated buffer: scoring pass of the synthetic copies (ROB-CONTAM-001)

Runs the frozen seed-42 experts **P2.1 Semantic**, **P2.2 Sequence reference** and **P2.3 Sequence lightweight**
(P2-FREEZE-001) on the synthetic copies of the drawn burn-in buffer windows (10% of the 8,192 scored buffer targets per
fold, FUS-GATE-001 mutations, seed 42), as the preregistered CONTAM-PROTO-001 fixes them. Each expert scores only the
copies whose input it reads, after reproducing its stored sanity score. Nothing is trained and **no label is read**.
P2.4 GTAT and the rebuild of the adaptation layer run on a local CPU. Spec: `configs/protocols/p4.3-p4.5-prereg-v1.yaml`.

## Setup

1. In Colab, choose **Runtime → Change runtime type** and select an **L4** (native BF16, at least 20 GiB).
2. Upload `seqlogad-code-contam-v1.zip` and `p4.5-contam-view-v1.zip` to `MyDrive/SeqLogAD/P4.5_Contam/uploads/`.
3. The seed-42 FINAL ZIPs and the data ZIPs must be where the P3.2, P3.7 and P4.2 passes read them.
4. Keep the Hugging Face token in **Colab Secrets** as `HF_TOKEN` with notebook access. Never paste it into a cell.
5. Choose **Runtime → Run all**. Expect well under an hour on an L4 (a few hundred copies per expert and fold).

Progress is saved on Drive every 256 copies. If Colab disconnects, run the notebook again: finished copies and
experts are skipped. Download `MyDrive/SeqLogAD/P4.5_Contam/P4.5_contam_scores.zip` and its `.sha256` only after
`SAFE_TO_DISCONNECT_COLAB=YES`.
"""

SWAPS = [  # (old, new) applied to every cell after the intro, in order
    (OLD_CODE, None), (OLD_VIEW, None),
    ("EVAL-PROTO-001 (configs/protocols/eval-protocol-v1.yaml); signed.",
     "CONTAM-PROTO-001 (configs/protocols/p4.3-p4.5-prereg-v1.yaml); preregistered."),
    ('TASK_ID = "P4.2"', 'TASK_ID = "P4.5"'),
    ("P4.2_Eval", "P4.5_Contam"),
    ("# the P4.2 code ZIP and the evaluation view ZIP", "# the P4.5 code ZIP and the contamination view ZIP"),
    ('"runtime" / "eval-', '"runtime" / "contam-'),
    ("seqlogad_code_eval", "seqlogad_code_contam"),
    ("# holds data/processed/evaluation/EVAL-CS-001/<fold>/view", "# holds data/processed/evaluation/ROB-CONTAM-001/<fold>/view"),
    ('DRIVE_ROOT / "eval_scores"', 'DRIVE_ROOT / "contam_scores"'),
    ('"p4.2-work"', '"p4.5-work"'),
    ('(partial / "data/processed/evaluation/EVAL-CS-001").is_dir()', '(partial / "data/processed/evaluation/ROB-CONTAM-001").is_dir()'),
    ("The P4.2 pass of P2.1/P2.2 requires", "The P4.5 pass of P2.1/P2.2 requires"),
    ("# Scores the evaluation windows; one progress line per chunk of 256 windows.",
     "# Scores the contamination copies; one progress line per chunk of 256 copies."),
    ('"seqlogad.adaptation.eval_pass"', '"seqlogad.adaptation.contamination"'),
    ('"P4.2_eval_scores.zip"', '"P4.5_contam_scores.zip"'),
    ('f"eval_scores/{fold}/', 'f"contam_scores/{fold}/'),
    ("P4.2 EVALUATION SCORING", "P4.5 CONTAMINATION SCORING"),
    ("EVAL_SCORES_ZIP", "CONTAM_SCORES_ZIP"),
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
    text[7] = "## Contamination scoring pass (resumable; progress persists on Drive)"
    joined = "".join(text[1:])
    for leftover in ("P4.2", "EVAL-CS-001", "eval_pass", "eval_scores", "EVAL_SCORES", "evaluation windows",
                     OLD_CODE, OLD_VIEW):
        assert leftover not in joined, f"template leftover: {leftover}"
    assert code_sha in joined and view_sha in joined and "seqlogad.adaptation.contamination" in joined
    for cell, value in zip(nb["cells"], text):
        cell["source"] = value.splitlines(keepends=True)
        if cell["cell_type"] == "code":
            cell["outputs"], cell["execution_count"] = [], None
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(OUT.relative_to(REPO))


if __name__ == "__main__":
    main(*sys.argv[1:3])
