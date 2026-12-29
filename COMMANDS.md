# wiki-twitter command reference

This covers the command-line tool `generate_rewrites.py`, its read-only reports, and the legacy script `generate_facts.py`:

- `generate_rewrites.py`: Wikipedia text to Gemini to pending candidates, then review (`approve` / `reject`).
- `generate_facts.py`: Wikipedia first sentences straight into `facts.json`. No Gemini, no review step. Legacy; do not use it for new content.
- Read-only reports: `cache-status`, `coverage.py`, `category_article_status.py`, and `batch-report`.

Entries were written from the code (argparse definitions and the functions they call). Commands that call Wikipedia or Gemini were not run to produce example output. See **Known gaps** at the end for behaviour the code does not enforce.

Paths such as `review/`, `raw/`, and `facts.json` are relative to the directory you run the command from. Run commands from the repo root.

**Setup**

- Gemini key: set `GEMINI_API_KEY`, or put the key in `~/.config/wiki-twitter/gemini-api-key.txt`. The env var wins if both exist.
- Wikipedia contact: pass `--contact`, or set `WIKI_CONTACT`. Set it once in your shell, for example `export WIKI_CONTACT=<your-email>`, and the examples below use `$WIKI_CONTACT`.

## Most-used commands

Status: draft for Matt to confirm. Frequency is inferred from the sessions' handoffs, closes, and command history, not from a usage log. Only non-default arguments are shown. Run `python3 generate_rewrites.py <command> --help` for the full set.

### Generating candidates

**`generate --list "<title>"`**: generates pending candidates from a Wikipedia list page. Run a dry run first. The dry run is recommended, not enforced: without `--dry-run`, the command goes on to Gemini.

```
python3 generate_rewrites.py generate --list "List of lakes by area" --dry-run
python3 generate_rewrites.py generate --list "List of lakes by area"
```

* `--dry-run`: reads the list, checks its links, then selects the entries a live run would use and downloads and caches their Wikipedia text (up to `--limit`). No Gemini calls. `processed.json`, `candidates.json`, `facts.json` and `review/` are not touched. A later live run with the same `--seed` and `--limit` reads those articles from the cache.
* `--fact-category`: optional for a registered list, where the category comes from `LIST_SOURCES` in `list_sources.py`. If you pass it, it must match that entry, or the command refuses. An unregistered list needs it.

A dry run records its root category in `raw/api-log.jsonl` (a `cache_dry_run` event with `roots`, `subcategories`, `depth`, and `fact_category`). `category_article_status.py` uses this to report the dry-run articles under that category.

**`generate --fact-category <name> --limit <n>`**: generates from the Wikipedia categories configured for that fact category in `category_sources.py`.

```
python3 generate_rewrites.py generate --fact-category popes --limit 10
```

* `--limit`: caps how many articles one run processes.

**`generate --category "<Category:Name>"`**: generates from one Wikipedia category named directly.

The fact category comes from `CATEGORY_SOURCES` in `category_sources.py`, when the Wikipedia category is listed there. `--fact-category` is then optional, and if you pass it, it must match the listed fact category.

```
python3 generate_rewrites.py generate --category "Category:Popes" --limit 10
```

For a Wikipedia category that is **not** listed in `CATEGORY_SOURCES`, pass `--fact-category <name>` to say which fact category its facts belong to. Without it, the command stops with "is not in any CATEGORY_SOURCES list".

```
python3 generate_rewrites.py generate --category "Category:Scotland" --subcategories --depth 1 --fact-category european-history --dry-run
```

`--new-category` is a separate requirement, and it applies only to the fact category's name, not to the Wikipedia category. Pass it only when the fact-category name is not in `ALLOWED_CATEGORIES` in `categories.py`. The example above does not need it, because `european-history` is already listed there. Nothing is added to `categories.py`, so each run with a new name needs the flag again. To make a name known, add it to `ALLOWED_CATEGORIES` by hand.

**`generate --titles <file>`**: generates from a titles file with one `Title<TAB>category` per line.

```
python3 generate_rewrites.py generate --titles your-titles.txt
```

### Reviewing candidates

**`list`**: shows pending candidates.

```
python3 generate_rewrites.py list
python3 generate_rewrites.py list --status approved --count
```

* `--status approved`: shows approved candidates instead of pending ones. Also accepts `rejected`.
* `--count`: prints the number only.

