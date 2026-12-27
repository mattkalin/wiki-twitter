#!/usr/bin/env python3
"""
Build one zip snapshot of the wiki-twitter repo for uploading to a chat session.

Packs: top-level *.py, *.md, requirements.txt, pyproject.toml, and everything under
fixtures/ and tests/ (the repo has no tests/ folder today; the tree is harmless if absent). Never packs data or secrets: raw/, review/, facts.json,
candidates.json, .git/, __pycache__/, key files, or .env files.

Before writing, it scans every packed file for Gemini-style API keys and key
blocks. If it finds one, it stops and names the file and line (never the value).

The zip contains MANIFEST.txt listing every packed file with its size and SHA-256,
the git commit (if the repo is a git checkout), and anything expected but missing.

Usage:
  python3 make_snapshot.py                       # from the repo root
  python3 make_snapshot.py --repo ~/wiki-twitter --out snapshot.zip
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

INCLUDE_TOP = ["*.py", "*.md", "requirements.txt", "pyproject.toml"]
INCLUDE_TREES = ["fixtures", "tests"]
EXCLUDE_DIRS = {"raw", "review", ".git", "__pycache__", ".venv", "venv", ".mypy_cache",
                ".ruff_cache", ".pytest_cache"}
EXCLUDE_FILES = {"facts.json", "candidates.json"}
EXCLUDE_PATTERNS = ["*.key", "*.pem", ".env", ".env.*", "*.tmp", "*.pyc", "*.log"]
# Files the snapshot is expected to hold. A missing one is reported in the manifest.
EXPECTED = [
    # Entry points and pipeline
    "generate_rewrites.py", "cli.py", "commands.py",
    # Core modules
    "gemini.py", "parse_response.py", "categories.py", "category_sources.py", "list_sources.py", "list_parse.py",
    "storage.py", "review.py", "verify.py", "wiki_client.py", "wiki_selection.py", "notify.py",
    # Tests
    "test_generate_rewrites.py", "test_config.py", "test_characterization.py",
    "test_category_cache.py", "test_verify.py", "test_list_parse.py", "test_storage.py",
    "test_review.py", "test_gemini.py", "test_raw_response_names.py", "test_run_id.py",
    # Docs and fixtures
    "COMMANDS.md", "README.md", "LIST_PARSING.md", "fixtures/lists",
]
# Things that look like a secret. Each is (name, regex).
SECRET_PATTERNS = [
    ("Gemini/Google API key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("GEMINI_API_KEY assigned a value",
     re.compile(r"GEMINI_API_KEY\s*[=:]\s*[\"']?[A-Za-z0-9_\-]{20,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]
MAX_FILE_BYTES = 2_000_000  # warn above this; the snapshot is for code and small fixtures


def excluded(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    if rel.name in EXCLUDE_FILES:
        return True
    return any(fnmatch.fnmatch(rel.name, pat) for pat in EXCLUDE_PATTERNS)


def collect(repo: Path):
    """Relative paths to pack, sorted."""
    found = set()
    for pat in INCLUDE_TOP:
        for p in repo.glob(pat):
            if p.is_file():
                found.add(p.relative_to(repo))
    for tree in INCLUDE_TREES:
        base = repo / tree
        if base.is_dir():
            for p in base.rglob("*"):
                if p.is_file():
                    found.add(p.relative_to(repo))
    return sorted(rel for rel in found if not excluded(rel))


def scan_secrets(repo: Path, files):
    """Return a list of (file, line number, pattern name). Never returns the matched text."""
    hits = []
    for rel in files:
        try:
            text = (repo / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary: not a text secret; the file list is still reviewed in the manifest
        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, pat in SECRET_PATTERNS:
                if pat.search(line):
                    hits.append((str(rel), lineno, name))
    return hits


def git_commit(repo: Path):
    try:
        out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0:
            dirty = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                                   capture_output=True, text=True, timeout=10).stdout.strip()
            return out.stdout.strip() + (" (uncommitted changes present)" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return "not a git checkout"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def missing_expected(repo: Path):
    out = []
    for name in EXPECTED:
        path = repo / name
        if name.endswith("/lists") or name == "fixtures/lists":
            if not (path.is_dir() and any(path.glob("*.wikitext"))):
                out.append(name + " (no .wikitext files)")
        elif not path.exists():
            out.append(name)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="repo root (default: current folder)")
    ap.add_argument("--out", default="wiki-twitter-snapshot.zip", help="zip file to write")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        sys.exit(f"Not a folder: {repo}")
    files = collect(repo)
    if not files:
        sys.exit(f"Nothing to pack in {repo}. Check --repo.")

    hits = scan_secrets(repo, files)
    if hits:
        print("STOPPED: possible secret found. Nothing was written.", file=sys.stderr)
        for f, line, name in hits:
            print(f"  {f}, line {line}: {name}", file=sys.stderr)
        print("Remove the secret from the file, or move it out of the repo, then rerun.",
              file=sys.stderr)
        return 1

    big = [(str(f), (repo / f).stat().st_size) for f in files
           if (repo / f).stat().st_size > MAX_FILE_BYTES]
    missing = missing_expected(repo)
    commit = git_commit(repo)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    lines = ["wiki-twitter snapshot", f"created: {stamp}", f"repo: {repo.name}",
             f"git: {commit}", "", f"files packed: {len(files)}", "",
             f"{'size':>9}  {'sha256 (first 12)':<17}  path"]
    for rel in files:
        p = repo / rel
        lines.append(f"{p.stat().st_size:>9}  {sha256(p)[:12]:<17}  {rel.as_posix()}")
    lines += ["", "missing (expected but not in this repo):"]
    lines += [f"  {m}" for m in missing] or ["  none"]
    if big:
        lines += ["", "large files (over 2 MB):"] + [f"  {f} ({s:,} bytes)" for f, s in big]
    lines += ["", "not packed by design: raw/, review/, facts.json, candidates.json, .git/, "
              "key and .env files"]
    manifest = "\n".join(lines) + "\n"

    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("MANIFEST.txt", manifest)
        for rel in files:
            zf.write(repo / rel, arcname=rel.as_posix())

    print(f"Wrote {out} ({len(files)} files).")
    if missing:
        print("WARNING: expected files missing from this snapshot (see MANIFEST.txt inside the zip):",
              file=sys.stderr)
        for m in missing:
            print(f"  {m}", file=sys.stderr)
        print("If a file was renamed or removed on purpose, update EXPECTED in make_snapshot.py.",
              file=sys.stderr)
        return 2  # the zip is written, but a nonzero exit stops anyone treating it as complete
    return 0


if __name__ == "__main__":
    sys.exit(main())
