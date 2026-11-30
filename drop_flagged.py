#!/usr/bin/env python3
"""Remove facts flagged with // comments in facts_annotated.json from facts.json.

Dry run (default, changes nothing):
    python3 drop_flagged.py --annotated facts_annotated.json --facts facts.json

Apply:
    python3 drop_flagged.py --annotated facts_annotated.json --facts facts.json --write

Standard library only.
"""

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


class ParseError(Exception):
    pass


# ---------- parsing facts_annotated.json ----------

def split_comments(text):
    """Remove lines whose stripped text starts with '//'.

    Only whole-line comments are removed, so '//' inside URLs is untouched.
    Returns (cleaned_text, comments) where comments is a list of
    (offset_in_cleaned_text, stripped_line).
    """
    kept, comments, offset = [], [], 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("//"):
            comments.append((offset, stripped))
        else:
            kept.append(line)
            offset += len(line)
    return "".join(kept), comments


def reason_from(stripped):
    """'// comment: inappropriate' -> 'inappropriate'. The rest is kept as written."""
    body = stripped[2:].strip()
    if body.lower().startswith("comment:"):
        body = body[len("comment:"):].strip()
    return body


def _reject_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            if key == "id":
                raise ParseError("object has two 'id' values")
            raise ParseError(f"duplicate key {key!r}")
        out[key] = value
    return out


def top_level_object_spans(text):
    """(start, end) offsets of each object directly inside the top-level array."""
    spans, depth, in_str, esc, start = [], 0, False, False, None
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if ch == "{" and depth == 2:
                start = i
        elif ch in "]}":
            if ch == "}" and depth == 2:
                spans.append((start, i + 1))
            depth -= 1
    return spans


def parse_annotated(path):
    """Return {id: {"title", "fact", "reasons": [...]}} for every flagged fact."""
    text = Path(path).read_text(encoding="utf-8")
    cleaned, comments = split_comments(text)

    try:
        json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ParseError(f"not valid JSON after removing // lines: {e}")
    if not cleaned.lstrip().startswith("["):
        raise ParseError("top level must be a JSON array")

    objects = []  # (start, end, parsed_object)
    for n, (s, e) in enumerate(top_level_object_spans(cleaned), 1):
        try:
            obj = json.loads(cleaned[s:e], object_pairs_hook=_reject_duplicate_keys)
        except ParseError as err:
            raise ParseError(f"fact object #{n}: {err}")
        if "id" not in obj:
            raise ParseError(f"fact object #{n} has no 'id'")
        if not isinstance(obj["id"], str) or not obj["id"]:
            raise ParseError(f"fact object #{n}: 'id' must be a non-empty string")
        objects.append((s, e, obj))

    seen = set()
    for _, _, obj in objects:
        if obj["id"] in seen:
            raise ParseError(f"id {obj['id']!r} appears in more than one fact object")
        seen.add(obj["id"])

    flagged = {}
    for off, stripped in comments:
        owners = [o for o in objects if o[0] < off < o[1]]
        if len(owners) != 1:
            raise ParseError(f"comment {stripped!r} is not inside a fact object")
        obj = owners[0][2]
        entry = flagged.setdefault(obj["id"], {
            "title": obj.get("title", ""),
            "fact": obj.get("fact", ""),
            "reasons": [],
        })
        entry["reasons"].append(reason_from(stripped))
    return flagged


# ---------- facts.json ----------

def load_facts(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ParseError("facts.json top level must be a JSON array")
    seen = set()
    for i, f in enumerate(data):
        if not isinstance(f, dict) or not isinstance(f.get("id"), str):
            raise ParseError(f"facts.json entry #{i} has no string 'id'")
        if f["id"] in seen:
            raise ParseError(f"facts.json has duplicate id {f['id']!r}")
        seen.add(f["id"])
    return data


def _atomic_write(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------- main ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Drop flagged facts from facts.json.")
    ap.add_argument("--annotated", required=True, type=Path, help="facts_annotated.json with // comments")
    ap.add_argument("--facts", required=True, type=Path, help="clean facts.json")
    ap.add_argument("--write", action="store_true", help="apply changes (default is a dry run)")
    args = ap.parse_args(argv)

    try:
        flagged = parse_annotated(args.annotated)
        facts = load_facts(args.facts)
    except (ParseError, json.JSONDecodeError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    by_id = {f["id"]: f for f in facts}
    missing = [fid for fid in flagged if fid not in by_id]
    if missing:
        print("ERROR: flagged ids not found in facts.json. Nothing changed:", file=sys.stderr)
        for fid in missing:
            print(f"  {fid}", file=sys.stderr)
        return 1

    blank = [fid for fid, info in flagged.items() if any(r == "" for r in info["reasons"])]

    drop_ids = set(flagged)
    print(f"Flagged in annotated file: {len(flagged)}")
    print(f"Facts in facts.json BEFORE: {len(facts)}")
    print(f"Facts AFTER (planned):      {len(facts) - len(drop_ids)}")
    print()
    for f in facts:
        if f["id"] in drop_ids:
            reasons = flagged[f["id"]]["reasons"]
            shown = " | ".join(r or "(blank comment)" for r in reasons)
            print(f"  DROP {f['id']}  reason: {shown}")
    if blank:
        print("\nBlank comments found (no reason given):")
        for fid in blank:
            print(f"  {fid}")

    if not args.write:
        print("\nDRY RUN: nothing changed. Re-run with --write to apply.")
        return 0

    if blank:
        print("\nERROR: refusing to --write while blank comments exist. Fix or delete them first.", file=sys.stderr)
        return 1
    if not drop_ids:
        print("\nNothing flagged. Nothing changed.")
        return 0

    kept = [f for f in facts if f["id"] not in drop_ids]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new_records = [
        {
            "id": f["id"],
            "title": f.get("title", ""),
            "fact": f.get("fact", ""),
            "reason": " | ".join(flagged[f["id"]]["reasons"]),
            "dropped_at": now,
        }
        for f in facts if f["id"] in drop_ids
    ]

    kept_text = json.dumps(kept, indent=2, ensure_ascii=False) + "\n"

    review_dir = args.facts.parent / "review"
    dropped_path = review_dir / "dropped.json"
    existing = []
    if dropped_path.exists():
        existing = json.loads(dropped_path.read_text(encoding="utf-8"))
        if not isinstance(existing, list):
            print(f"ERROR: {dropped_path} is not a JSON array", file=sys.stderr)
            return 1
    dropped_text = json.dumps(existing + new_records, indent=2, ensure_ascii=False) + "\n"

    # Validate both outputs before touching any file.
    if json.loads(kept_text) != kept:
        print("ERROR: kept facts did not round-trip; nothing changed.", file=sys.stderr)
        return 1
    json.loads(dropped_text)

    backup = args.facts.with_name(args.facts.name + ".bak")
    shutil.copy2(args.facts, backup)
    review_dir.mkdir(exist_ok=True)
    _atomic_write(dropped_path, dropped_text)
    _atomic_write(args.facts, kept_text)

    on_disk = json.loads(args.facts.read_text(encoding="utf-8"))
    if len(on_disk) != len(kept):
        print("ERROR: facts.json on disk has an unexpected count. Restore from backup.", file=sys.stderr)
        return 1

    print(f"\nWROTE. Backup saved to: {backup}")
    print(f"Facts BEFORE: {len(facts)}   AFTER: {len(on_disk)}   removed: {len(facts) - len(on_disk)}")
    print(f"Appended {len(new_records)} record(s) to {dropped_path} (total {len(existing) + len(new_records)})")
    print("facts.json is valid JSON.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
