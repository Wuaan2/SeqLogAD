# REPORT-CS-001 — Zero-label cross-system log anomaly detection: final technical report

| Item | Value |
| --- | --- |
| Task | P4.8 (`configs/plan/excel-roadmap-v1.yaml`) |
| Scope | Two held-out target architectures, HDFS and BGL; seed 42; one locked labelled evaluation |
| Gates | G0 PASSED · G1 PASSED · G2 PARTIAL · G3 NOT_PASSED · G4 PASSED with stated limitations ([record](../../configs/protocols/g4-signature.yaml)) |
| Claims | [CLAIM-CS-001](CLAIM-CS-001.yaml), approved 2026-12-01 |
| Reproducibility | [REPRO-CS-001](REPRO-CS-001.json) · [P4.6 registry](../../configs/protocols/p4.6-run-v1.yaml) |
| Handoff | [HANDOFF.md](../HANDOFF.md) |

Sections 1-4 describe the **planned method**: what was frozen before any target label was read. Sections 5-6 are the
**empirical findings**, generated from the hashed artifacts and the approved claim map; no number in them is typed by
hand. Every claim is cited by its CLAIM-CS-001 id.

## Summary

SeqLogAD asks whether log-anomaly experts trained on other log architectures, adapted to an unseen target with an
unlabelled normal burn-in buffer only, can rank the target's anomalies. Four experts (a semantic and a reference
sequence expert on Llama-3.1-8B with LoRA, a lightweight sequence Transformer and a graph structural-temporal expert)
were trained on source architectures, calibrated on each target's normal buffer, and fused with equal weights. The
target labels were opened once per fold, after every prediction was hashed.

- **BGL:** equal-weight fusion ranked anomalous lines above their base rate (C1.1) and was not distinguishable from
  the best single expert chosen with the labels (C3.1).
- **HDFS:** equal-weight fusion did not rank anomalous blocks above their base rate, and ranked below both sequence
  experts and both baselines (C1.2, C3.2).
- **Adaptation:** the target buffer cut the alert volume that source calibration produced (C2.2), but the buffer
  thresholds did not hold the nominal 1% false-alarm rate (C2.3), and no component or the adaptation was shown to
  improve ranking (C2.4, C3.3).
- **Operating envelope:** below 1/8 of the buffer nothing could be scored, and the readiness check missed it on BGL
  (C4.1, C4.2); synthetic buffer contamination up to 10% lowered BGL AP in point estimate with every interval
  including 0, and changed HDFS AP by less than 0.0001 (C4.4); the "normal" buffer already held anomalies (C4.5).
- **Reproducibility:** every metric traces to hashed inputs and code, and the BGL fold reran byte for byte (C5.1).
- **Not claimed:** generalisation across log syntaxes, fusion superiority, the gate improving on equal weights,
  robustness to all drift, or reproduction in any environment (C1.3, C2.6, C3.4, C3.5, C4.9, C5.2).

## 1. Scope and research questions

The study is bounded to the architectures it evaluates ([P1.1 scope](../protocol/P1.1-research-scope.md),
[research questions](../research-questions.md)). Negative and null results are valid outcomes.

| RQ | Question | Allowed claim (roadmap) | Forbidden claim |
| --- | --- | --- | --- |
| RQ1 | Can a representation generalise across log syntaxes? | over the evaluated targets | universal generalisation |
| RQ2 | Can target normal-only adaptation calibrate unseen systems? | adapts without target labels | works before a sufficient buffer |
| RQ3 | Does adaptive fusion add value? | stable gain on evaluated domains | gain from an arbitrary score sum |
| RQ4 | What happens under drift, cold start and contamination? | known operating envelope | robust to all drift |
| RQ5 | Are the conclusions reproducible? | traceable conclusion | unbacked metric or claim |

## 2. Architecture (planned method)

### 2.1 Data, folds and label isolation

