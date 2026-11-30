# P4.2 — Locked target evaluation: scoring pass (EVAL-CS-001)

`P4.2_Eval.ipynb` runs the frozen seed-42 experts P2.1, P2.2 and P2.3 on the 8,192 label-blind target evaluation
windows of each fold, as the signed protocol EVAL-PROTO-001 fixes them. No label is read on Colab. P2.4 GTAT, the
baselines, the gate, the explanation thresholds and the single label opening all run on a local CPU. Protocol:
[`configs/protocols/eval-protocol-v1.yaml`](../../configs/protocols/eval-protocol-v1.yaml); run registry:
[`configs/protocols/p4.2-run-v1.yaml`](../../configs/protocols/p4.2-run-v1.yaml).

## Uploads to `MyDrive/SeqLogAD/P4.2_Eval/uploads/`

| File | Where it comes from |
|---|---|
| `seqlogad-code-eval-v1.zip` | `scripts/package_colab_eval.py` |
| `p4.2-eval-view-v1.zip` | the stage-A view of both folds, built locally (not in git: generated data) |

The seed-42 FINAL ZIPs and the data ZIPs must be where the P3.2 and P3.7 passes read them.

## Run

On an L4 GPU (native BF16, at least 20 GiB), with `HF_TOKEN` in Colab Secrets, choose **Run all**. It takes about 3.5
hours. Progress is saved on Drive every 256 windows, so rerun the notebook after a disconnect.

When the log shows `SAFE_TO_DISCONNECT_COLAB=YES`, download `P4.2_eval_scores.zip` and its `.sha256`.
