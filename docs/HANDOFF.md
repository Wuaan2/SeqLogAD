# SeqLogAD handoff — reproducibility bundle

This page opens the bundle behind [REPORT-CS-001](reports/REPORT-CS-001.md): where each part lives, how to check that it
is the part the report used, under which licence it may be shared, and which command rebuilds it. Git holds the code,
configs, receipts and reports; the data, the processed artifacts and the model checkpoints are too large or not ours to
commit, so git holds their SHA-256 digests instead.

> [!WARNING]
> The target labels were opened once, on 2026-12-01 (EVAL-CS-001). Never run `python -m seqlogad.adaptation.eval_metrics open`
> again; the code refuses a second opening, and any new labelled analysis needs a new preregistration.

## 1. Components

| Part | Location | Identity | Licence |
| --- | --- | --- | --- |
| Code, configs, receipts, reports | this git repository | the commit that holds this file; builder digests resolved to commits in [REPRO-CS-001](reports/REPRO-CS-001.json) | **not chosen yet** — the project owner must select one (see [README](../README.md#scientific-integrity-and-license)) |
| Raw logs (HDFS v1, BGL; Hadoop and OpenStack as sources) | [Loghub, Zenodo 10.5281/zenodo.8196385](https://doi.org/10.5281/zenodo.8196385), unpacked under `<data root>/data/raw/` | fingerprints in the [dataset manifests](../data/manifests/); corpus digests and licences in the [dataset registry](../data/registry/dataset_registry.csv) | CC-BY-4.0; cite Loghub (S1) |
| Protocol artifacts (streams, folds, burn-in buffers, label-access log) | `<data root>/data/processed/protocol/` (outside git) | G0 receipt and [Phase-1 record](protocol/PHASE-1-RECORD.md) | derived from the raw logs |
| Base model | Hugging Face `meta-llama/Llama-3.1-8B`, revision `d04e592bb4f6aa9cfee91e2e20afa771667e1d4b` ([freeze contract](../configs/models/base-freeze-v1.yaml)) | pinned revision, shard hashes checked at load | Llama 3.1 Community License; gated, each user accepts it with their own Hugging Face account |
| Phase-2 checkpoints, code and data packages (LoRA adapters, lightweight sequence model, GTAT) | Google Drive `MyDrive/SeqLogAD/` | path and SHA-256 of every file in [P2-FREEZE-001](../configs/protocols/p2-freeze-v1.yaml) | adapters derived from Llama 3.1 carry its licence terms |
| Target memory and adaptation artifacts (ADAPT-MEM-001, CAL, DRIFT, UNC, FUS-BASE, FUS-GATE, EXPL) | `<data root>/data/processed/{memory,adaptation}/` (outside git) | every manifest and file digest in [REPRO-CS-001](reports/REPRO-CS-001.json) | derived |
| Buffer-pass and evaluation scores from Colab | `<data root>/Phase 3/P3.2_Memory/buffer_pass`, `Phase 4/P4.2_Eval/eval_scores`, `Phase 4/P4.5_Contam/contam_scores` and their zips | digests in REPRO-CS-001 and the run registries | derived |
| Evaluation artifacts (EVAL-CS-001, ABL-CS-001, ROB-COLD-001, ROB-CONTAM-001) | `<data root>/data/processed/evaluation/` (outside git) | REPRO-CS-001 and the [P4.2](../configs/protocols/p4.2-run-v1.yaml), [P4.3](../configs/protocols/p4.3-run-v1.yaml), [P4.4](../configs/protocols/p4.4-run-v1.yaml), [P4.5](../configs/protocols/p4.5-run-v1.yaml) registries | derived |
| Claims and report | [CLAIM-CS-001](reports/CLAIM-CS-001.yaml), [REPORT-CS-001](reports/REPORT-CS-001.md) | checked against the artifacts by the commands in section 4 | follows the code licence |

The run registries also record every failed or stopped run and its fix (`implementation_notes`).

## 2. Environment

- **Local CPU stages** ran in one Windows venv: Python 3.13.9, torch 2.15.0+cpu, scikit-learn 1.9.1, polars 2.1.0,
  numpy 2.5.4. The full package list is `environment.installed` in [REPRO-CS-001](reports/REPRO-CS-001.json).
  `requirements.lock` is an older macOS snapshot and is not that environment ([P4.6 discrepancies](../configs/protocols/p4.6-run-v1.yaml)).
- **GPU stages** (P2.1-P2.3 training and scoring, the P3.2 buffer pass, P4.2 stage B, the P4.5 copies) ran on Colab
  from the notebooks in [`colab/`](../colab/); the Llama experts need a GPU with about 20 GiB for BF16 (an L4 was
  requested). The Hugging Face token stays in Colab Secrets as `HF_TOKEN`.
- **Windows clone:** set `core.protectNTFS false` before checkout, because `src/seqlogad/protocol/nul.py` uses a
  name Windows reserves.
- **Local commands** run from the repository root with `PYTHONPATH=src` (and `PYTHONIOENCODING=utf-8` on Windows);
  `<data root>` is the folder holding `data/` and the `Phase N/` folders.

## 3. Rebuild order

Each stage writes once and refuses to overwrite; its design document and receipt name its inputs. Run `--help` on an
entry point for its arguments.

| Stage | Entry point | Where it runs | Record |
| --- | --- | --- | --- |
| P1 plan, streams, protocol, G0 | `python scripts/extract_excel_roadmap.py`, `scripts/build_streams.py`, `scripts/build_protocol.py` | CPU | [README](../README.md#reproduce) |
| P2.1-P2.4 experts | notebooks `colab/P2.1_Semantic`, `P2.2_Sequence`, `P2.3_Lightweight`, `P2.4_GTAT` | Colab GPU | [P2.7 freeze](protocol/P2.7-phase2-freeze.md) |
| P2.6 diversity | `colab/P2.6_Diversity`, `scripts/analyze_diversity.py` | Colab + CPU | [DIV-P2-001](reports/DIV-P2-001.md) |
| P3.2 target memory | `scripts/build_target_memory.py`, notebook `colab/P3.2_Memory` | CPU + Colab GPU | [P3.2](protocol/P3.2-target-memory.md) |
| P3.3-P3.8 adaptation | `python -m seqlogad.adaptation.{calibration,drift,uncertainty,baselines,gate,explanation} build` (gate scores on `colab/P3.7_Gate`) | CPU (+ Colab) | [P3.3-P3.4](protocol/P3.3-P3.4-calibration-drift.md), [P3.5](protocol/P3.5-uncertainty.md), [P3.6](protocol/P3.6-fusion-baselines.md), [P3.7](protocol/P3.7-exploratory-gate.md) |
| P4.2 stage A view, stage B scores | `python -m seqlogad.adaptation.eval_pass view`, notebook `colab/P4.2_Eval` (P2.4 with `eval_pass score` on CPU) | CPU + Colab GPU | [P4.2 registry](../configs/protocols/p4.2-run-v1.yaml) |
| P4.2 stage C predictions, latency | `python -m seqlogad.adaptation.eval_predict build`, `python -m seqlogad.adaptation.eval_latency` | CPU | P4.2 registry |
| P4.3-P4.5 predictions | `python -m seqlogad.adaptation.{ablation,cold_start}`, `python -m seqlogad.adaptation.contamination {view,score,predict}` (scores on `colab/P4.5_Contam`) | CPU + Colab GPU | P4.3-P4.5 registries |
| P4.2 stage D labels | `eval_metrics open` — **done once; never again** | CPU | P4.2 registry |
| P4.2-P4.5 metrics | `python -m seqlogad.adaptation.eval_metrics metrics`, `python -m seqlogad.adaptation.robustness_metrics` | CPU | P4.2-P4.5 registries |

## 4. Checks a receiver can run

| Check | Command | Expected |
| --- | --- | --- |
| Unit tests | `python -m pytest -q` in a Python 3.12 editable install (`python -m pip install -e .`); on Windows set `PYTHONUTF8=1` | all pass; tests whose local data is absent (raw logs, gitignored artifacts) skip. In the recorded Windows venv (Python 3.13, run with `PYTHONPATH=src`) the 4 environment-policy tests of `tests/test_environment.py` fail |
| Raw data, artifacts, digests | `python -m seqlogad.adaptation.repro manifest --root <data root> --repo-root . --out <file>` (extra roots as in the [P4.6 registry](../configs/protocols/p4.6-run-v1.yaml)) | no unresolved digest, no changed file, both datasets VALID |
| One-fold clean rerun | `repro scratch`, then the stage C/D and robustness commands of the P4.6 registry, then `repro compare` | every rebuilt stage byte-identical |
| Claims | `python -m seqlogad.adaptation.claims --root <data root> --repo-root .` | 0 errors |
| Report tables | `python -m seqlogad.adaptation.report check --root <data root> --repo-root .` | `generated_part_up_to_date: true` |