### Approving and rejecting

**`approve <ids>`**: approves candidates by ID. Pass the IDs on the command line. For a batch, the QA guide gives the IDs as one line that is pasted into the command, or saved to a file and read with `$(cat ...)`.

```
python3 generate_rewrites.py approve $(cat qa-approve-YYYY-MM-DD.txt)
```

Do not add `--max-per-category` to a bulk approval. The QA guide (section 5) says not to: the cap counts facts already in `facts.json` and can silently skip candidates. The flag is still available when you want a hard cap on one category.

**`approve <id> --fact "<text>"`**: approves one candidate with reworded text. The new text is checked against the candidate's source sentence and the cached article. The original text is kept as `original_fact`.

```
python3 generate_rewrites.py approve lake-michigan-huron-1 --fact "Replacement text that matches the source."
```

**`approve <id> --fact "<text>" --allow-year`**: use this when the new text carries an `as of YEAR` qualifier that the source sentence does not contain. `--allow-year` only has an effect together with `--fact`. The year in the qualifier is not checked against the article.

```
python3 generate_rewrites.py approve olympic-order-1 --fact "As of 2026, ..." --allow-year
```

**`reject <ids>`**: rejects candidates by ID. Rejecting does not touch `facts.json`. Rejecting an already approved candidate changes its status, but the fact stays in `facts.json`.

```
python3 generate_rewrites.py reject <id> [<id> ...]
```

### Reports

**`batch-report`**: reads `raw/api-log.jsonl` and reports Gemini success rates by batch prompt size. Read-only, with no network. It no longer depends on Python 3.10 for its correlation figures. It runs on Python 3.7.3 (see Checking coverage).

```
python3 generate_rewrites.py batch-report
```

### Avoid in routine use

* **`approve --all`**: approves every pending candidate, flagged or not. Use only when no flagged candidate is still pending. QA sessions use the ID list instead.
* **`reject --all`**: rejects every pending candidate, with no undo. Use only with a clear reason.
* **`generate_facts.py --replace`**: overwrites `facts.json` and deletes approved facts. Legacy script; not used. See the `generate_facts.py` section below.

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

**Fact category names.** A fact category is a lowercase slug: letters, digits, and single hyphens, such as `european-history` or `sports`. The names already known to the pipeline are in `ALLOWED_CATEGORIES` in `categories.py`. At the time of writing, they are: `actors`, `american-history`, `ancient-egypt`, `animals`, `astronomy`, `chemistry`, `cold-war`, `european-capitals`, `european-history`, `european-monarchs`, `fruits`, `geography`, `history`, `languages`, `popes`, `roman-emperors`, `sports`, `us-cities`, `us-states`, `urban-forests`, `vegetables`, `world-history`. Check the file for the current list. Two different things can be missing, and each has its own flag:

