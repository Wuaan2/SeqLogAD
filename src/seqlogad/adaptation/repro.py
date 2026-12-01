"""REPRO-CS-001 (P4.6): trace every evaluation artifact to its inputs and code revision, and compare a rerun.

`manifest` re-hashes every artifact under <root>/data/processed (memory, adaptation, evaluation) and resolves each
sha256 it records to a file on disk, a git blob of the repository (as committed with LF, or in the CRLF form a Windows
working copy had) or a receipt in a committed file; whatever stays unresolved is listed. It also verifies the raw
HDFS and BGL bytes against their manifests and records the library versions and the hardware.
`scratch` builds a rerun root whose inputs are directory junctions to the frozen root, so a rerun writes only the
stages it rebuilds. `compare` checks those stages file by file against the frozen root. No label is opened.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
from importlib import metadata
from pathlib import Path

from seqlogad.common.checksum import sha256_file

PROCESSED = Path("data/processed")
MANIFESTS = ("artifact.json", "memory.json", "component.json")
SHA = re.compile(r"[0-9a-f]{64}")
STAGES = ("memory", "adaptation", "evaluation")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def artifacts(root):
    """Every manifest under data/processed, with each file it lists re-hashed."""
    out = {}
    for path in sorted((Path(root) / PROCESSED).rglob("*.json")):
        if path.name not in MANIFESTS:
            continue
        manifest = json.loads(path.read_text(encoding="utf-8"))
        listed = ({f"{k}/component.json": v for k, v in manifest["components"].items()} if path.name == "memory.json"
                  else manifest.get("files", {}))
        changed = [n for n, digest in listed.items() if sha256_file(path.parent / n) != digest]
        out[path.relative_to(root).as_posix()] = {"sha256": sha256_file(path), "files": len(listed),
                                                  "changed": changed, "manifest": manifest}
    return out


def references(manifest, prefix=""):
    """(key path, sha256) of every digest a manifest records, except its own file list."""
    found = []
    items = manifest.items() if isinstance(manifest, dict) else enumerate(manifest)
    for key, value in items:
        if key in ("files", "components") and not prefix:
            continue
        where = f"{prefix}{key}"
        if isinstance(value, str) and SHA.fullmatch(value):
            found.append((where, value))
        elif isinstance(value, (dict, list)):
            found += references(value, where + ".")
    return found


def disk_index(root, extra_roots):
    """sha256 -> path of every file under data/processed, data/manifests and the extra roots (folders or files)."""
    index = {}
    for base in [Path(root) / PROCESSED, Path(root) / "data/manifests", *map(Path, extra_roots)]:
        for path in [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file()):
            index.setdefault(sha256_file(path), path.as_posix())
    return index


def git_index(repo):
    """sha256 -> (path, first commit, form) of every blob version in the history, as LF and as CRLF."""
    log = subprocess.run(["git", "log", "--all", "--reverse", "--format=C %h", "--raw", "--no-abbrev", "--no-renames"],
                         cwd=repo, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    first, commit = {}, None
    for line in log.splitlines():
        if line.startswith("C "):
            commit = line[2:]
        elif line.startswith(":"):
            meta, path = line.split("\t", 1)
            blob = meta.split()[3]
            if set(blob) != {"0"}:
                first.setdefault(blob, (path, commit))
    blobs = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, input="\n".join(first).encode() + b"\n",
                           capture_output=True, check=True).stdout
    index, pos = {}, 0
    for blob in first:
        header_end = blobs.index(b"\n", pos)
        size = int(blobs[pos:header_end].split()[2])
        data = blobs[header_end + 1:header_end + 1 + size]
        pos = header_end + 2 + size
        path, commit = first[blob]
        index.setdefault(_sha(data), (path, commit, "LF"))
        if b"\n" in data and b"\0" not in data:
            index.setdefault(_sha(data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")), (path, commit, "CRLF"))
    return index


def receipt_index(repo, root, extra_roots):
    """sha256 -> text files that record it: committed ones (run registries, reports) and the external receipts."""
    files = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, check=True).stdout.decode().split("\0")
    paths = [Path(repo) / n for n in filter(None, files) if Path(n).suffix in (".yaml", ".yml", ".json", ".md", ".csv", ".txt")]
    paths += [p for base in map(Path, extra_roots) for p in sorted(base.rglob("*.receipt.json"))]
    index = {}
    for path in paths:
        for digest in set(SHA.findall(path.read_text(encoding="utf-8", errors="ignore"))):
            index.setdefault(digest, []).append(path.relative_to(repo).as_posix() if path.is_relative_to(repo)
                                                else path.relative_to(root).as_posix() if path.is_relative_to(root)
                                                else path.as_posix())
    return index


def environment(repo):
    """Installed versions against requirements.lock, and the host this audit ran on."""
    pins = dict(line.split("==") for line in (Path(repo) / "requirements.lock").read_text(encoding="utf-8").split()
                if "==" in line)
    installed = {}
    for name in sorted(pins):
        try:
            installed[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed[name] = None
    host = {"platform": platform.platform(), "python": platform.python_version(), "cpu_count": os.cpu_count(),
            "processor": platform.processor()}
    if os.name == "nt":  # shortcut: the CPU name is read on Windows only, the host of every local CPU timing
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            host["cpu_name"] = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return {"host": host, "lock_differences": {n: {"lock": pins[n], "installed": installed[n]}
                                               for n in pins if installed[n] != pins[n]},
            "installed": dict(sorted((d.metadata["Name"], d.version) for d in metadata.distributions()))}


def datasets(root, repo):
    """The raw HDFS and BGL bytes against the dataset manifests (P1.2)."""
    from seqlogad.ingestion.dataset_config import load_dataset_config, resolve_repository_path
    from seqlogad.ingestion.dataset_manifest import verify_dataset_manifest

    out = {}
    for name in ("hdfs", "bgl"):
        config = load_dataset_config(name, config_dir=Path(repo) / "configs/datasets")
        manifest = resolve_repository_path(Path(root), config.manifest_path)
        committed = Path(repo) / config.manifest_path
        result = verify_dataset_manifest(config, project_root=Path(root), manifest_path=manifest)
        lf = [p.read_bytes().replace(b"\r\n", b"\n") for p in (manifest, committed)]
        out[config.dataset_id] = {"valid": result.valid, "fingerprint": result.expected_fingerprint,
                                  "manifest_sha256": sha256_file(manifest),
                                  "byte_identical_to_committed": sha256_file(manifest) == sha256_file(committed),
                                  "identical_to_committed_after_crlf_to_lf": lf[0] == lf[1]}
    return out


def build_manifest(root, repo, extra_roots):
    found = artifacts(root)
    disk, blobs, receipts = disk_index(root, extra_roots), git_index(repo), receipt_index(repo, root, extra_roots)

    def resolve(digest):
        if digest in disk:
            return {"kind": "FILE", "where": Path(disk[digest]).relative_to(root).as_posix()
                    if Path(disk[digest]).is_relative_to(root) else disk[digest]}
        if digest in blobs:
            path, commit, form = blobs[digest]
            return {"kind": "GIT_BLOB", "where": path, "first_commit": commit, "form": form}
        if digest in receipts:
            return {"kind": "RECORDED", "where": sorted(receipts[digest])}
        return {"kind": "UNRESOLVED"}

    rows, unresolved = [], []
    for path, item in found.items():
        refs = {key: dict(resolve(digest), sha256=digest) for key, digest in references(item["manifest"])}
        unresolved += [{"artifact": path, "key": k, "sha256": v["sha256"]} for k, v in refs.items()
                       if v["kind"] == "UNRESOLVED"]
        rows.append({"artifact": path, "sha256": item["sha256"], "files_rehashed": item["files"],
                     "files_changed": item["changed"], "recorded_in": sorted(receipts.get(item["sha256"], [])),
                     "references": refs})
    results = [r for r in rows if r["artifact"].startswith("data/processed/evaluation") and "/metrics/" in r["artifact"]]
    recorded = disk.keys() | blobs.keys() | {d for item in found.values() for _, d in references(item["manifest"])}
    registries = {p.relative_to(repo).as_posix(): sorted(set(SHA.findall(p.read_text(encoding="utf-8"))) - recorded)
                  for p in sorted(Path(repo).glob("configs/protocols/p4.*-run-v1.yaml"))}
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True).stdout
    return {"artifact_id": "REPRO-CS-001", "code": {"head": head, "uncommitted_paths": dirty.splitlines()},
            "artifacts": rows, "unresolved": unresolved,
            "metrics_not_recorded_in_a_committed_file": [r["artifact"] for r in results if not r["recorded_in"]],
            "files_changed_after_write": [r["artifact"] for r in rows if r["files_changed"]],
            "registry_digests_not_on_disk": registries,
            "label_access_log": {"sha256": sha256_file(Path(root) / PROCESSED / "protocol/label-access-audit.jsonl"),
                                 "entries": [{k: e[k] for k in ("architecture_id", "scope")} for e in map(json.loads,
                                             (Path(root) / PROCESSED / "protocol/label-access-audit.jsonl")
                                             .read_text(encoding="utf-8").splitlines())]},
            "datasets": datasets(root, repo), "environment": environment(repo)}


def junction(target, link):
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def scratch(frozen, rerun, fold, rebuild):
    """A rerun root holding junctions to the fold's frozen memory, adaptation and evaluation stage folders, except
    the stages in `rebuild`, which the rerun writes itself."""
    frozen, rerun = Path(frozen), Path(rerun)
    if rerun.exists():
        raise FileExistsError(f"{rerun} exists; a rerun root is built once")
    linked = []
    for stage in STAGES:
        for folder in sorted((frozen / PROCESSED / stage).glob(f"*/{fold}")):
            leaves = sorted(p for p in folder.iterdir() if p.is_dir()) if stage == "evaluation" else [folder]
            for leaf in leaves:
                rel = leaf.relative_to(frozen).as_posix()
                if rel not in rebuild:
                    junction(leaf, rerun / rel)
                    linked.append(rel)
    missing = set(rebuild) - {p.relative_to(frozen).as_posix()
                              for p in (frozen / PROCESSED / "evaluation").glob(f"*/{fold}/*")}
    if missing:
        raise ValueError(f"not frozen stages: {sorted(missing)}")
    return linked


def compare(frozen, rerun, stages):
    """Each rebuilt stage against the frozen one: artifact.json bytes, every listed file, every manifest key."""
    rows = []
    for stage in stages:
        a, b = Path(frozen) / stage / "artifact.json", Path(rerun) / stage / "artifact.json"
        ma, mb = (json.loads(p.read_text(encoding="utf-8")) for p in (a, b))
        names = sorted(set(ma["files"]) | set(mb["files"]))
        rows.append({"stage": stage, "artifact_json_identical": sha256_file(a) == sha256_file(b),
                     "frozen_sha256": sha256_file(a), "rerun_sha256": sha256_file(b), "files": len(names),
                     "differing_files": [n for n in names if ma["files"].get(n) != mb["files"].get(n)],
                     "differing_manifest_keys": sorted(k for k in set(ma) | set(mb)
                                                       if k != "files" and ma.get(k) != mb.get(k))})
    return {"stages": rows, "all_identical": all(r["artifact_json_identical"] for r in rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--root", required=True)
    m.add_argument("--repo-root", required=True)
    m.add_argument("--extra-root", action="append", default=[], help="folders of external inputs, e.g. score receipts")
    m.add_argument("--out", required=True)
    for name in ("scratch", "compare"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--root", required=True, help="the frozen data root")
        cmd.add_argument("--rerun-root", required=True)
        cmd.add_argument("--stage", action="append", required=True, help="data/processed/evaluation/<ART>/<fold>/<stage>")
        if name == "scratch":
            cmd.add_argument("--fold", required=True)
    args = parser.parse_args()
    if args.command == "manifest":
        result = build_manifest(Path(args.root).resolve(), Path(args.repo_root).resolve(), args.extra_root)
        Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        result = {k: result[k] for k in ("code", "unresolved", "metrics_not_recorded_in_a_committed_file",
                                         "files_changed_after_write", "registry_digests_not_on_disk",
                                         "label_access_log", "datasets")}
    elif args.command == "scratch":
        result = {"linked": scratch(args.root, args.rerun_root, args.fold, args.stage)}
    else:
        result = compare(args.root, args.rerun_root, args.stage)
    print(json.dumps(result, indent=1, default=str), flush=True)


if __name__ == "__main__":
    main()
