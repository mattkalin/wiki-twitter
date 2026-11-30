#!/usr/bin/env python3
"""Apply review decisions to candidates.json.

1. Drop rejected facts and health-claim facts. Each is appended to dropped.json.
2. For US-city facts, add the state postal code after the city name, e.g.
   "Chula Vista" -> "Chula Vista, CA". Skips AP-exempt big cities and facts
   that already name the state. Ambiguous spots are listed for manual review.

Dry run by default. Standard library only.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

DROP_IDS = {
    "pope-clement-xiv-2": "rejected",
    "milwaukee-1": "rejected",
    "port-st-lucie-florida-2": "rejected",
    "asimina-parviflora-1": "health claim",
    "asimina-parviflora-2": "health claim",
    "allium-chinense-2": "health claim",
    "fort-wayne-indiana-2": "rejected (city review)",
    "buffalo-new-york-1": "rejected (city review)",
    "peoria-arizona-1": "rejected (city review)",
    "garcinia-pseudoguttifera-1": "health claim",
}

# Fact text replacements, applied before the state edits.
FACT_EDITS = {
    "sunflower-seed-1": "Baseball players commonly chew sunflower seeds as an alternative to chewing tobacco.",
}

# Substring replacements (old, new) applied to a fact's text. Each old string must
# occur exactly once in the fact, or that replacement is reported and skipped.
FACT_REPLACE = {
    "long-beach-california-1": [("The Pike was", "The Pike in Long Beach, CA was")],
    "oakland-california-1": [("Oakland's Lake Merritt", "Oakland, CA's Lake Merritt")],
    "henderson-nevada-1": [("Basic High School features", "Basic High School in Henderson, NV features")],
    "anaheim-california-1": [("Anaheim's name", "Anaheim, CA's name")],
    "laredo-texas-2": [("Laredo's Hispanic", "Laredo, TX's Hispanic")],
    "irving-texas-1": [("Irving's 75038", "Irving, TX's 75038")],
    "fontana-california-1": [("The name fontana is", "Fontana, CA's name is")],
    "modesto-california-1": [("Modesto's motto", "Modesto, CA's motto")],
    "yonkers-new-york-1": [("known locally as Jonkheer", "known locally in Yonkers, NY as Jonkheer")],
    "amarillo-texas-3": [("Amarillo's original site", "Amarillo, TX's original site")],
    "peoria-arizona-2": [("Peoria's small train depot", "Peoria, AZ's small train depot")],
    "san-jose-california-1": [("the San Jose City Council", "the San Jose, CA City Council")],
    "columbus-ohio-1": [("Columbus City Hall", "Columbus, OH City Hall")],
    "san-bernardino-california-1": [("Near San Bernardino on", "Near San Bernardino, CA on")],
    "baton-rouge-louisiana-1": [('("the red stick") is the translation', '("the red stick") of Baton Rouge, LA is the translation')],
    "grand-prairie-texas-1": [("on the west side of the river for a broken-down wagon", "on the west side of the river near Grand Prairie, TX for a broken-down wagon")],
}

# AP-style cities that don't need a state after the name.
EXEMPT = {
    "Atlanta", "Baltimore", "Boston", "Chicago", "Cincinnati", "Cleveland",
    "Dallas", "Denver", "Detroit", "Honolulu", "Houston", "Indianapolis",
    "Kansas City", "Las Vegas", "Los Angeles", "Miami", "Milwaukee",
    "Minneapolis", "New Orleans", "New York", "New York City", "Oklahoma City",
    "Philadelphia", "Phoenix", "Pittsburgh", "St. Louis", "Salt Lake City",
    "San Antonio", "San Diego", "San Francisco", "Seattle", "Washington",
}

STATE_POSTAL = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE",
    "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
    "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS",
    "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
    "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY",
    "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK",
    "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC",
    "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT",
    "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
    "Wisconsin": "WI", "Wyoming": "WY",
}


def insert_state(fact, city, state, postal):
    """Return (new_fact, None) on success, or (fact, reason) if skipped."""
    if state in fact or f", {postal}" in fact:
        return fact, "already names state"
    i = fact.find(city)
    if i < 0:
        return fact, "city name not found in fact"
    end = i + len(city)
    before = fact[i - 1] if i > 0 else " "
    after = fact[end] if end < len(fact) else " "
    if before in '"“‘\'' or after in "'’\"”":
        return fact, "city name is in quotes or possessive; check by hand"
    # Part of a longer proper name? e.g. "Christopher Columbus", "Corpus Christi Bay",
    # "Sacramento Valley", "Amarillo Helium plant".
    prev = re.search(r"(\S+)\s+$", fact[:i])
    if prev and prev.group(1)[0].isupper() and prev.group(1)[-1].isalpha() and i > 0 and fact[i-1].isspace():
        return fact, "preceded by a capitalized word; part of a larger name? check by hand"
    nxt = re.match(r"\s+(\S+)", fact[end:])
    if nxt and nxt.group(1)[0].isupper() and nxt.group(1)[0].isalpha():
        return fact, "followed by a capitalized word; part of a larger name? check by hand"
    return fact[:end] + f", {postal}" + fact[end:], None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply review decisions to candidates.json.")
    ap.add_argument("--candidates", required=True, type=Path)
    ap.add_argument("--flags", required=True, type=Path, help="review/candidate_flags.json")
    ap.add_argument("--dropped", required=True, type=Path, help="review/dropped.json")
    ap.add_argument("--write", action="store_true", help="apply changes (default is dry run)")
    args = ap.parse_args(argv)

    facts = json.loads(args.candidates.read_text(encoding="utf-8"))
    ids = [f["id"] for f in facts]
    if len(set(ids)) != len(ids):
        print("ERROR: candidates.json has duplicate ids", file=sys.stderr)
        return 1
    missing = [i for i in DROP_IDS if i not in set(ids)]
    if missing:
        print("ERROR: ids not in candidates.json (nothing changed):", file=sys.stderr)
        for i in missing:
            print(f"  {i}", file=sys.stderr)
        return 1

    flag_reasons = {x["id"]: x["reason"] for x in json.loads(args.flags.read_text(encoding="utf-8"))}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    drops = [f for f in facts if f["id"] in DROP_IDS]
    kept = [f for f in facts if f["id"] not in DROP_IDS]

    fact_edits = []
    for f in kept:
        if f["id"] in FACT_EDITS and f["fact"] != FACT_EDITS[f["id"]]:
            fact_edits.append((f["id"], f["fact"], FACT_EDITS[f["id"]]))
            f["fact"] = FACT_EDITS[f["id"]]

    replace_log, replace_errors = [], []
    for f in kept:
        for old, new in FACT_REPLACE.get(f["id"], []):
            n = f["fact"].count(old)
            if n != 1:
                replace_errors.append((f["id"], old, n))
                continue
            replace_log.append((f["id"], old, new))
            f["fact"] = f["fact"].replace(old, new, 1)

    edits, manual = [], []
    for f in kept:
        if f.get("category") != "us-cities" or ", " not in f.get("title", ""):
            continue
        city, state = f["title"].rsplit(", ", 1)
        if city in EXEMPT or state not in STATE_POSTAL:
            continue
        new_fact, skip = insert_state(f["fact"], city, state, STATE_POSTAL[state])
        if skip:
            if skip != "already names state":
                manual.append((f["id"], skip, f["fact"]))
            continue
        edits.append((f["id"], f["fact"], new_fact))
        f["fact"] = new_fact

    print(f"Facts before: {len(facts)}   after: {len(kept)}   dropped: {len(drops)}")
    print("\nDROP:")
    for f in drops:
        print(f"  {f['id']}  [{DROP_IDS[f['id']]}] {flag_reasons.get(f['id'], '')}")
    print(f"\nFACT TEXT EDITED ({len(fact_edits)}):")
    for fid, old, new in fact_edits:
        print(f"  {fid}: {new}")
    print(f"\nCITY NAME ADDED BY HAND ({len(replace_log)}):")
    for fid, old, new in replace_log:
        print(f"  {fid}: {new[:100]}")
    if replace_errors:
        print(f"\nCITY NAME REPLACEMENTS SKIPPED ({len(replace_errors)}), text not found exactly once:")
        for fid, old, n in replace_errors:
            print(f"  {fid}: '{old}' matched {n} times")
    print(f"\nSTATE ADDED ({len(edits)}):")
    for fid, old, new in edits:
        print(f"  {fid}: ...{new[:110]}")
    if manual:
        print(f"\nNEEDS MANUAL CHECK ({len(manual)}), left unchanged:")
        for fid, why, text in manual:
            print(f"  {fid}: {why}")

    if not args.write:
        print("\nDRY RUN: nothing changed. Re-run with --write to apply.")
        return 0

    new_records = [
        {
            "id": f["id"],
            "title": f.get("title", ""),
            "fact": f.get("fact", ""),
            "reason": ": ".join(p for p in (DROP_IDS[f["id"]], flag_reasons.get(f["id"], "")) if p),
            "dropped_at": now,
        }
        for f in drops
    ]
    existing = []
    if args.dropped.exists():
        existing = json.loads(args.dropped.read_text(encoding="utf-8"))
        if not isinstance(existing, list):
            print(f"ERROR: {args.dropped} is not a JSON array", file=sys.stderr)
            return 1
    kept_text = json.dumps(kept, indent=2, ensure_ascii=False) + "\n"
    dropped_text = json.dumps(existing + new_records, indent=2, ensure_ascii=False) + "\n"
    if json.loads(kept_text) != kept:
        print("ERROR: candidate output did not round-trip; nothing changed.", file=sys.stderr)
        return 1
    json.loads(dropped_text)

    backup = args.candidates.with_name(args.candidates.name + ".bak")
    import shutil
    shutil.copy2(args.candidates, backup)
    args.dropped.parent.mkdir(parents=True, exist_ok=True)
    args.dropped.write_text(dropped_text, encoding="utf-8")
    args.candidates.write_text(kept_text, encoding="utf-8")

    on_disk = json.loads(args.candidates.read_text(encoding="utf-8"))
    if len(on_disk) != len(kept):
        print("ERROR: candidates.json count mismatch on disk; restore from backup.", file=sys.stderr)
        return 1
    print(f"\nWROTE. Backup: {backup}")
    print(f"candidates.json: {len(facts)} -> {len(on_disk)}; {len(edits)} fact(s) edited; valid JSON.")
    print(f"Appended {len(new_records)} record(s) to {args.dropped}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