Four Loghub architectures ([S1](#8-sources)): HDFS, BGL, Hadoop and OpenStack. Under EXC-007 only HDFS and BGL are
target folds; each target is held out from the source training of its fold, and Hadoop and OpenStack are source-only
([Phase-1 record](../protocol/PHASE-1-RECORD.md)). Each target stream is cut chronologically into a burn-in segment, a
guard and the evaluation segment; the burn-in buffer (ADAPT-INPUT-001) was signed at G0. The canonical record has no
label field, and `src/seqlogad/protocol/labels.py` is the only module that may open target labels; it refuses every
scope but the final evaluation and logs each access.

### 2.2 Experts (Phase 2, seed 42)

| Expert | Design | Record |
| --- | --- | --- |
| P2.1 semantic | Llama-3.1-8B ([S11](#8-sources)) with a LoRA adapter ([S7](#8-sources)); reconstruction NLL of one log line | [contract](../../configs/models/semantic-v1.yaml) |
| P2.2 sequence reference | Llama-3.1-8B with LoRA; next-log NLL from up to 8 predecessors ([S5](#8-sources)) | [contract](../../configs/models/sequence-reference-v13r1.yaml) |
| P2.3 sequence lightweight | 37M-parameter Transformer trained from scratch on the P2.2 task | [design](../protocol/P2.3-lightweight-sequence-expert.md) |
| P2.4 GTAT structural/temporal | two-stream graph topology attention over up to 64 causal records ([S6](#8-sources)) | [design](../protocol/P2.4-gtat-structural-temporal-expert.md) |

All four write one evidence envelope (EVID-CS-001, [P2.5](../protocol/P2.5-common-evidence-contract.md)). The
diversity study [DIV-P2-001](DIV-P2-001.md) led to **G2 = PARTIAL**: learned fusion stays closed and equal-weight
fusion is the mandatory comparator. The Phase-2 package is frozen in
[P2-FREEZE-001](../../configs/protocols/p2-freeze-v1.yaml).

### 2.3 Zero-label target adaptation (Phase 3)

Everything below is fitted on the target's burn-in buffer only, without a target label
([S3](#8-sources), [S4](#8-sources)).

| Component | Rule | Record |
| --- | --- | --- |
| ADAPT-MEM-001 memory | statistics, graph view and prototypes of 32,768 burn-in windows; expert scores on the buffer | [P3.2](../protocol/P3.2-target-memory.md) |
| CAL-CS-001 calibration | `(raw - q50) / (q99 - q50)` on the expert's buffer scores; at least 1,000 scores | [P3.3-P3.4](../protocol/P3.3-P3.4-calibration-drift.md) |
| DRIFT-CS-001 drift | event-distribution and unseen-event/topology rates per block of 512 windows against buffer references | [P3.3-P3.4](../protocol/P3.3-P3.4-calibration-drift.md) |
| UNC-CS-001 uncertainty | an expert abstains only on insufficient evidence; fewer than 2 scored experts gives UNKNOWN_REVIEW ([S9](#8-sources)) | [P3.5](../protocol/P3.5-uncertainty.md) |
| EXPL-CS-001 thresholds | each method alerts above its buffer q99 (nominal 1% false-alarm rate); every alert explained | [P3.8 receipt](../../configs/protocols/p3.8-receipt-v1.yaml) |

### 2.4 Fusion and baselines

| Method | Definition | Record |
| --- | --- | --- |
| EQUAL_WEIGHT (primary) | mean calibrated score of the scored experts | [P3.6](../protocol/P3.6-fusion-baselines.md) |
| SINGLE_* | each expert's calibrated score alone | [P3.6](../protocol/P3.6-fusion-baselines.md) |
| TRANSFORMER_ENCODER | 2-layer bidirectional masked-record model fitted on the buffer windows | [P3.6](../protocol/P3.6-fusion-baselines.md) |
| ISOLATION_FOREST | hashed message counts, 200 trees, seed 42, fitted on the buffer windows | [P3.6](../protocol/P3.6-fusion-baselines.md) |
| GATE (exploratory) | MLP gate trained on synthetic mutations of source windows; never used for a claim | [P3.7](../protocol/P3.7-exploratory-gate.md) |
| ORACLE_BEST_SINGLE | the best single by AP, chosen with the labels; an upper bound only | [EVAL-PROTO-001](../../configs/protocols/eval-protocol-v1.yaml) |

## 3. Frozen evaluation protocol

[EVAL-PROTO-001](../../configs/protocols/eval-protocol-v1.yaml) was signed at P4.1 before any evaluation window was
scored ([signature](../../configs/protocols/p4.1-signature-v1.yaml)):

- 8,192 label-blind windows per fold, one per chronological stratum of the evaluation segment; an HDFS block is scored
  by the mean of its sampled windows, a BGL line is its own unit.
- Primary metric: non-interpolated average precision (AP); secondary: PR-AUC, AUROC, false-alarm rate at the frozen
  threshold and at recall 0.5/0.8, time to detect, latency, abstention in three views, drift share.
- Comparisons: equal weight minus the oracle best single, each single and each baseline; gate minus equal weight as
  exploratory. Paired cluster bootstrap, 2,000 replicates, seed 42; fewer than 20 positive units is
  INSUFFICIENT_POWER.
- The labels are opened once per fold, after every prediction manifest is hashed; nothing is tuned, refitted or
  reselected afterwards; the folds are never pooled.

The robustness tasks reuse that sample under their own preregistration
([P4.3-P4.5](../protocol/P4.3-P4.5-preregistration.md), [machine
spec](../../configs/protocols/p4.3-p4.5-prereg-v1.yaml)): ablation of each expert and of the target adaptation
(ABL-PROTO-001), burn-in fractions 1/16 to 1 with unseen-template and unseen-service subsets (COLD-PROTO-001), and
synthetic buffer contamination at 1-10% with controlled drift (CONTAM-PROTO-001). Each run is recorded in its registry:
[P4.2](../../configs/protocols/p4.2-run-v1.yaml), [P4.3](../../configs/protocols/p4.3-run-v1.yaml),
[P4.4](../../configs/protocols/p4.4-run-v1.yaml), [P4.5](../../configs/protocols/p4.5-run-v1.yaml).

## 4. Gates and decisions

| Gate | Decision | Record |
| --- | --- | --- |
| G0 Data & protocol | PASSED, 2026-09-06 | [g0-signatures](../../configs/protocols/g0-signatures.yaml) |
| G1 Target adaptation | PASSED, 2026-11-29 | [g1-signature](../../configs/protocols/g1-signature.yaml) |
| G2 Expert diversity | PARTIAL, 2026-11-22 | [g2-signature](../../configs/protocols/g2-signature.yaml) |
| G3 Fusion justified | NOT_PASSED, 2026-11-29 | [g3-signature](../../configs/protocols/g3-signature.yaml) |
| G4 Final evaluation | PASSED with stated limitations, 2026-12-01 | [g4-signature](../../configs/protocols/g4-signature.yaml) |

G3 NOT_PASSED forbids any claim that fusion is superior. G4 PASSED accepts the final evaluation as run under the frozen
protocol - frozen inputs, one label opening, a passing reproducibility receipt and no universal claim; it is not a
statement that the results are strong. It carries the three limitations G1 was signed with (L17-L19), including a BGL
buffer that held about twice the 5% contamination bound G1 assumed (C4.5).

<!-- BEGIN GENERATED: seqlogad.adaptation.report -->

## 5. Results

All tables below are generated from the hashed artifacts (`python -m seqlogad.adaptation.report write`).
AP is the primary metric; intervals are 95% paired cluster-bootstrap percentile intervals (2,000
replicates, seed 42); every result is per fold and the folds are never pooled. GATE is exploratory.

### 5.1 Per-target results (EXCLUDED view)

**HDFS** - 159 positive of 8103 sampled units (base rate 0.0196), power SUFFICIENT.

| Method | AP [95% CI] | AUROC | FAR at threshold | Alerted units (positive) | UNKNOWN_REVIEW share |
|---|---|---|---|---|---|
| EQUAL_WEIGHT | 0.0192 [0.0162, 0.0234] | 0.5153 | 0.0137 | 109 (0) | 0.0000 |
| GATE (exploratory) | 0.0263 [0.0205, 0.0378] | 0.5489 | 0.0000 | 0 (0) | 0.0000 |
| SINGLE_SEMANTIC_LLAMA | 0.0157 [0.0132, 0.0187] | 0.4069 | 0.0000 | 0 (0) | 0.0000 |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 0.0273 [0.0212, 0.0423] | 0.5689 | 0.0213 | 177 (8) | 0.0000 |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 0.0321 [0.0214, 0.0506] | 0.5628 | 0.0068 | 56 (2) | 0.0000 |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 0.0200 [0.0165, 0.0260] | 0.4984 | 0.0004 | 3 (0) | 0.0000 |
| TRANSFORMER_ENCODER | 0.0357 [0.0277, 0.0465] | 0.6138 | 0.0613 | 506 (19) | 0.0000 |
| ISOLATION_FOREST | 0.0458 [0.0342, 0.0699] | 0.6351 | 0.0102 | 88 (7) | 0.0000 |

**BGL** - 440 positive of 8192 sampled units (base rate 0.0537), power SUFFICIENT.

| Method | AP [95% CI] | AUROC | FAR at threshold | Alerted units (positive) | UNKNOWN_REVIEW share |
|---|---|---|---|---|---|
| EQUAL_WEIGHT | 0.1090 [0.0666, 0.1648] | 0.7006 | 0.0645 | 524 (24) | 0.0000 |
| GATE (exploratory) | 0.0894 [0.0522, 0.1440] | 0.7261 | 0.0402 | 321 (9) | 0.0000 |
| SINGLE_SEMANTIC_LLAMA | 0.0760 [0.0451, 0.1241] | 0.5699 | 0.0253 | 212 (16) | 0.0000 |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 0.1115 [0.0551, 0.1995] | 0.5802 | 0.0397 | 327 (19) | 0.0247 |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 0.1047 [0.0610, 0.1749] | 0.7472 | 0.0588 | 456 (0) | 0.0247 |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 0.1104 [0.0602, 0.1938] | 0.5611 | 0.0628 | 589 (102) | 0.0005 |
| TRANSFORMER_ENCODER | 0.0834 [0.0516, 0.1211] | 0.6828 | 0.6275 | 5298 (434) | 0.0000 |
| ISOLATION_FOREST | 0.0516 [0.0323, 0.0776] | 0.3863 | 0.0662 | 514 (1) | 0.0000 |

### 5.2 Equal-weight comparisons (EXCLUDED view)

The best single is chosen with the labels and is an upper bound only.

**HDFS** (best single: SINGLE_SEQUENCE_LIGHTWEIGHT)

| Comparison | ΔAP [95% CI] | Interval |
|---|---|---|
| EQUAL_WEIGHT minus ORACLE_BEST_SINGLE | -0.0129 [-0.0300, -0.0033] | below 0 |
| EQUAL_WEIGHT minus SINGLE_SEMANTIC_LLAMA | +0.0036 [+0.0022, +0.0058] | above 0 |
| EQUAL_WEIGHT minus SINGLE_SEQUENCE_LLAMA_REFERENCE | -0.0081 [-0.0218, -0.0030] | below 0 |
| EQUAL_WEIGHT minus SINGLE_SEQUENCE_LIGHTWEIGHT | -0.0129 [-0.0300, -0.0033] | below 0 |
| EQUAL_WEIGHT minus SINGLE_GTAT_STRUCTURAL_TEMPORAL | -0.0008 [-0.0050, +0.0019] | includes 0 |
| EQUAL_WEIGHT minus TRANSFORMER_ENCODER | -0.0164 [-0.0258, -0.0094] | below 0 |
| EQUAL_WEIGHT minus ISOLATION_FOREST | -0.0266 [-0.0493, -0.0156] | below 0 |
| GATE minus EQUAL_WEIGHT (exploratory) | +0.0070 [+0.0023, +0.0174] | above 0 |

**BGL** (best single: SINGLE_SEQUENCE_LLAMA_REFERENCE)

| Comparison | ΔAP [95% CI] | Interval |
|---|---|---|
| EQUAL_WEIGHT minus ORACLE_BEST_SINGLE | -0.0025 [-0.0735, +0.0571] | includes 0 |
| EQUAL_WEIGHT minus SINGLE_SEMANTIC_LLAMA | +0.0331 [+0.0089, +0.0580] | above 0 |
| EQUAL_WEIGHT minus SINGLE_SEQUENCE_LLAMA_REFERENCE | -0.0025 [-0.0735, +0.0571] | includes 0 |
| EQUAL_WEIGHT minus SINGLE_SEQUENCE_LIGHTWEIGHT | +0.0044 [-0.0256, +0.0239] | includes 0 |
| EQUAL_WEIGHT minus SINGLE_GTAT_STRUCTURAL_TEMPORAL | -0.0014 [-0.0695, +0.0532] | includes 0 |
| EQUAL_WEIGHT minus TRANSFORMER_ENCODER | +0.0257 [-0.0015, +0.0624] | includes 0 |
| EQUAL_WEIGHT minus ISOLATION_FOREST | +0.0574 [+0.0192, +0.1025] | above 0 |
| GATE minus EQUAL_WEIGHT (exploratory) | -0.0197 [-0.0486, +0.0075] | includes 0 |

### 5.3 Abstention views (AP)

**HDFS**

| Method | EXCLUDED | COUNTED_AS_ALERT | COUNTED_AS_NORMAL |
|---|---|---|---|
| EQUAL_WEIGHT | 0.0192 | 0.0192 | 0.0192 |
| GATE | 0.0263 | 0.0263 | 0.0263 |
| SINGLE_SEMANTIC_LLAMA | 0.0157 | 0.0157 | 0.0157 |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 0.0273 | 0.0273 | 0.0273 |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 0.0321 | 0.0321 | 0.0321 |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 0.0200 | 0.0200 | 0.0200 |
| TRANSFORMER_ENCODER | 0.0357 | 0.0357 | 0.0357 |
| ISOLATION_FOREST | 0.0458 | 0.0458 | 0.0458 |

**BGL**

| Method | EXCLUDED | COUNTED_AS_ALERT | COUNTED_AS_NORMAL |
|---|---|---|---|
| EQUAL_WEIGHT | 0.1090 | 0.1090 | 0.1090 |
| GATE | 0.0894 | 0.0894 | 0.0894 |
| SINGLE_SEMANTIC_LLAMA | 0.0760 | 0.0760 | 0.0760 |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 0.1115 | 0.1121 | 0.1078 |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 0.1047 | 0.1114 | 0.1014 |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 0.1104 | 0.1113 | 0.1103 |
| TRANSFORMER_ENCODER | 0.0834 | 0.0834 | 0.0834 |
| ISOLATION_FOREST | 0.0516 | 0.0516 | 0.0516 |

### 5.4 Detection time and latency

Detection time is an upper bound set by the sampling. Equal-weight and gate latency is the sum of the four
experts' seconds per window, measured on different devices.

**HDFS**

| Method | Detected / incidents with a sampled window | Median TTD (s) | Seconds per window | Device |
|---|---|---|---|---|
| EQUAL_WEIGHT | 0 / 159 | — | 0.6804 | SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES |
| GATE | 0 / 159 | — | 0.6804 | SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES |
| SINGLE_SEMANTIC_LLAMA | 0 / 159 | — | 0.1913 | COLAB_GPU |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 8 / 159 | 0.00 | 0.3460 | COLAB_GPU |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 2 / 159 | 3490.50 | 0.1422 | COLAB_GPU |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 0 / 159 | — | 0.0009 | LOCAL_CPU |
| TRANSFORMER_ENCODER | 19 / 159 | 0.00 | 2.6e-05 | LOCAL_CPU |
| ISOLATION_FOREST | 7 / 159 | 6084.00 | 1.6e-05 | LOCAL_CPU |

**BGL**

| Method | Detected / incidents with a sampled window | Median TTD (s) | Seconds per window | Device |
|---|---|---|---|---|
| EQUAL_WEIGHT | 20 / 222 | 1.31 | 0.7082 | SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES |
| GATE | 9 / 222 | 0.10 | 0.7082 | SUM_OF_THE_FOUR_EXPERTS_MIXED_DEVICES |
| SINGLE_SEMANTIC_LLAMA | 12 / 222 | 5.66 | 0.2056 | COLAB_GPU |
| SINGLE_SEQUENCE_LLAMA_REFERENCE | 18 / 222 | 43.09 | 0.3575 | COLAB_GPU |
| SINGLE_SEQUENCE_LIGHTWEIGHT | 0 / 222 | — | 0.1414 | COLAB_GPU |
| SINGLE_GTAT_STRUCTURAL_TEMPORAL | 76 / 222 | 6.74 | 0.0036 | LOCAL_CPU |
| TRANSFORMER_ENCODER | 217 / 222 | 7.62 | 1.5e-05 | LOCAL_CPU |
| ISOLATION_FOREST | 1 / 222 | 0.00 | 1.7e-05 | LOCAL_CPU |

### 5.5 Ablation (ABL-CS-001)

A component CONTRIBUTES only when removing it lowers AP with an interval entirely below 0.

**HDFS**

| Variant | AP [95% CI] | ΔAP vs reference [95% CI] | Interval |
|---|---|---|---|
| EQUAL_WEIGHT (reference) | 0.0192 [0.0162, 0.0234] |  |  |
| MINUS_GTAT | 0.0196 [0.0164, 0.0244] | +0.0004 [-0.0006, +0.0021] | includes 0 |
| MINUS_SEMANTIC | 0.0241 [0.0197, 0.0303] | +0.0048 [+0.0026, +0.0082] | above 0 |
| MINUS_SEQUENCE | 0.0185 [0.0155, 0.0224] | -0.0008 [-0.0019, +0.0001] | includes 0 |
| NO_TARGET_ADAPTATION | 0.0216 [0.0177, 0.0286] | +0.0023 [+0.0005, +0.0066] | above 0 |

Contribution: GTAT_STRUCTURAL_TEMPORAL NOT_SHOWN, SEMANTIC_LLAMA NOT_SHOWN, SEQUENCE_LLAMA_REFERENCE NOT_SHOWN, TARGET_ADAPTATION NOT_SHOWN. Optional variants: BASE_SEMANTIC NOT_RUN, BASE_SEQUENCE NOT_RUN.

**BGL**

| Variant | AP [95% CI] | ΔAP vs reference [95% CI] | Interval |
|---|---|---|---|
| EQUAL_WEIGHT (reference) | 0.1090 [0.0666, 0.1648] |  |  |
| MINUS_GTAT | 0.1004 [0.0564, 0.1702] | -0.0086 [-0.0356, +0.0275] | includes 0 |
| MINUS_SEMANTIC | 0.1055 [0.0674, 0.1567] | -0.0035 [-0.0191, +0.0113] | includes 0 |
| MINUS_SEQUENCE | 0.1084 [0.0658, 0.1676] | -0.0006 [-0.0216, +0.0210] | includes 0 |
| NO_TARGET_ADAPTATION | 0.0898 [0.0506, 0.1448] | -0.0192 [-0.0433, +0.0039] | includes 0 |

Contribution: GTAT_STRUCTURAL_TEMPORAL NOT_SHOWN, SEMANTIC_LLAMA NOT_SHOWN, SEQUENCE_LLAMA_REFERENCE NOT_SHOWN, TARGET_ADAPTATION NOT_SHOWN. Optional variants: BASE_SEMANTIC NOT_RUN, BASE_SEQUENCE NOT_RUN.

### 5.6 Cold start (ROB-COLD-001)

**HDFS** (readiness threshold 0.125)

| Buffer fraction | Buffer windows | Readiness | EW AP [95% CI] | ΔAP vs full buffer [95% CI] | EW UNKNOWN_REVIEW share |
|---|---|---|---|---|---|
| 0.0625 | 2048 | NOT_READY | — (every unit UNKNOWN_REVIEW) | — (every unit UNKNOWN_REVIEW) | 1.0000 |
| 0.125 | 4096 | READY | 0.0199 [0.0167, 0.0245] | +0.0007 [+0.0002, +0.0015] | 0.0000 |
| 0.25 | 8192 | READY | 0.0198 [0.0167, 0.0244] | +0.0006 [+0.0002, +0.0013] | 0.0000 |
| 0.5 | 16384 | READY | 0.0191 [0.0161, 0.0232] | -1.7e-04 [-4.2e-04, +2.1e-05] | 0.0000 |
| 1.0 | 32768 | READY | 0.0192 [0.0162, 0.0234] | reference | 0.0000 |

**BGL** (readiness threshold 0.125)

| Buffer fraction | Buffer windows | Readiness | EW AP [95% CI] | ΔAP vs full buffer [95% CI] | EW UNKNOWN_REVIEW share |
|---|---|---|---|---|---|
| 0.0625 | 2048 | READY | — (every unit UNKNOWN_REVIEW) | — (every unit UNKNOWN_REVIEW) | 1.0000 |
| 0.125 | 4096 | READY | 0.1067 [0.0667, 0.1589] | -0.0024 [-0.0126, +0.0068] | 0.0000 |
| 0.25 | 8192 | READY | 0.1044 [0.0659, 0.1561] | -0.0046 [-0.0179, +0.0061] | 0.0000 |
| 0.5 | 16384 | READY | 0.1070 [0.0659, 0.1634] | -0.0020 [-0.0059, +0.0018] | 0.0000 |
| 1.0 | 32768 | READY | 0.1090 [0.0666, 0.1648] | reference | 0.0000 |

Unseen scenario at the full buffer (point metrics; below 20 positives no comparison is made):

| Fold | Subset | Units | Positive units | EW AP | Power |
|---|---|---|---|---|---|
| HDFS | UNSEEN_TEMPLATE | 501 | 17 | 0.0366 | INSUFFICIENT_POWER |
| HDFS | SEEN_TEMPLATE | 7602 | 142 | 0.0183 | SUFFICIENT |
| HDFS | UNSEEN_SERVICE | 0 | 0 | — | EMPTY |
| HDFS | SEEN_SERVICE | 8103 | 159 | 0.0192 | SUFFICIENT |
| BGL | UNSEEN_TEMPLATE | 5011 | 432 | 0.2000 | SUFFICIENT |
| BGL | SEEN_TEMPLATE | 3181 | 8 | 0.0112 | INSUFFICIENT_POWER |
| BGL | UNSEEN_SERVICE | 0 | 0 | — | EMPTY |
| BGL | SEEN_SERVICE | 8192 | 440 | 0.1090 | SUFFICIENT |

### 5.7 Buffer contamination and controlled drift (ROB-CONTAM-001)

**HDFS** - the clean buffer already held 864 anomalous of 32768 window targets (0.0264).

| Synthetic rate | EW AP [95% CI] | ΔAP vs clean [95% CI] | Interval |
|---|---|---|---|
| 0.0 | 0.0192 [0.0162, 0.0234] | reference |  |
| 0.01 | 0.0192 [0.0162, 0.0234] | -5.1e-06 [-2.9e-05, +1.6e-05] | includes 0 |
| 0.02 | 0.0192 [0.0162, 0.0234] | -1.2e-05 [-6.2e-05, +3.1e-05] | includes 0 |
| 0.05 | 0.0192 [0.0162, 0.0234] | -2.0e-05 [-5.5e-05, +8.4e-06] | includes 0 |
| 0.1 | 0.0192 [0.0162, 0.0234] | -4.6e-05 [-8.9e-05, -1.1e-05] | below 0 |

**BGL** - the clean buffer already held 3266 anomalous of 32768 window targets (0.0997).

| Synthetic rate | EW AP [95% CI] | ΔAP vs clean [95% CI] | Interval |
|---|---|---|---|
| 0.0 | 0.1090 [0.0666, 0.1648] | reference |  |
| 0.01 | 0.1063 [0.0652, 0.1606] | -0.0027 [-0.0070, +0.0006] | includes 0 |
| 0.02 | 0.1045 [0.0646, 0.1572] | -0.0045 [-0.0132, +0.0019] | includes 0 |
| 0.05 | 0.1030 [0.0634, 0.1564] | -0.0060 [-0.0172, +0.0025] | includes 0 |
| 0.1 | 0.1022 [0.0627, 0.1555] | -0.0068 [-0.0173, +0.0016] | includes 0 |

Controlled drift at the clean buffer (point metrics):

| Fold | Subset | Units | Positive units | EW AP | Power |
|---|---|---|---|---|---|
| HDFS | DRIFT_REVIEW | 8103 | 159 | 0.0192 | SUFFICIENT |
| HDFS | IN_REFERENCE | 0 | 0 | — | EMPTY |
| BGL | DRIFT_REVIEW | 7168 | 439 | 0.1166 | SUFFICIENT |
| BGL | IN_REFERENCE | 1024 | 1 | 0.0013 | INSUFFICIENT_POWER |

### 5.8 Reproducibility (REPRO-CS-001)

| Check | Result |
|---|---|
| Artifact manifests re-hashed | 44 |
| Unresolved digests | 0 |
| Metrics artifacts not recorded in a committed file | 0 |
| Artifacts changed after they were written | 0 |
| Raw datasets against their manifests | BGL VALID, HDFS_v1 VALID |
| Clean-checkout rerun (FOLD-TARGET-ARCH-BGL) | PASS - every rebuilt stage is byte-identical to the frozen one |

## 6. Claims and limitations (CLAIM-CS-001)

Copied from the approved claim map (APPROVED, 2026-12-01); each number in a
claim is checked against its artifact by `python -m seqlogad.adaptation.claims`.

- **C1.1** (RQ1, ALLOWED) On the BGL target fold, zero-label equal-weight fusion ranked anomalous log lines above their base rate - AP 0.1090 [95% CI 0.0666, 0.1648] against a positive share of 440/8192 (0.0537), AUROC 0.70. The comparison with the base rate is descriptive.
- **C1.2** (RQ1, ALLOWED) On the HDFS target fold, equal-weight fusion did not rank anomalous blocks above their base rate - AP 0.0192 [0.0162, 0.0234] against a positive share of 159/8103 (0.0196), AUROC 0.52. The highest AP of any evaluated method, Isolation Forest's, was 0.0458 [0.0342, 0.0699], about 2.3 times the base rate.
- **C1.3** (RQ1, WITHDRAWN) The representation generalises across log syntaxes. *Reason: the evidence carries one of the two evaluated targets (BGL, C1.1) and not the other (HDFS, C1.2); RQ1 allows generalisation over evaluated targets only, and G4 forbids a universal claim.*
- **C2.1** (RQ2, ALLOWED) The label-access log records two target-label openings, one per fold, both with scope FINAL_EVALUATION and both made after every method's predictions on that fold were written and hashed; no artifact changed after it was written.
- **C2.2** (RQ2, ALLOWED) Target normal-only adaptation cut the alert volume that source calibration produced. With target-buffer anchors and thresholds, equal-weight fusion alerted on 109/8192 (HDFS, 1.3%) and 524/8192 (BGL, 6.4%) evaluation windows; with the source anchors and threshold (NO_TARGET_ADAPTATION) it alerted on 2340/8192 (28.6%) and 6360/8192 (77.6%). These counts were recorded before the labels were opened; the BGL rate is still above the nominal 1% (C2.3).
- **C2.3** (RQ2, ALLOWED) The thresholds fixed on the target normal buffer (buffer q99, nominal false-alarm rate 1%) did not hold the nominal rate on later target logs - the equal-weight false-alarm rate was 1.37% on HDFS and 6.45% on BGL. The departure was visible in the label-free alert counts before the labels were opened.
- **C2.4** (RQ2, ALLOWED) Target adaptation was not shown to improve ranking. Removing it changed equal-weight AP by +0.0023 [+0.0005, +0.0066] on HDFS and by -0.0192 [-0.0433, +0.0039] on BGL; ABL-PROTO-001 rates its contribution NOT_SHOWN on both folds.
- **C2.5** (RQ2, ALLOWED) With the full burn-in buffer, equal-weight fusion abstained (UNKNOWN_REVIEW) on no evaluation unit of either fold, so its AP is the same in the three abstention views.
- **C2.6** (RQ2, WITHDRAWN) The adapted system works from the first target logs. *Reason: below 1/8 of the burn-in buffer the calibration has too few scores and every unit is UNKNOWN_REVIEW (C4.1); RQ2 forbids a claim of working before a sufficient normal buffer.*
- **C3.1** (RQ3, QUALIFIED) On BGL, equal-weight fusion was not distinguishable from the best single expert chosen with the labels (AP difference -0.0025 [-0.0735, +0.0571]) and ranked above the semantic expert (+0.0331 [+0.0089, +0.0580]) and Isolation Forest (+0.0574 [+0.0192, +0.1025]); against the Transformer encoder the interval includes 0 (+0.0257 [-0.0015, +0.0624]). *Qualifier: the best single expert is an upper bound picked with the labels; no superiority claim (G3 NOT_PASSED).*
- **C3.2** (RQ3, ALLOWED) On HDFS, equal-weight fusion ranked below the best single expert, the lightweight sequence expert (-0.0129 [-0.0300, -0.0033]), below the reference sequence expert (-0.0081 [-0.0218, -0.0030]), the Transformer encoder (-0.0164 [-0.0258, -0.0094]) and Isolation Forest (-0.0266 [-0.0493, -0.0156]); it was not distinguishable from GTAT (-0.0008 [-0.0050, +0.0019]) and ranked above the semantic expert only (+0.0036 [+0.0022, +0.0058]).
- **C3.3** (RQ3, ALLOWED) None of the four ablated components - the semantic expert, the reference sequence expert, GTAT and the target adaptation - was shown to contribute to equal-weight AP on either fold (ABL-PROTO-001 NOT_SHOWN for all four); the lightweight sequence expert was not ablated. On HDFS, removing the semantic expert raised AP by +0.0048 [+0.0026, +0.0082]; the rule has no category for that direction, so it is reported as observed.
- **C3.4** (RQ3, WITHDRAWN) Fusion is superior to single experts and to the baselines. *Reason: G3 is NOT_PASSED, which forbids the claim; the results do not carry it either (C3.1, C3.2).*
- **C3.5** (RQ3, WITHDRAWN) The learned gate improves on equal weighting. *Reason: GATE is exploratory under EVAL-PROTO-001; its differences are reported as exploratory only (HDFS +0.0070 [+0.0023, +0.0174], BGL -0.0197 [-0.0486, +0.0075]).*
- **C4.1** (RQ4, ALLOWED) With 1/16 of the burn-in buffer (2,048 windows, 521 HDFS and 514 BGL buffer scores per expert, below the 1,000 the calibration needs) equal-weight fusion returned UNKNOWN_REVIEW for every evaluation unit on both folds. From 1/8 of the buffer on, equal-weight AP stayed close to the full buffer (difference at 1/8 - HDFS +0.0007 [+0.0002, +0.0015], BGL -0.0024 [-0.0126, +0.0068]); the readiness threshold is 1/8 on both folds.
- **C4.2** (RQ4, ALLOWED) The label-free readiness check did not detect that failure on BGL - it reported READY at 1/16 of the buffer, where no unit could be scored. On HDFS it reported NOT_READY at 1/16.
- **C4.3** (RQ4, ALLOWED) On BGL, 432 of the 440 anomalous evaluation lines carry a template absent from every burn-in record (5,011 of 8,192 units), and equal-weight AP on that subset was 0.200 (point estimate). The seen-template subset holds 8 positives (insufficient power), so seen and unseen anomalies are not compared. No evaluation unit of either fold carried a service absent from the burn-in records.
- **C4.4** (RQ4, ALLOWED) Adding synthetic anomalous windows to the buffer at 1, 2, 5 and 10% lowered equal-weight AP on BGL at every rate in point estimate (0.1090 clean, 0.1022 at 10%), with every interval including 0 (-0.0068 [-0.0173, +0.0016] at 10%). On HDFS the largest change was -4.6e-05 [-8.9e-05, -1.1e-05], at 10%.
- **C4.5** (RQ4, ALLOWED) The burn-in buffer assumed normal already held anomalous targets - 2.64% of buffer window targets on HDFS and 9.97% on BGL, counted at the single label opening after every prediction was fixed. The BGL share is about twice the 5% contamination bound that G1 accepted as an unmeasured assumption; the HDFS share is within it.
- **C4.6** (RQ4, ALLOWED) The drift monitor marked 16 of 16 evaluation blocks on HDFS and 14 of 16 on BGL as DRIFT_REVIEW, so on these targets the drift state says little about which windows to trust. On BGL the in-reference subset holds a single positive (insufficient power).
- **C4.7** (RQ4, ALLOWED) Equal-weight fusion detected 0 of the 159 HDFS incidents holding a sampled window and 20 of the 222 BGL ones, with a median of 1.31 s from an incident's first line to its first alert - an upper bound set by the sampling.
- **C4.8** (RQ4, QUALIFIED) Scoring one window with the four experts took 0.68 s on HDFS and 0.71 s on BGL, summed over experts timed on different devices (three on a Colab GPU, GTAT on a local CPU); the two CPU baselines took 1.5e-05 to 2.6e-05 s per window. *Qualifier: a sum of per-expert timings from the run receipts, not an end-to-end deployment latency.*
- **C4.9** (RQ4, WITHDRAWN) The system is robust to drift, cold start and buffer contamination. *Reason: RQ4 allows only the known operating envelope of the evaluated scenarios (C4.1-C4.6); robustness to all drift is forbidden.*
- **C5.1** (RQ5, ALLOWED) Every reported metric traces to hashed artifacts, their inputs and the code revision that built them, with no unresolved digest over 44 artifact manifests, and a rerun of the BGL fold from a clean checkout reproduced its predictions and every metrics artifact byte for byte.
- **C5.2** (RQ5, WITHDRAWN) The results reproduce in any software environment. *Reason: reproduction was shown in the recorded Windows environment only; requirements.lock describes another environment and was not tested (REPRO-CS-001 discrepancies).*

Limitations:

- **L1** (evaluated architectures) Two target folds only, HDFS and BGL, each held out from its own source training; Hadoop and OpenStack are source-only (EXC-007, EXC-004). No claim reaches another log system.
- **L2** (sampling) 8,192 label-blind windows per fold (about 1 in 511 HDFS and 1 in 261 BGL records); an HDFS block is scored by the mean of its sampled windows; time to detect is an upper bound set by the sampling.
- **L3** (seeds) The final evaluation uses seed 42 only; the confirmation seeds were not used (SEED-CONFIRM-001), so seed variance of the final numbers is not measured.
- **L4** (burn-in assumptions) The burn-in buffer is assumed normal but held 2.64% (HDFS) and 9.97% (BGL) anomalous targets; thresholds at the buffer q99 therefore did not hold the nominal 1% false-alarm rate on later logs.
- **L5** (burn-in assumptions) Calibration needs at least 1,000 buffer scores per expert (about 1/8 of the buffer here); the label-free readiness check does not test that minimum and reported READY on BGL where nothing could be scored.
- **L6** (drift) The drift monitor flags nearly every evaluation block (HDFS 16/16, BGL 14/16), so it cannot separate trusted from untrusted windows on these targets.
- **L7** (contamination) The contamination scenarios are synthetic (three FUS-GATE-001 mutation types at 1-10%, one seed) and add to the natural contamination already in the buffer; other contamination types were not tested.
- **L8** (abstention) Equal-weight fusion never abstained with the full buffer; the sequence experts are LOW_COVERAGE on 202 BGL windows and GTAT abstains on 4, so single-expert results differ across the three abstention views.
- **L9** (statistical power) Subsets below 20 positive units carry no comparison - HDFS unseen templates (17), BGL seen templates (8), BGL in-reference drift (1); the unseen-service subset is empty on both folds.
- **L10** (fusion evidence) G3 is NOT_PASSED and G2 PARTIAL; the gate is exploratory, the oracle best single uses the labels, and the optional BASE_SEMANTIC and BASE_SEQUENCE ablations were not run.
- **L11** (HDFS result) On HDFS every method ranked anomalies near their base rate; why the experts did not transfer to HDFS was not analysed, and any cause given in the report is a hypothesis.
- **L12** (metrics) AP is the primary metric; the trapezoidal PR-AUC overstates heavily tied scores (HDFS semantic expert PR-AUC 0.0745 against AP 0.0157). Comparisons with the base rate are descriptive, not preregistered tests.
- **L13** (latency) Latency sums per-expert timings from different devices; the Colab receipts do not name the GPU, so it is not a deployment latency.
- **L14** (reproducibility) One fold (BGL) was rerun from a clean checkout; the GPU stages were not rerun, and the run environment differs from requirements.lock (REPRO-CS-001).
- **L15** (intervals) Each interval is a 95% paired cluster-bootstrap percentile interval (2,000 replicates) for one comparison; no correction for the number of comparisons was preregistered, so a single interval that excludes 0 is read with that in mind.
- **L16** (ground truth and time span) The ground truth is the public dataset labels (HDFS block labels, BGL alert flags), whose noise was not assessed; the HDFS evaluation windows cover about 8.4 hours of one day, the BGL ones about 5.4 months.
- **L17** (calibration stability (G1)) CAL-CS-001 reproduced its anchors on all 8 expert-folds, but 5 of 8 fail the preregistered chronological-split band, so the buffer calibration may not hold over the evaluation period; the false-alarm departures of C2.3 are consistent with that.
- **L18** (contamination bound (G1)) G1 accepted a 5% contamination bound for the burn-in buffer as an unmeasured assumption. Counted at the single label opening, the HDFS buffer held 2.64% anomalous window targets, within the bound, and the BGL buffer 9.97%, about twice it; the BGL adaptation therefore ran on a buffer outside the G1 assumption (C4.5).
- **L19** (drift topology threshold (G1)) The unseen-topology threshold of DRIFT-CS-001 is 0 on both folds, so any component, severity or location absent from the buffer sends an evaluation block to DRIFT_REVIEW. Which drift signal set each DRIFT_REVIEW flag of C4.6 is not broken down here.

<!-- END GENERATED -->

## 7. Reproducibility and handoff

[HANDOFF.md](../HANDOFF.md) lists every component of the reproducibility bundle with its location, digest and
licence, and the commands that rebuild each stage. The audit itself is
[REPRO-CS-001](REPRO-CS-001.json): its explained discrepancies (Windows CRLF digests of three builders and one
report, a `requirements.lock` that is not the run environment, and the Windows-reserved module name `nul.py`) are in
the [P4.6 registry](../../configs/protocols/p4.6-run-v1.yaml).

## 8. Sources

Full registry: [ACTIVE_REFERENCES](../references/ACTIVE_REFERENCES.md).

| Key | Source | Used for |
| --- | --- | --- |
| S1 | Loghub: A Large Collection of System Log Datasets for AI-driven Log Analytics, ISSRE 2023, [doi:10.1109/ISSRE59848.2023.00071](https://doi.org/10.1109/ISSRE59848.2023.00071); data [Zenodo 10.5281/zenodo.8196385](https://doi.org/10.5281/zenodo.8196385) | datasets and their provenance |
| S3 | LogDLR: Unsupervised Cross-System Log Anomaly Detection Through Domain-Invariant Latent Representation, IEEE TDSC 2025, [doi:10.1109/TDSC.2025.3548050](https://doi.org/10.1109/TDSC.2025.3548050) | cross-system representation direction |
| S4 | ZeroLog: Zero-Label Generalizable Cross-System Log-based Anomaly Detection, arXiv 2025 (preprint), [arXiv:2511.05862](https://arxiv.org/abs/2511.05862) | zero-label target protocol design |
| S5 | LogLLaMA: Transformer-based log anomaly detection with LLaMA, arXiv 2025 (preprint), [arXiv:2503.14849](https://arxiv.org/abs/2503.14849) | LLaMA-family next-log modelling |
| S6 | LogGT: Cross-system log anomaly detection via heterogeneous graph feature and transfer learning, ESWA 2024, [doi:10.1016/j.eswa.2024.124082](https://doi.org/10.1016/j.eswa.2024.124082) | graph features for cross-system detection |
| S7 | LoRA: Low-Rank Adaptation of Large Language Models, 2021 (ICLR 2022), [arXiv:2106.09685](https://arxiv.org/abs/2106.09685) | frozen base with low-rank adapters |
| S9 | SelectiveNet: A Deep Neural Network with an Integrated Reject Option, ICML 2019, [PMLR 97](https://proceedings.mlr.press/v97/geifman19a.html) | abstention and risk-coverage |
| S11 | Introducing Llama 3.1, Meta AI 2024 (vendor documentation), [ai.meta.com](https://ai.meta.com/blog/meta-llama-3-1/) | base model revision and licence |

The preprints (S4, S5) are design references only; they establish no performance for this project.
