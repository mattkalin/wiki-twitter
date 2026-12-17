# wiki-twitter command reference

This covers the two scripts in the repo:

- `generate_rewrites.py`: Wikipedia text to Gemini to pending candidates, then review (`approve` / `reject`).
- `generate_facts.py`: Wikipedia first sentences straight into `facts.json`. No Gemini, no review step.

Entries were written from the code (argparse definitions and the functions they call). Commands that call Wikipedia or Gemini were not run to produce example output. See **Discrepancies** at the end for places where the code and the notes or help text disagree.

Paths such as `review/`, `raw/`, and `facts.json` are relative to the directory you run the command from. Run commands from the repo root.

**Setup**

- Gemini key: set `GEMINI_API_KEY`, or put the key in `~/.config/wiki-twitter/gemini-api-key.txt`. The env var wins if both exist.
- Wikipedia contact: pass `--contact`, or set `WIKI_CONTACT`. Set it once in your shell, for example `export WIKI_CONTACT=<your-email>`, and the examples below use `$WIKI_CONTACT`.

## Start here

The three commands used most often:

1. `python3 generate_rewrites.py generate --fact-category <fact-category> --limit <N>`: fetch articles and create pending candidates. Spends Gemini quota.
2. `python3 generate_rewrites.py list`: show pending candidates to review.
3. `python3 generate_rewrites.py approve <candidate-id> [<candidate-id> ...]`: move chosen candidates into `facts.json`.

---

## Generating facts

### generate (generate_rewrites.py)

**Purpose:** Fetch Wikipedia article text for a set of titles, ask Gemini for up to 3 facts per article, and save the results to `review/candidates.json` as `pending`. Nothing reaches `facts.json` until you approve it.

**Syntax:**

```
python3 generate_rewrites.py generate --fact-category <fact-category> [--limit N]
python3 generate_rewrites.py generate --titles <file>
python3 generate_rewrites.py generate --category "Category:<Name>" --fact-category <fact-category>
python3 generate_rewrites.py generate --pageviews-month YYYY-MM --fact-category <fact-category> --limit N
```

