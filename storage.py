"""Read and write the review and processing files: candidates.json, facts.json
and processed.json. Pure file access, no network. Writes go through a temp file and a
rename, so an interrupted write leaves the old file intact.
Moved out of generate_rewrites.py in step 5 of the refactor. The formats are unchanged.
"""
import json
from pathlib import Path


def write_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_candidates(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def load_processed(path: Path) -> set:
    return set(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else set()


def known_titles(raw_dir: Path, review: Path, facts: Path) -> set:
    """Every title already handled: published in facts.json, a candidate in any status
    (pending, approved, rejected), or processed by an earlier run, including titles
    that produced no facts."""
    known = load_processed(raw_dir / "processed.json")
    known |= {c["title"] for c in load_candidates(review)}
    if facts.exists():
        known |= {f["title"] for f in json.loads(facts.read_text(encoding="utf-8"))
                  if "title" in f}
    return known
