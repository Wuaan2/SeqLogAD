# SEED-CONFIRM-001 — Phase-2 seed confirmation

Protocol: `configs/protocols/seed-confirmation-v1.yaml` (preregistered 2026-11-22). Seed 42 stays the primary seed; seeds 3407 and 8675309 only report how stable the Phase-2 findings are. Nothing here changes P2-FREEZE-001, the selected checkpoints, the G2 decision or any Phase-3/Phase-4 input. Target labels read: False (DIV-P2-001 uses source-validation labels only).

Seed-stable rule: a finding is seed-stable only if it holds in all three seeds. No run failed or is missing.

## Key findings (preregistered list)

| Seed-42 finding | S42 | S3407 | S8675309 | Seed-stable? |
|---|---|---|---|---|
| P2.3 − P2.2 paired ΔAP, BGL fold: no difference shown (CI contains 0) | holds | holds | holds | **Yes** |
| P2.3 − P2.2 paired ΔAP, HDFS fold: no difference shown (CI contains 0) | holds | P2.3 > P2.2, CI [0.0118, 0.2061] | holds | **No** |
| P2.2 + P2.3 ADDS_EVIDENCE in the HDFS fold | P2.2 best, P2.3 adds | P2.3 best, P2.2 NOT_SHOWN | P2.1 best; P2.2 and P2.3 each add to P2.1, the P2.2 + P2.3 pair is not tested | **No** |
| P2.4 gain not robust | P2.4 ADDS_EVIDENCE (HDFS fold) | P2.4 NOT_SHOWN | P2.4 NOT_SHOWN | **Yes** (the gain does not reproduce) |
| No expert adds evidence in the BGL fold | holds | holds | holds | **Yes** |

Further observations (descriptive, no preregistered verdict):

- The best single expert in the HDFS fold changes with the seed (S42 P2.2, S3407 P2.3, S8675309 P2.1); in the BGL
  fold it is P2.2 in all three seeds. The expert ranking on BGL-line labels is therefore not seed-stable.
- The G2 recommendation is PARTIAL for seeds 42 and 8675309 and NOT_SHOWN for seed 3407.
- The four-expert equal-weight combination beats the best single in the HDFS fold in all three seeds (CI above 0)
  and is below it in the BGL fold in all three (CI below 0 only for seed 42). ALL_FOUR has no verdict in DIV-P2-001.
- The BGL fold has 20 positive HDFS blocks, the minimum for power; its intervals are wide.

## Inputs

| Seed | DIV-P2-001.json SHA-256 | G2 recommendation (not signed) |
|---|---|---|
| 42 | `7af1b8bf5e328e14e8ddb1bc83c3fa6a39d01d2d791462d9b0b72aa6fc8e96db` | PARTIAL |
| 3407 | `b0cdcde29e07887928fed369dfcb6a2cb6d2778ad128435897c1307ec97ce060` | NOT_SHOWN |
| 8675309 | `62abb7f0f5eb2f584fb2e5e0750f17a051de7bb48b087ff64e1340d4c7c007d6` | PARTIAL |

All three use the same DIV-P2-001 config, sequence bundle and source-development sidecar: config_sha256 `25fb5c69353e…`, sequence_bundle_sha256 `1268b669a8b1…`, sidecar_manifest_sha256 `885b53821671…`. The seed-42 comparators (label-free, seed-independent) were reused unchanged. Every seed's evidence receipts match their files, and the status counts (VALID / LOW_COVERAGE / ABSTAIN) are identical across seeds.

## Selected checkpoints

| Expert | Fold | S42 | S3407 | S8675309 |
|---|---|---|---|---|
| P2.1 | BGL | step-1100 | step-700 | step-1000 |
| P2.1 | HDFS | step-900 | step-600 | step-500 |
| P2.2 | BGL | step-500 | step-100 | step-100 |
| P2.2 | HDFS | step-100 | step-500 | step-100 |
| P2.3 | BGL | step-300 | step-200 | step-100 |
| P2.3 | HDFS | step-500 | step-700 | step-100 |
| P2.4 | BGL | step-2000 | step-250 | step-1250 |
| P2.4 | HDFS | step-500 | step-750 | step-250 |

## BGL fold (labeled source: HDFS blocks)

Units and positives: S42 1509 units / 20 positive; S3407 1509 units / 20 positive; S8675309 1509 units / 20 positive.

### Per expert

