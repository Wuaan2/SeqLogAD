"""Build the two Colab uploads of the P4.2 evaluation scoring pass: the code ZIP and the evaluation view ZIP.

Code: same layout as scripts/package_colab_gate.py plus EVAL-PROTO-001 and its signature. View: the stage-A view of
each fold (every file artifact.json lists, so the view is re-hashed on load) under data/processed/evaluation/.
Usage: python scripts/package_colab_eval.py <code.zip> <view.zip> --root <folder holding data/processed/evaluation>
"""
import argparse
import hashlib
import json
from pathlib import Path

from package_colab_gate import GATE_FILES, GATE_PACKAGES
from package_colab_memory import MEMORY_FILES, MEMORY_PACKAGES, write_zip
from package_colab_s42 import FILES, PACKAGES, git

ROOT_NAME = "seqlogad_code_eval"
EVAL_FILES = ["configs/protocols/eval-protocol-v1.yaml", "configs/protocols/p4.1-signature-v1.yaml"]
VIEW = "data/processed/evaluation/EVAL-CS-001"
FOLDS = ["FOLD-TARGET-ARCH-BGL", "FOLD-TARGET-ARCH-HDFS"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("code_zip")
    parser.add_argument("view_zip")
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    modules = [p.relative_to(repo).as_posix() for package in PACKAGES + MEMORY_PACKAGES + GATE_PACKAGES
               for p in (repo / package).rglob("*.py")]
    names = sorted(set(FILES + MEMORY_FILES + GATE_FILES + EVAL_FILES + modules))
    blobs = {n: (repo / n).read_bytes().replace(b"\r\n", b"\n") for n in names}
    files = {n: hashlib.sha256(b).hexdigest() for n, b in blobs.items()}
    commit = git(repo, "rev-parse", "HEAD").decode().strip()
    changed = git(repo, "status", "--porcelain", "--", *names).decode().strip()
    blobs["CODE_PROVENANCE.json"] = json.dumps(
        {"files": files, "git": {"base_commit": commit, "dirty": bool(changed)}, "real_gpu_training_performed": False,
         "schema": "SEQLOGAD-CODE-PROVENANCE-2", "seed": 42, "task": "P4.2", "protocol": "EVAL-PROTO-001"},
        indent=2, sort_keys=True).encode() + b"\n"
    blobs["checksums.sha256"] = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n"
                                        for n, b in sorted(blobs.items())).encode()
    code_sha = write_zip(args.code_zip, blobs, f"{ROOT_NAME}/")
    view = {}
    for fold in FOLDS:
        folder = Path(args.root) / VIEW / fold / "view"
        for name in ["artifact.json", *json.loads((folder / "artifact.json").read_text(encoding="utf-8"))["files"]]:
            view[f"{VIEW}/{fold}/view/{name}"] = (folder / name).read_bytes()
    view_sha = write_zip(args.view_zip, view)
    print(json.dumps({"code_zip": args.code_zip, "code_sha256": code_sha, "view_zip": args.view_zip,
                      "view_sha256": view_sha, "base_commit": commit, "dirty": bool(changed), "files": len(files)}))


if __name__ == "__main__":
    main()