* **Wikipedia category not listed in `CATEGORY_SOURCES`:** needs `--fact-category`.
* **Fact-category name not in `ALLOWED_CATEGORIES`:** needs `--new-category`, as well as `--fact-category`.

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--titles FILE` | none | Lines of `Title<TAB>category`. A line with no tab uses `--fact-category`. |
| `--category NAME` | none | One Wikipedia category: a name, `Category:Name`, or an English Wikipedia category URL. `--subcategories` or `--depth` walk below it. |
| `--pageviews-month YYYY-MM` | none | Top-viewed articles for a completed month. Needs `--fact-category`. |
| `--fact-category KEY` | none | Fact category for every page in the run. A lowercase slug (letters, digits, hyphens), such as `european-history`. Needed for a `--category` that is not listed in `CATEGORY_SOURCES`. Required unless a source supplies categories (see Known gaps). Names are listed under Fact category names above. |
| `--new-category` | off | Allow a `--fact-category` name that is not in `ALLOWED_CATEGORIES` (in `categories.py`). Not needed for a Wikipedia category that is listed in `CATEGORY_SOURCES`, or for a known fact-category name. Nothing is added to `categories.py`, so each run with a new name needs the flag again. A new name close to a known one is refused even with the flag, unless `NEAR_MATCH_POLICY` is `warn`. |
| `--list TITLE` | none | A Wikipedia list page. Its fact category comes from `LIST_SOURCES` in `list_sources.py`. `--fact-category` is needed only for an unregistered list, and must match a registered one. |
| `--dry-run` | off | `--list` and `--category` (and fact-category) runs: select the articles as a live run would, then download and cache their Wikipedia text up to `--limit`. No Gemini calls. `processed.json`, `candidates.json`, `facts.json` and `review/` are not touched. The `cache_dry_run` log event records the root category, so the status report can attribute the cached articles. |
| `--facts PATH` | `facts.json` | Facts file read to skip titles that are already there. |
| `--subcategories` | off | Also read subcategories. Unlimited depth unless `--depth` is given. |
| `--depth N` | 0, or all levels with `--subcategories` | Subcategory levels to walk. Giving it turns the walk on. |
| `--max-categories N` | 100 | Cap on categories walked in a fact-category run. `0` means no cap. The walk is breadth-first. |
| `--limit N` | 100 for `--titles`, `--category`, `--pageviews-month`; no limit for a fact-category run | Maximum number of articles to process. For `--category` and fact-category runs, when more unprocessed articles exist than this, a random sample of this size is taken. |
| `--seed N` | off (a fresh seed each run) | Seed for the random sample of a `--category` or fact-category run. The seed used is printed and logged in `raw/api-log.jsonl`, so a run can be repeated. |
| `--model NAME` | `DEFAULT_MODEL` in code | Primary Gemini model. |
| `--fallback-model NAME` | `DEFAULT_FALLBACK_MODEL` in code | Tried once per batch if the primary fails (quota or 503). Pass `''` to turn it off. |
| `--batch-size N` | 100 (`DEFAULT_BATCH_SIZE`) | Maximum articles per Gemini request. |
| `--batch-chars N` | none | Maximum characters of article text in one Gemini batch. Used with `batch-report` to compare prompt sizes. |
| `--delay S` | 1.0 | Seconds between Wikipedia requests. |
| `--llm-delay S` | 13.0 | Seconds between Gemini requests. The default keeps under the free tier's per-minute limit. |
| `--contact EMAIL` | `WIKI_CONTACT` | Contact for the Wikipedia User-Agent. Required. |
| `--review PATH` | `review/candidates.json` | Candidates file to read and append to. |
| `--raw-dir DIR` | `raw` | Cache and log directory. |
| `--refetch` | off | Ignore cached article and category files and fetch from Wikipedia again. |

**Cut-off replies:** When a Gemini reply is cut off, the articles it answered are kept and marked processed. The unanswered articles are not marked processed, and follow these rules:

- They are added, in order, to the last planned batch that has not been sent yet, while that batch stays within `--batch-size` and `--batch-chars`. The first article that does not fit stops the fill.
- Any left over are sent as one standalone retry at the end of the run, but only if there are at least 12 of them (`RETRY_MIN_ARTICLES` in `commands.py`). Otherwise they are deferred: they stay unprocessed and the next run picks them up. A deferred article is still cached, so it counts under "not yet run" and under "of which cached" in the category status report.
- A batch that already holds retried articles is never retried again. If it is cut off, its unanswered articles are deferred.
- The last planned batch is not sent if it has 5 articles or fewer (`SMALL_BATCH_MAX` in `commands.py`). The check runs when the batch comes due, so merged articles count. Its articles stay unprocessed, are logged as `batch_skipped_small`, and count under "of which cached" if their text is cached. A run with only one batch is never skipped.

The log (`raw/api-log.jsonl`) records these as `batch_truncated`, `batch_merged`, `batch_requeued`, `batch_deferred` (with a `reason`), `batch_unfinished` and `batch_skipped_small`. Each lists the titles it covers.

**Reads and writes:**

- Reads: `raw/articles/` and `raw/categories/` (the cache, unless `--refetch`), `raw/processed.json` (titles already done), and `review/candidates.json`.
- Writes: `review/candidates.json` (after each batch), `raw/processed.json`, `raw/skips.jsonl`, `raw/rejections.jsonl`, `raw/api-log.jsonl`, and the cache files under `raw/`. A dry run writes only the cache files under `raw/` and `raw/api-log.jsonl`.
- Does not write `facts.json`.

**Network:** Wikipedia (MediaWiki API, and wikimedia.org for pageviews) and Gemini.

**Safety:**

- Spends Gemini quota. Each batch is one request, and a batch can take up to 3 attempts plus one fallback attempt. The code notes that each attempt can count against the daily quota.
- If Gemini gives up on a batch (for example, the daily quota runs out, or the primary and fallback models both fail three times), the run stops, saves progress, and exits with code 2. Rerun later to resume.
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
- Entries this script writes have no `category` field. See Known gaps.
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
python3 generate_rewrites.py approve <candidate-id-1> <candidate-id-2>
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
| `--contact EMAIL` | `WIKI_CONTACT` | Contact for the User-Agent. Not checked by this command; see Known gaps. |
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

### coverage.py

**Purpose:** One row per Wikipedia category listed in `CATEGORY_SOURCES`: how many cached articles belong to it, how many of those have facts (a candidate or an entry in `facts.json`), and how many do not. Subcategories not listed there are left out.

**Syntax:**

```
python3 coverage.py [--raw-dir raw] [--review review/candidates.json] [--facts facts.json]
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--raw-dir DIR` | `raw` | Cache directory to read (`raw/categories/`). |
| `--review PATH` | `review/candidates.json` | Candidates file. |
| `--facts PATH` | `facts.json` | Facts file. |

**Behaviour:** Each article counts toward every listed category it belongs to, so the rows overlap. A listed category that was never read shows `-`. Membership comes from `raw/categories/`, so a category must have been read by a run before it shows counts.

**Reads and writes:** Reads `raw/`, `review/candidates.json`, and `facts.json`. Writes nothing.

**Network:** None.

**Safety:** Read-only.

### category_article_status.py

**Purpose:** Per Wikipedia category, how many member articles have not been run through Gemini yet, and how many of those are already cached. Writes a full Markdown report and prints highlights. Covers the listed categories in `CATEGORY_SOURCES` by default. Also reports each dry-run root category (see Dry runs below).

**Syntax:**

```
python3 category_article_status.py [--raw-dir raw] [--review review/candidates.json] [--facts facts.json] [--out reports/category_article_status.md]
```

**Flags:**

| Flag | Default | What it does |
|---|---|---|
| `--raw-dir DIR` | `raw` | Directory with `categories/`, `articles/`, `processed.json`, and `api-log.jsonl`. |
| `--review PATH` | `review/candidates.json` | Candidates file. Its titles count as "with facts". |
| `--facts PATH` | `facts.json` | Facts file. Its titles count as "with facts". |
| `--out PATH` | `reports/category_article_status.md` | Where the full Markdown report is written. |
| `--top N` | `5` | Highlights: top N by not-yet-run count, top N by percentage, and top N by cached-not-run. |
| `--category TEXT` | none | Only categories whose name contains this text (case-insensitive). |
| `--all` | off | Include every fetched category, not only the listed ones. |
| `--json` | off | Print the full data as JSON to stdout instead of the highlights. |

**Buckets:** Each category's members fall into three disjoint buckets that sum to the member total: **with facts** (a candidate in any status, or an entry in `facts.json`), **processed** (in `processed.json`, no facts), and **not yet run** (neither). Not-yet-run includes articles from failed Gemini batches, which the log cannot identify.

**Of which cached:** a subcount of not yet run. It counts members that have a usable article file in `raw/articles/` (the same test the dry run uses). It is never an extra bucket, and a processed article is never counted here.

**Dry runs by root category:** each `cache_dry_run` event in `raw/api-log.jsonl` that has a root is reported under that root, with two rows:

* **dry run (provenance):** the titles that the dry runs for that root selected, and how many of them are cached and not yet run.
* **subtree (membership):** every member of the root's walked subcategory tree, and how many of them are cached and not yet run. Only levels the category walk actually read are included, and the report shows walked versus total categories.

Dry runs made before the root was recorded get their root inferred from the other events with the same `run_id`: the `category_sample` event, or else the single depth-0 `category_walk`. Those rows are labelled "inferred". Dry runs with no usable root, or with more than one candidate, are counted as unattributed.

**Reads and writes:** Reads `raw/categories/`, `raw/articles/`, `raw/processed.json`, `raw/api-log.jsonl`, `review/candidates.json`, and `facts.json`. Writes only the `--out` report.

**Network:** None.

**Safety:** Read-only apart from `--out`. Titles are not printed.

### batch-report

**Purpose:** Gemini success rates by batch prompt size, from `raw/api-log.jsonl`. Reports, for each size band, the number of batches, how many finished, how many returned bad JSON or no result, the number of attempts and failures, and the share of each batch's articles that got an entry back.

**Syntax:**

```
python3 generate_rewrites.py batch-report [--raw-dir raw]
```

**Output:** A table by prompt size, then correlations between prompt size and failure or response rate. A correlation needs 30 or more points; below that the command says there are too few. Read the correlations with care: a fixed `--batch-chars` makes nearly every batch the same size. Vary `--batch-chars` across runs (for example 25k, 50k, 100k) to get a real range.

**Fixed issue:** An earlier version called `statistics.correlation`, which exists only on Python 3.10 and later. Once the log had 30 or more attempts, the command failed on Python 3.7 with an `AttributeError`. The code now computes Pearson r directly. Confirmed on Python 3.7.3 with a real log.

**Reads and writes:** Reads `raw/api-log.jsonl`. Writes nothing.

**Network:** None.

**Safety:** Read-only. If the log is missing, the command stops with a message.

---

## Tests

**Purpose:** Run the unit tests.

**Syntax:**

```
python3 -m unittest -v
```

This runs every `test_*.py` module. To run one module, name it: `python3 -m unittest -v test_generate_rewrites`. To run one class: `python3 -m unittest -v test_generate_rewrites.BatchReportTests`.

**Requirements:** `requests` installed, and `category_sources.py` and `categories.py` in the repo.

**Reads and writes:** Reads the test files and the modules under test. The tests use temporary directories.

**Network:** Many tests replace the Wikipedia and Gemini clients with mocks. That has not been checked test by test, so do not assume the suite is offline.

**Safety:** The tests do not approve, reject, or edit `facts.json`.

---

## Known gaps

Behaviour the code does not enforce, or that a user could reasonably assume it does.

1. **`--fact-category` is not required for every source.** `generate` requires it only when no source is given. With `--pageviews-month`, or with a `--titles` line that has no tab, the run goes ahead with no category, and the candidates fail at `approve` with "missing category".
2. **Two schemas share `facts.json`.** `generate_facts.py` writes entries with no `category` field. `approve` writes a category. `--max-per-category` counts uncategorized entries under "None", so they never block a category. `generate_facts.py --replace` deletes approved facts.
3. **`assign-categories` does not check `--contact`.** `generate` and `generate_facts.py` exit with a message if no contact is set. `assign-categories` does not, so the User-Agent can contain "None".
4. **Nothing counts `facts.json`.** `list --count` covers only candidates. Count the entries in `facts.json` by hand.
5. **"Run" means something specific.** A title counts as processed once its batch's JSON parses, even if the model returned no entry for it (logged as "no entry in model response"). A batch with bad JSON is not marked. See `cache-status`.
6. **Model names and quota change.** `DEFAULT_MODEL` and `DEFAULT_FALLBACK_MODEL` in `gemini.py` are set in code. Check the current names and free-tier limits before a real run, at ai.dev/usage. This document gives no quota figure.
7. **The `kill` banned word is broad.** The banned-word pattern for `kill` also rejects phrases such as "killed in battle", which removes many war facts. The code comment marks this as an open question for Matt.
8. **Number words are not checked.** The `--fact` number rule checks digits only, so "four" or "three" are not compared with the source sentence. A fact can say "four gold medals" when the source says "three". Changing this would change existing behaviour and needs Matt's decision.
9. **`--allow-year` is not checked against the article.** The `as of YEAR` qualifier is removed before the number check, and its year is not looked up in the cached article. Only the article-year rule checks years against the article.
10. **`--new-category` on a known name does nothing, and says nothing.** If the fact-category name is already in `ALLOWED_CATEGORIES`, the flag is ignored and the run prints no "NEW category" line. The run is correct, but the flag was not needed.
11. **The "not in any CATEGORY_SOURCES list" message does not mention `--new-category`.** It says to pass `--fact-category`. A run that then fails on a new name will tell you to add `--new-category`, so pass both when the name is new. See the Fact category names section.
12. **Dry runs before the root was recorded are inferred, not recorded.** `category_article_status.py` takes their root from the other events with the same `run_id`. A `--list` dry run has no sampled category, so it is not attributed. A run with more than one candidate root is left unattributed.
13. **The membership row covers only the walked categories.** The subtree is built from the subcategory links that the category walk saved. Levels the walk did not reach are not counted, so a membership figure is a lower bound for a large tree.