| Expert | Metric | S42 | S3407 | S8675309 | Mean | Min | Max |
|---|---|---|---|---|---|---|---|
| P2.1 | AP | 0.0307 | 0.0859 | 0.0344 | 0.0503 | 0.0307 | 0.0859 |
| P2.1 | AUROC | 0.6714 | 0.6363 | 0.6530 | 0.6535 | 0.6363 | 0.6714 |
| P2.1 | FAR@R0.5 | 0.2236 | 0.2290 | 0.3378 | 0.2635 | 0.2236 | 0.3378 |
| P2.1 | FAR@R0.8 | 0.7817 | 0.7723 | 0.7965 | 0.7835 | 0.7723 | 0.7965 |
| P2.1 | Verdict | NOT_SHOWN | NOT_SHOWN | NOT_SHOWN | | | |
| P2.2 | AP | 0.2367 | 0.2190 | 0.2184 | 0.2247 | 0.2184 | 0.2367 |
| P2.2 | AUROC | 0.7207 | 0.6929 | 0.6852 | 0.6996 | 0.6852 | 0.7207 |
| P2.2 | FAR@R0.5 | 0.1545 | 0.1551 | 0.1525 | 0.1540 | 0.1525 | 0.1551 |
| P2.2 | FAR@R0.8 | 0.5413 | 0.5097 | 0.6944 | 0.5818 | 0.5097 | 0.6944 |
| P2.2 | Verdict | BEST_SINGLE | BEST_SINGLE | BEST_SINGLE | | | |
| P2.3 | AP | 0.2299 | 0.2084 | 0.1809 | 0.2064 | 0.1809 | 0.2299 |
| P2.3 | AUROC | 0.7167 | 0.6774 | 0.6952 | 0.6964 | 0.6774 | 0.7167 |
| P2.3 | FAR@R0.5 | 0.1558 | 0.1679 | 0.1484 | 0.1574 | 0.1484 | 0.1679 |
| P2.3 | FAR@R0.8 | 0.5050 | 0.6454 | 0.6038 | 0.5847 | 0.5050 | 0.6454 |
| P2.3 | Verdict | NOT_SHOWN | NOT_SHOWN | NOT_SHOWN | | | |
| P2.4 | AP | 0.0630 | 0.0796 | 0.1371 | 0.0932 | 0.0630 | 0.1371 |
| P2.4 | AUROC | 0.7471 | 0.7148 | 0.7480 | 0.7366 | 0.7148 | 0.7480 |
| P2.4 | FAR@R0.5 | 0.0806 | 0.1142 | 0.0813 | 0.0920 | 0.0806 | 0.1142 |
| P2.4 | FAR@R0.8 | 0.4137 | 0.4983 | 0.4231 | 0.4450 | 0.4137 | 0.4983 |
| P2.4 | Verdict | NOT_SHOWN | NOT_SHOWN | NOT_SHOWN | | | |

Best single: S42 P2.2; S3407 P2.2; S8675309 P2.2.

### P2.3 − P2.2 paired ΔAP (95% CI)

| Seed | ΔAP | CI |
|---|---|---|
| 42 | -0.0068 | [-0.0245, 0.0031] |
| 3407 | -0.0106 | [-0.0400, 0.0024] |
| 8675309 | -0.0374 | [-0.1374, 0.0084] |

### Combinations vs best single (ΔAP, 95% CI, verdict)

- S42: ALL_FOUR -0.1701 [-0.3102, -0.0284]; P2.2+P2.4 -0.1590 [-0.2923, -0.0134] NOT_SHOWN; P2.2+P2.1 -0.1798 [-0.3334, -0.0280] NOT_SHOWN; P2.2+P2.3 0.0015 [-0.0056, 0.0144] NOT_SHOWN
- S3407: ALL_FOUR -0.0667 [-0.1595, 0.0078]; P2.2+P2.4 -0.1385 [-0.2621, 0.0032] NOT_SHOWN; P2.2+P2.1 -0.1265 [-0.2247, -0.0007] NOT_SHOWN; P2.2+P2.3 -0.0087 [-0.0382, 0.0018] NOT_SHOWN
- S8675309: ALL_FOUR -0.1192 [-0.2103, 0.0014]; P2.2+P2.4 -0.0587 [-0.1776, 0.0265] NOT_SHOWN; P2.2+P2.1 -0.1133 [-0.2472, 0.0097] NOT_SHOWN; P2.2+P2.3 -0.0351 [-0.1298, 0.0053] NOT_SHOWN

## HDFS fold (labeled source: BGL lines)

Units and positives: S42 1536 units / 67 positive; S3407 1536 units / 67 positive; S8675309 1536 units / 67 positive.

### Per expert

