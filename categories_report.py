import json
from pathlib import Path

MIN_PAGES_FOR_PRINT = 50

raw = Path("raw")
log = raw / "api-log.jsonl"
events = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()] if log.exists() else []

walked = []                      # categories run before, in order, de-duplicated
for e in events:
    if e.get("event") == "category_walk" and e["category"] not in walked:
        walked.append(e["category"])

responded = set()                # titles Gemini returned an entry for
for e in events:
    if e.get("event") == "batch_done":
        responded.update(e.get("titles_with_response", []))

cached = {}                      # category -> page list (walks since the category cache was added)
for f in (raw / "categories").glob("*.json"):
    d = json.loads(f.read_text(encoding="utf-8"))
    cached[d["category"]] = d["pages"]

no_gemini, no_pages_list = [], []
for cat in walked:
    if cat not in cached:
        no_pages_list.append(cat)
    elif not any(p in responded for p in cached[cat]):
        n_pages = len(cached[cat])
        if n_pages >= MIN_PAGES_FOR_PRINT:
            no_gemini.append((cat, n_pages))

print(f"Categories run before: {len(walked)}")
print(f"Categories with no page that Gemini responded to: {len(no_gemini)}")
for cat, n in no_gemini:
    print(f"  {cat}  ({n} pages)")
# if no_pages_list:
#     print(f"\nRun before the category cache existed, so the page list is unknown: {len(no_pages_list)}")
#     for cat in no_pages_list:
#         print(f"  {cat}")