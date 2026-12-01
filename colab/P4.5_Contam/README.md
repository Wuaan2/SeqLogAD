# P4.5 — Contaminated buffer: scoring pass of the synthetic copies (ROB-CONTAM-001)

`P4.5_Contam.ipynb` runs the frozen seed-42 experts P2.1, P2.2 and P2.3 on the synthetic copies of the drawn burn-in
buffer windows (819 per fold: 10% of the 8,192 scored buffer targets, FUS-GATE-001 mutations, seed 42), as the
preregistered CONTAM-PROTO-001 fixes them. Each expert scores only the copies whose input it reads. No label is read.
P2.4 GTAT has already scored its copies on a local CPU; the rebuild of the adaptation layer also runs locally.
Protocol: [`configs/protocols/p4.3-p4.5-prereg-v1.yaml`](../../configs/protocols/p4.3-p4.5-prereg-v1.yaml); run
registry: [`configs/protocols/p4.5-run-v1.yaml`](../../configs/protocols/p4.5-run-v1.yaml).

## Uploads to `MyDrive/SeqLogAD/P4.5_Contam/uploads/`

| File | Where it comes from |
|---|---|
| `seqlogad-code-contam-v1.zip` | `scripts/package_colab_contam.py` |
| `p4.5-contam-view-v1.zip` | the ROB-CONTAM-001 view of both folds, built locally (not in git: generated data) |

The seed-42 FINAL ZIPs and the data ZIPs must be where the P3.2, P3.7 and P4.2 passes read them.

## Run

On an L4 GPU (native BF16, at least 20 GiB), with `HF_TOKEN` in Colab Secrets, choose **Run all**. Expect well under
an hour. Progress is saved on Drive every 256 copies, so rerun the notebook after a disconnect.

When the log shows `SAFE_TO_DISCONNECT_COLAB=YES`, download `P4.5_contam_scores.zip` and its `.sha256`.