| Expert | Metric | S42 | S3407 | S8675309 | Mean | Min | Max |
|---|---|---|---|---|---|---|---|
| P2.1 | AP | 0.1062 | 0.1661 | 0.1786 | 0.1503 | 0.1062 | 0.1786 |
| P2.1 | AUROC | 0.6752 | 0.8537 | 0.8289 | 0.7859 | 0.6752 | 0.8537 |
| P2.1 | FAR@R0.5 | 0.4255 | 0.1178 | 0.2369 | 0.2600 | 0.1178 | 0.4255 |
| P2.1 | FAR@R0.8 | 0.4758 | 0.2042 | 0.2621 | 0.3140 | 0.2042 | 0.4758 |
| P2.1 | Verdict | NOT_SHOWN | NOT_SHOWN | BEST_SINGLE | | | |
| P2.2 | AP | 0.1778 | 0.1454 | 0.1377 | 0.1536 | 0.1377 | 0.1778 |
| P2.2 | AUROC | 0.8771 | 0.8322 | 0.8457 | 0.8517 | 0.8322 | 0.8771 |
| P2.2 | FAR@R0.5 | 0.1042 | 0.1627 | 0.1777 | 0.1482 | 0.1042 | 0.1777 |
| P2.2 | FAR@R0.8 | 0.1600 | 0.1627 | 0.2056 | 0.1761 | 0.1600 | 0.2056 |
| P2.2 | Verdict | BEST_SINGLE | NOT_SHOWN | ADDS_EVIDENCE | | | |
| P2.3 | AP | 0.1671 | 0.2508 | 0.1659 | 0.1946 | 0.1659 | 0.2508 |
| P2.3 | AUROC | 0.8503 | 0.8583 | 0.8524 | 0.8537 | 0.8503 | 0.8583 |
| P2.3 | FAR@R0.5 | 0.1361 | 0.1715 | 0.0973 | 0.1350 | 0.0973 | 0.1715 |
| P2.3 | FAR@R0.8 | 0.2532 | 0.2410 | 0.2723 | 0.2555 | 0.2410 | 0.2723 |
| P2.3 | Verdict | ADDS_EVIDENCE | BEST_SINGLE | ADDS_EVIDENCE | | | |
| P2.4 | AP | 0.1441 | 0.0601 | 0.1068 | 0.1037 | 0.0601 | 0.1441 |
| P2.4 | AUROC | 0.8014 | 0.6716 | 0.7888 | 0.7539 | 0.6716 | 0.8014 |
| P2.4 | FAR@R0.5 | 0.1232 | 0.3179 | 0.1967 | 0.2126 | 0.1232 | 0.3179 |
| P2.4 | FAR@R0.8 | 0.3656 | 0.3921 | 0.2192 | 0.3256 | 0.2192 | 0.3921 |
| P2.4 | Verdict | ADDS_EVIDENCE | NOT_SHOWN | NOT_SHOWN | | | |

Best single: S42 P2.2; S3407 P2.3; S8675309 P2.1.

### P2.3 − P2.2 paired ΔAP (95% CI)

| Seed | ΔAP | CI |
|---|---|---|
| 42 | -0.0107 | [-0.0645, 0.0436] |
| 3407 | 0.1054 | [0.0118, 0.2061] |
| 8675309 | 0.0282 | [-0.0094, 0.0732] |

### Combinations vs best single (ΔAP, 95% CI, verdict)

- S42: ALL_FOUR 0.1821 [0.0814, 0.3041]; P2.2+P2.4 0.0827 [0.0363, 0.1381] ADDS_EVIDENCE; P2.2+P2.1 0.0085 [-0.0517, 0.0891] NOT_SHOWN; P2.2+P2.3 0.2388 [0.1469, 0.3381] ADDS_EVIDENCE
- S3407: ALL_FOUR 0.0992 [0.0132, 0.2136]; P2.3+P2.4 -0.0471 [-0.1015, 0.0034] NOT_SHOWN; P2.3+P2.1 -0.0652 [-0.1058, -0.0249] NOT_SHOWN; P2.3+P2.2 0.0784 [-0.0276, 0.1842] NOT_SHOWN
- S8675309: ALL_FOUR 0.2670 [0.1725, 0.3519]; P2.1+P2.4 0.0577 [-0.0147, 0.1412] NOT_SHOWN; P2.1+P2.3 0.0536 [0.0301, 0.0778] ADDS_EVIDENCE; P2.1+P2.2 0.1766 [0.1067, 0.2630] ADDS_EVIDENCE
