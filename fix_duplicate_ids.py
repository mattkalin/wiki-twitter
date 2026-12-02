#!/usr/bin/env python3
"""
Give duplicate candidate IDs unique IDs in review/candidates.json.

Example: two copies of example-1 and one example-2
  -> one copy keeps example-1, the other becomes example-3 (next free number).

Only the "id" field changes. Fact text, source_sentence, status, category and
all other fields are left alone. facts.json is read (to avoid clashing with
existing IDs) but never written.

Which copy keeps the original ID:
  1. the single approved copy, if there is one (facts.json may point at it)
  2. otherwise the first copy in file order

Held, not changed:
  - a group with more than one approved copy
  - a group whose ID already exists in facts.json and has no single approved copy

Usage:
  python3 fix_duplicate_ids.py                      # dry run (default), changes nothing
  python3 fix_duplicate_ids.py --apply --confirm "RENAME DUPLICATE IDS"
"""
import argparse
import datetime as dt
import json
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

CONFIRM = "RENAME DUPLICATE IDS"
SUFFIX = re.compile(r"^(.*)-(\d+)$")


def load(path: Path):
    """Return (wrapper, key, items). wrapper is None for a plain list."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return None, None, data
    if isinstance(data, dict):
        key = next((k for k, v in data.items() if isinstance(v, list)), None)
        if key is None:
            sys.exit(f"{path}: dict has no list inside")
        return data, key, data[key]
    sys.exit(f"{path}: unexpected JSON shape")


def split_id(cid: str):
    m = SUFFIX.match(cid)
    return (m.group(1), int(m.group(2))) if m else (cid, 0)


def plan(cands, facts_ids):
    by_id = defaultdict(list)
    for i, c in enumerate(cands):
        by_id[c["id"]].append(i)

    used = set(by_id) | set(facts_ids)   # never create an ID that already exists
    next_n = {}

    def free_id(base):
        if base not in next_n:
            nums = [split_id(u)[1] for u in used if split_id(u)[0] == base]
            next_n[base] = max(nums, default=0) + 1
        while True:
            new = f"{base}-{next_n[base]}"
            next_n[base] += 1
            if new not in used:
                used.add(new)
                return new

    changes, holds = [], []
    for cid, idxs in by_id.items():
        if len(idxs) < 2:
            continue
        approved = [i for i in idxs if cands[i].get("status") == "approved"]
        if len(approved) > 1:
            holds.append((cid, len(idxs), "more than one approved copy"))
            continue
        if cid in facts_ids and len(approved) != 1:
            holds.append((cid, len(idxs), "ID exists in facts.json and no single approved copy"))
            continue
        keep = approved[0] if approved else idxs[0]
        base, _ = split_id(cid)
        for i in idxs:
            if i == keep:
                continue
            c = cands[i]
            changes.append({"index": i, "old_id": cid, "new_id": free_id(base),
                            "status": c.get("status"), "title": c.get("title"),
                            "fact": c.get("fact")})
    return changes, holds, len(by_id)


def validate(path: Path, expected_len: int, new_ids: set):
    data = json.loads(path.read_text(encoding="utf-8"))  # raises if invalid JSON
    cands = data[next(k for k, v in data.items() if isinstance(v, list))] if isinstance(data, dict) else data
    if len(cands) != expected_len:
        raise ValueError(f"entry count changed: {expected_len} -> {len(cands)}")
    ids = [c["id"] for c in cands]
    dups = [k for k, v in __import__("collections").Counter(ids).items() if v > 1]
    if dups:
        raise ValueError(f"duplicate IDs remain: {dups[:10]}")
    missing = new_ids - set(ids)
    if missing:
        raise ValueError(f"expected new IDs not found: {sorted(missing)[:10]}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--review", default="review/candidates.json")
    p.add_argument("--facts", nargs="*", default=["facts.json"],
                   help="facts files to check for ID clashes (read only)")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm", default="", help=f'must be exactly "{CONFIRM}" with --apply')
    args = p.parse_args()

    path = Path(args.review)
    wrapper, key, cands = load(path)

    facts_ids = set()
    for f in args.facts:
        if Path(f).exists():
            _, _, items = load(Path(f))
            facts_ids |= {x["id"] for x in items}

    changes, holds, unique_before = plan(cands, facts_ids)

    print(f"Entries: {len(cands)}   unique IDs before: {unique_before}   "
          f"IDs to change: {len(changes)}   held groups: {len(holds)}")
    for ch in changes:
        print(f"  {ch['old_id']} -> {ch['new_id']}   [{ch['status']}] {(ch['title'] or '')[:50]}")
    for cid, n, why in holds:
        print(f"  HOLD {cid} ({n} copies): {why}")

    if not args.apply:
        print("\nDry run only. Nothing written. To apply:")
        print(f'  python3 fix_duplicate_ids.py --apply --confirm "{CONFIRM}"')
        return
    if args.confirm != CONFIRM:
        sys.exit(f'Refusing to apply without --confirm "{CONFIRM}".')
    if not changes:
        print("Nothing to change.")
        return

    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = Path("backups") / f"rename-ids-{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup_dir / path.name)

    for ch in changes:
        cands[ch["index"]]["id"] = ch["new_id"]
    payload = wrapper if wrapper is not None else cands
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)

    try:
        validate(path, len(cands), {ch["new_id"] for ch in changes})
    except Exception as exc:
        shutil.copy2(backup_dir / path.name, path)
        sys.exit(f"Validation failed, restored from {backup_dir}: {exc}")

    log = Path("review") / f"id-rename-log-{ts}.json"
    log.write_text(json.dumps([{k: v for k, v in ch.items() if k != "index"} for ch in changes],
                              ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nApplied {len(changes)} renames. Backup: {backup_dir}  Log: {log}")
    print("Old IDs on renamed copies no longer exist. Re-check any approve/reject you planned by ID.")


if __name__ == "__main__":
    main()