The three source flags (`--titles`, `--category`, `--pageviews-month`) are mutually exclusive. With no source flag, `--fact-category` alone reads every Wikipedia category listed for that fact category in `CATEGORY_SOURCES`.

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--titles FILE` | none | Lines of `Title<TAB>category`. A line with no tab uses `--fact-category`. |
| `--category NAME` | none | One Wikipedia category. `--subcategories` or `--depth` walk below it. |
| `--pageviews-month YYYY-MM` | none | Top-viewed articles for a completed month. Needs `--fact-category`. |
| `--fact-category KEY` | none | Fact category for every page in the run. Must be a key in `CATEGORY_SOURCES`. With `--category`, it only confirms the category that is looked up. |
| `--subcategories` | off | Also read subcategories. Unlimited depth unless `--depth` is given. |
| `--depth N` | 0, or all levels with `--subcategories` | Subcategory levels to walk. Giving it turns the walk on. |
| `--max-categories N` | 100 | Cap on categories walked in a fact-category run. `0` means no cap. The walk is breadth-first. |
| `--limit N` | 100 for `--titles`, `--category`, `--pageviews-month`; no limit for a fact-category run | Maximum number of articles to process. |
| `--model NAME` | `DEFAULT_MODEL` in code | Primary Gemini model. |
| `--fallback-model NAME` | `DEFAULT_FALLBACK_MODEL` in code | Tried once per batch if the primary fails (quota or 503). Pass `''` to turn it off. |
| `--batch-size N` | 100 (`DEFAULT_BATCH_SIZE`) | Articles per Gemini request. |
| `--delay S` | 1.0 | Seconds between Wikipedia requests. |
| `--llm-delay S` | 13.0 | Seconds between Gemini requests. The default keeps under the free tier's per-minute limit. |
| `--contact EMAIL` | `WIKI_CONTACT` | Contact for the Wikipedia User-Agent. Required. |
| `--review PATH` | `review/candidates.json` | Candidates file to read and append to. |
| `--raw-dir DIR` | `raw` | Cache and log directory. |
| `--refetch` | off | Ignore cached article and category files and fetch from Wikipedia again. |

**Reads and writes:**

- Reads: `raw/articles/` and `raw/categories/` (the cache, unless `--refetch`), `raw/processed.json` (titles already done), and `review/candidates.json`.
- Writes: `review/candidates.json` (after each batch), `raw/processed.json`, `raw/skips.jsonl`, `raw/rejections.jsonl`, `raw/api-log.jsonl`, and the cache files under `raw/`.
- Does not write `facts.json`.

**Network:** Wikipedia (MediaWiki API, and wikimedia.org for pageviews) and Gemini.

**Safety:**

- Spends Gemini quota. Each batch is one request, and a batch can take up to 3 attempts plus one fallback attempt. The code notes that each attempt can count against the daily quota.
- If the daily quota runs out, the run stops, saves progress, and exits with code 2. Rerun later to resume.
- Re-running is safe. Titles already processed, or already in candidates, are skipped.
- `--limit 5` still makes at least one Gemini request.
- Do not commit `review/candidates.json` or `raw/`.

**Example:**

```
python3 generate_rewrites.py generate --fact-category <fact-category> --limit 5 --contact $WIKI_CONTACT
```

---

### generate_facts.py

**Purpose:** Import the first sentence of each Wikipedia article straight into `facts.json`. No Gemini and no review step.

**Syntax:**

```
python3 generate_facts.py --contact $WIKI_CONTACT
python3 generate_facts.py --contact $WIKI_CONTACT --source <preset>
python3 generate_facts.py --contact $WIKI_CONTACT --month YYYY-MM
python3 generate_facts.py --contact $WIKI_CONTACT --source <preset> --replace
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--contact EMAIL` | `WIKI_CONTACT` | Contact for the User-Agent. Required. |
| `--source` | `pageviews` | `pageviews`, `category`, or a preset: `countries`, `us-states`, `us-presidents`, `english-monarchs`, `french-monarchs`, `spanish-monarchs`, `popes`, `roman-emperors`. |
| `--category NAME` | none | With `--source category`. Also overrides a preset's category. |
| `--month YYYY-MM` | last completed month | Pageviews only. Must be a completed month. |
| `--count N` | 100 | Pageviews only. Articles to keep after filtering out non-articles. |
| `--out PATH` | `facts.json` | Output file. |
| `--raw-dir DIR` | `raw` | Where raw API JSON is saved. |
| `--delay S` | 1.0 | Seconds between requests. |
| `--replace` | off | Overwrite the output file instead of appending. See Safety. |

**Reads and writes:**

- Reads: the output file (unless `--replace`).
- Writes: `facts.json` (atomically; appends, or replaces with `--replace`), plus `raw/pageviews-*.json`, `raw/categories/*.json` (one file per category, reused by later runs until `--refetch`), `raw/extracts-*.json`, and `raw/runs.jsonl`.

**Network:** Wikipedia only. No Gemini.

**Safety:**

- `--replace` overwrites `facts.json`. Any facts approved through `generate_rewrites.py approve` are deleted. Do not use it on a file that holds reviewed facts.
- Entries this script writes have no `category` field. See Discrepancies.
- Ids are skipped if they already exist, so a plain run only appends new entries.

**Example:**

```
python3 generate_facts.py --contact $WIKI_CONTACT --source popes
```

---

## Reviewing pending facts

### list

**Purpose:** Print candidates in `review/candidates.json` by status, or count them.

**Syntax:**

```
python3 generate_rewrites.py list [--status pending|approved|rejected] [--count]
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--status` | `pending` | Which status to show. |
| `--count` | off | Print only the total for that status. |
| `--review PATH` | `review/candidates.json` | Candidates file. |

**Reads and writes:** Reads `review/candidates.json`. Writes nothing.

**Network:** None.

**Safety:** Read-only.

**Example:**

```
python3 generate_rewrites.py list --status approved --count
```

---

### approve

**Purpose:** Mark chosen candidates `approved` and append them to `facts.json`.

**Syntax:**

```
python3 generate_rewrites.py approve <candidate-id> [<candidate-id> ...] [--max-per-category N] [--facts PATH]
python3 generate_rewrites.py approve <candidate-id> --fact "<replacement text>" [--allow-year] [--raw-dir DIR]
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `ids` | none | Candidate ids to approve. Unknown ids print an error and are skipped. |
| `--max-per-category N` | none | Stop approving a category once `facts.json` already has N facts in it. |
| `--facts PATH` | `facts.json` | Where approved facts are appended. Use a staging file to test. |
| `--review PATH` | `review/candidates.json` | Candidates file. Its statuses are updated. |
| `--all` | off | Approve every pending candidate, including flagged ones not yet reviewed. Use only when no flagged candidate is still pending. See Safety. |
| `--fact TEXT` | none | Approve ONE candidate with replacement wording. Needs exactly one id. The text is checked against the candidate's `source_sentence` and its cached article (see Behavior). The new text replaces `fact`; the old text is kept as `original_fact`. |
| `--allow-year` | off | With `--fact`: allow one `as of YEAR` qualifier that the source sentence lacks. The qualifier's year is not checked against the article. |
| `--raw-dir DIR` | `raw` | With `--fact`: where the article cache lives (`raw/articles/`). |

**Behavior:**

- A candidate that was rejected is refused.
- A candidate whose id is already in `facts.json` is skipped as a duplicate and marked approved.
- A candidate with a missing or unknown category is refused, with a message to regenerate it.
- `--fact` checks the new text before it is saved. It is refused if the candidate is already approved, if no cached article text is found under `raw/articles/` (the lookup also follows redirects by title), or if any check fails. The checks are:
  - `source_sentence` must appear verbatim in the cached article. Each part joined with ` ... ` is checked separately. This check does not depend on the new text.
  - The new text is 30 to 300 characters, does not start with a pronoun, contains no banned word, and is at most twice the length of `source_sentence`.
  - Every digit number in the new text must appear in `source_sentence`, with two exceptions: the `as of YEAR` qualifier when `--allow-year` is given, and the article-year rule below.
- **Article-year rule (`--fact`):** a four-digit year from 1500 to 2099 that the source sentence lacks is accepted if it appears as a standalone number in the cached article. Accepted years are saved on the candidate and the new `facts.json` entry as `context_years` (for example `["1904"]`). A year that is in neither the sentence nor the article is rejected. Counts, percentages and amounts are never exempt.
- Only `--fact` uses the article-year rule. Plain approval does not change the text, so it does not need it.
- `--max-per-category` counts facts already in `facts.json` for that category. Once the cap is reached, further candidates in that category are refused.

**Reads and writes:**

- Reads: `review/candidates.json`, and `facts.json` (or the `--facts` file). With `--fact`, also the cached article under `raw/articles/`.
- Writes: both files, atomically. `facts.json` gets the new entries and `review/candidates.json` gets the new statuses. An approved entry may carry `context_years` (see Behavior).

**Network:** None.

**Safety:**

- Changes `facts.json`, which is the file the app reads. Check the list first with `list`.
- `--facts` points the approval at another file. Use it for staging.
- Do not commit `review/candidates.json` or `raw/`. Only `facts.json` is meant to be shared.
- `--all` approves every pending candidate in one step, including flagged candidates that have not been reviewed. Use it only when no candidate is flagged for human review and still pending. If any flagged candidate is still pending, approve the recommended IDs from the QA approve list instead:

  ```
  python3 generate_rewrites.py approve $(cat qa-approve-YYYY-MM-DD.txt)
  ```

  The QA approve list holds only unflagged candidates that QA recommends approving, one ID per line.

**Example:**

```
python3 generate_rewrites.py approve <candidate-id-1> <candidate-id-2> --max-per-category 30
```

**Bulk example (only when no flagged candidate is still pending):**

```
python3 generate_rewrites.py approve --all
```

---

### reject

**Purpose:** Mark candidates `rejected`. Writes the review file only.

**Syntax:**

```
python3 generate_rewrites.py reject <candidate-id> [<candidate-id> ...]
python3 generate_rewrites.py reject --all
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `ids` | none | Candidate ids to reject. |
| `--all` | off | Reject every pending candidate. Bulk change; see Safety. |
| `--review PATH` | `review/candidates.json` | Candidates file. |

**Behavior:** A rejected candidate cannot be approved later. Rejecting a candidate that is already approved changes its status but does not remove it from `facts.json`.

**Reads and writes:** Reads and writes `review/candidates.json`. Does not touch `facts.json`.

**Network:** None.

**Safety:**

- `reject --all` changes every pending candidate at once. There is no undo command.
- Rejecting an approved candidate leaves it in `facts.json`. Edit `facts.json` by hand to remove it.

**Example:**

```
python3 generate_rewrites.py reject <candidate-id>
```

---

## Checking status

Counts of candidates by status come from `list --count`:

```
python3 generate_rewrites.py list --status pending --count
python3 generate_rewrites.py list --status approved --count
python3 generate_rewrites.py list --status rejected --count
```

No command counts entries in `facts.json`. To check that, count the entries in the file directly.

---

## Checking coverage

### cache-status

**Purpose:** Count cached Wikipedia articles that have not been through a successful Gemini batch, grouped by fact category.

**Syntax:**

```
python3 generate_rewrites.py cache-status [--raw-dir raw]
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--raw-dir DIR` | `raw` | Cache and log directory to read. |

**What "run" means in the code:** A title counts as processed when its batch returns JSON that parses, even if the model returned no entry for that title. Those titles are logged to `raw/skips.jsonl` with the reason "no entry in model response". A batch with JSON that does not parse is not marked, so its titles still count as waiting. Titles skipped permanently during fetch (page missing, disambiguation page) also count as processed.

**Grouping:** Each cached article lists the fact categories it belongs to. Articles cached before categories were recorded appear under `unknown`. Rerun a fact-category `generate` that includes those pages to label them.

**Reads and writes:** Reads `raw/processed.json` and the cache under `raw/articles/` and `raw/categories/`. Writes nothing.

**Network:** None.

**Safety:** Read-only.

**Example:**

```
python3 generate_rewrites.py cache-status
```

### assign-categories

**Purpose:** Fill in missing `category` fields in a candidates or facts file, using Wikipedia category membership. Makes no Gemini calls.

**Syntax:**

```
python3 generate_rewrites.py assign-categories --file review/candidates.json
python3 generate_rewrites.py assign-categories --file review/candidates.json --file facts.json --write
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--file PATH` | none, required | File to update. Repeat for more than one. |
| `--write` | off (dry run) | Save the changes. Without it, the command only prints what it would do. |
| `--contact EMAIL` | `WIKI_CONTACT` | Contact for the User-Agent. See Discrepancies. |
| `--delay S` | 1.0 | Seconds between Wikipedia requests. |

**Behavior:** Only items with no category are considered. A title that matches exactly one allowed category gets it. A title that matches none or several is left alone. An item whose fact text matches a banned pattern is not assigned.

**Reads and writes:** Reads each `--file`. With `--write`, rewrites each named file in full.

**Network:** Wikipedia only. No Gemini.

**Safety:** Dry run by default. Read the printed counts before adding `--write`. `--write` rewrites each file it is given.

**Example:**

```
python3 generate_rewrites.py assign-categories --file review/candidates.json
```

---

## Tests

**Purpose:** Run the unit tests for `generate_rewrites.py`.

**Syntax:**

```
python3 -m unittest test_generate_rewrites
```

**Requirements:** `requests` installed, and `category_sources.py` in the repo (`generate_rewrites.py` imports it).

**Reads and writes:** Reads the test file and the module under test. The tests use temporary directories.

**Network:** Not confirmed. The test file imports `requests` and mentions the Gemini call functions. I did not check whether every test mocks the network.

**Safety:** The tests do not approve, reject, or edit `facts.json`.

---

## Discrepancies

Places where the code and the handoff, notes, docstrings, or help text disagree, or where behavior is unclear from the code.

1. **`category_sources.py` is missing from the upload.** `generate_rewrites.py` imports `CATEGORY_SOURCES` from it, so `generate_rewrites.py --help` fails with `ModuleNotFoundError`, and so does the test file. The valid `--fact-category` keys are not listed here. Add `category_sources.py` to the upload to finish this section.

2. **Gemini key location.** The module docstring says to `export GEMINI_API_KEY`. The code also reads `~/.config/wiki-twitter/gemini-api-key.txt`. The error message points to "see README", but the uploaded `README.md` has no setup section.

3. **The checker for "categories walked but never sent to Gemini" does not exist in the uploaded code.** No command in `generate_rewrites.py` reports that. `cache-status` is the nearest match, but it counts cached articles, not categories walked.

4. **"Run" definition.** The handoff defines a run as a batch that received a response. The code marks every title in a batch as processed once the batch JSON parses, including titles the model did not return (logged as "no entry in model response"). Batches with bad JSON are not marked.

5. **Counting.** The handoff said no status-count command exists. `list --count --status <status>` does exist, but it covers only candidates. Nothing counts `facts.json`.

6. **`reject` does not remove approved facts.** Rejecting an approved candidate changes its status, but the fact stays in `facts.json`.

7. **`reject --all` exists.** The handoff only ruled out `approve --all`. `reject --all` is also a bulk change with no undo. I suggest treating it the same way until you decide otherwise.

8. **`--fact-category` is not enforced for `--pageviews-month` or for `--titles` lines without a tab.** The help text says these need `--fact-category`, but the code does not check. The run goes ahead with no category, and the candidates fail at `approve` with "missing category".

9. **Two schemas share `facts.json`.** `generate_facts.py` writes entries with no `category` field. `approve` writes a category. `--max-per-category` counts uncategorized entries under "None", so they never block a category. `generate_facts.py --replace` deletes approved facts, as noted above.

10. **`assign-categories` does not check `--contact`.** `generate` and `generate_facts.py` exit with a message if no contact is set. `assign-categories` does not, so the User-Agent would contain "None".

11. **Model names and quota.** The code sets `DEFAULT_MODEL` to `gemini-3.6-flash` and `DEFAULT_FALLBACK_MODEL` to `gemini-3.8-flash`, and a comment says to check the current names and limits before a real run. The "about 20 requests per day" figure in the handoff is not in the code. The code points to ai.dev/usage. This document does not state a quota number.

12. **Open question in the code.** The banned pattern `\bkill` also rejects phrases like "killed in battle". The code comment flags this as open for Matt. Facts about wars may be rejected by it.

13. **Lookup change.** The handoff expected a change letting `--category` take a Wikipedia name. The uploaded code appears to have it: `--category` resolves the fact category from `CATEGORY_SOURCES`, and `--fact-category` only confirms. I documented it that way from the argparse help and the docstring of `resolve_fact_category`. I did not read the body of that function.

14. **`--fact` number check covers digits only.** The number rule finds digits, so number words such as "four" or "three" are not checked against `source_sentence`. A fact can say "four gold medals" when the source says "three". Extending the check to number words would change existing behaviour and needs Matt's decision.

15. **`--allow-year` qualifier is not checked against the article.** The `as of YEAR` qualifier is removed before the number check, and its year is not looked up in the cached article. Only the article-year rule (above) checks years against the article.

---

## Not documented, and why

- `generate_rewrites.py --help` output: not captured, because the script will not import without `category_sources.py`. Entries were written from the argparse source.
- Valid `--fact-category` keys: they come from `CATEGORY_SOURCES`, which is not in the upload.
- The "categories walked but never sent to Gemini" checker: no such command in the uploaded code.
- Test results: the tests were not run.
