# Parsing Wikipedia list pages for `--list`

Version: describes `list_parse.py` (the parser) and `generate_rewrites.py` (planning and the dry run), with table strategies `all`, `row_subject`, `first_cell`
and `cell`, and `list_sources.py` with the `LISTS` table (settings `category`, `strategy`, `cell`,
`member_of`, `exclude_titles`), which derives `LIST_SOURCES`, `LIST_MEMBER_OF`, `LIST_STRATEGY`,
`LIST_CELL`, and `LIST_EXCLUDE_TITLES` for the pipeline.
If the code changes, update this file in the same commit.

Purpose: turn a Wikipedia list article into the titles to generate facts from, so that
`generate --list "<title>" --dry-run` shows the right set before any Gemini call is made.

## Files

- `list_parse.py`: `parse_list_wikitext` (reads the wikitext into titles). Pure: no network
  and no files.
- `generate_rewrites.py`: `resolve_list_titles` (checks each link: redirects, red links,
  disambiguation pages), `plan_list` (combines them and applies the filters),
  `print_list_report` (the dry run output).
- `list_sources.py`: per-list configuration, keyed by the exact list title.
- `fixtures/lists/*.wikitext`: trimmed copies of real list pages used by the tests.
  Add one per new list so the parser is checked against that page's structure.
- `test_list_parse.py`: parser tests (`BulletAndTextTests`, `TableTests`, `ArgumentTests`,
  and `KnownBugPinnedTests`, which pins the `!` header bug in section 7).
- `test_generate_rewrites.py`: planning and pipeline tests, including `ListParseTests`,
  `PlanListTests`, `ListDryRunTests`, and `ListFixtureTests`.

## 1. What the parser counts

Outside tables (text lines), only bullet, numbered and definition lines count:
lines starting with `*`, `#` or `;`. Everything else is prose and is skipped:
the introduction, template parameter lines (`| image1 = ...`), timeline templates,
and captions.

Inside a table (`{|` to `|}`):

- Header cells (lines starting with `!`), captions (`|+`), row markers (`|-`), and the
  table open and close lines are never entries.
- A table nested inside another table (for example a continent colour key) is dropped
  with its rows and cells. Its links are not entries. (Added with the 'cell' strategy;
  before this, nested key links leaked into the outer table's rows.)
- Data lines are everything else. How their links are used depends on the strategy.

Always skipped, whatever the strategy:

- `<ref>...</ref>`, `<ref ... />`, and HTML comments (removed first).
- Links inside `[[File:...]]` and `[[Image:...]]` captions, including links nested in the
  caption (a thumbnail caption can link to a person or an award, which is not an entry).
- Sections named in `LIST_SKIP_SECTIONS` (See also, References, External links,
  Notes, Notes and references, Further reading, Bibliography, and similar).
- Links to files, categories and other non-article namespaces.
- Links to other "List of" pages (nested lists are not followed).
- Repeated titles.

Link targets get their first letter capitalised, as MediaWiki does, so `[[bay]]` and
`[[Bay]]` are one entry. Title filters (`exclude_titles`, `member_of`) see the capitalised form.

Redirects and red links are handled by `resolve_list_titles` after parsing. Red links
and disambiguation pages are listed under "Not usable" in the dry run.

## 2. Strategies (`LIST_STRATEGY`)

**`all`** (the default). Every data link in every table row is an entry, plus bullet
links. Use it for:
- lists where each table row is one item and the other links in the row are also items
  (or the category filter can remove the rest);
- simple bullet lists.

Risk: tables where other columns link to other things (spouses, houses, events,
seasons, teams). Pair these with `LIST_MEMBER_OF`.

**`first_cell`**. The subject of each row is its first data cell: a `[[link]]`, or a
`{{sortname|First|Last}}` template, which reads as "First Last". Cell attributes such as
`style="..." |` are ignored, and other cells are never read. Use it when the first column
names each item and the name is not always a link (Wikipedia's actor tables use sortname).
A row whose first cell has no subject is counted under "table row without a subject in
its first cell". Header rows are not counted.

**`cell`**. The entry is the first article link in one fixed data cell of each row,
counted from 1 (the `cell` setting, required with this strategy and refused with any other).
Use it when the name sits behind other columns that have no links to entries, such as a
thumbnail and a rank: lake tables use cell 3. Cell attributes (`align="left" |`) are ignored.
A line that does not start with `|` continues the cell above it. Rows with fewer data cells
than the setting are counted under "table row with fewer than N data cells"; header rows are
not counted.

**`row_subject`**. Only the first article link in each row counts, and only for rows
whose first cell is a row header (`scope="row"`, on a `|` line; a `!` header is not used,
see section 7). Use it for:
- tables where each row is one item and its name is the first link (monarchs, rankings);
- ranking tables where the main item is first and the rest of the row is detail
  (tributaries, seas, countries).

Rows without a row header are skipped and counted under "table row without a row
header". These are usually continuation rows (for example the second spouse of a
monarch with `rowspan`) or legends.

## 3. Filters and levers

- `LIST_SOURCES[title]`: the fact category. Must be in `categories.py`. Required for a
  registered list; an unregistered list needs `--fact-category`.
- `LIST_MEMBER_OF[title]`: a list of Wikipedia categories. An entry is kept only if it is
  a direct member of one of them. Use it to remove non-items that the strategy cannot
  separate (events, houses, seasons, teams, publishers). The dry run lists everything
  removed under "Not in those categories". Membership is direct only, not subcategories.
- `LIST_STRATEGY[title]`: `all` or `row_subject` (see above).
- `LIST_EXCLUDE_TITLES[title]`: a regular expression. Link titles that match are dropped
  before any Wikipedia lookup. Use it for link types that are never items (season links,
  team links). Cheaper and more predictable than a category filter, because it does not
  depend on how Wikipedia categorizes articles. The dry run reports the count.
- `--fact-category` on the command line overrides the category only for an
  unregistered list; for a registered list it must match.

## 4. Case-by-case workflow for a new list

1. Get the page title exactly as Wikipedia shows it (the `--list` value must match).
2. Get the page's wikitext (Edit source, copy). Paste it into the chat, or save it to
   `fixtures/lists/<name>.wikitext`.
3. Ask: how many items should there be? Note the number. Note whether each row is one
   item, and whether the item's name is the first link in its row.
4. Choose a strategy:
   - One item per row, name first: `row_subject`.
   - Ranking table with detail columns: `row_subject`.
   - Bullets, or table rows that are all items: `all`.
   - Rows where other columns contain items you do not want: `all` plus `LIST_MEMBER_OF`.
5. Choose a `LIST_MEMBER_OF` category if one exists that contains only the items wanted.
   The list page's own category tag is a guess, not a guarantee: it may not contain all
   items. Prefer a broad category that every item belongs to directly (for example, a
   players category for a list of players), then remove the non-items by strategy.
   Check the redirect target title on Wikipedia.
6. Add the entries to `list_sources.py`. Add a trimmed fixture and a test with the
   expected titles.
7. Run the tests: `python3 -m unittest -v`.
8. Run the dry run: `python3 generate_rewrites.py generate --list "<title>" --dry-run`.
   Compare the "New" count with the expected count from step 3. Check the "Not in those
   categories" and "Content flags" sections.
9. If the counts differ, paste the dry-run output and the wikitext section that causes
   the difference, then adjust the strategy or filter and add a test for it.
10. Record the case in section 6 below.

## 5. Checks before generating

- The "New" count matches the expected count, or the difference is explained.
- No prose, header, or reference links appear in "New".
- Content flags are reviewed (for example "Executions", "War", "Disease").
- No Gemini calls have been made by the dry run (it prints this at the end).

## 6. Case notes

Dry-run results are recorded here so that later sessions can see what each
configuration produced. Update the entry when a configuration changes.

**List of British monarchs.** Config: `row_subject`; `LIST_MEMBER_OF` = monarch
categories; category `european-monarchs`. Dry run: 33 links read, 13 new (Anne, George I
to Charles III), 20 removed by the filter (Parliament, Westminster Abbey, publishers,
journals). Status: working. The 13 match the expected count.

**NFL Most Valuable Player Award.** Config: `all`; `LIST_MEMBER_OF` = the players
category `Category:National Football League players`; category `sports`. The page
redirects to "List of NFL Most Valuable Player awards"; the config key is the title as
typed in `--list`.

- First dry run with the winners category (`Category:NFL Most Valuable Player winners`):
  63 new, but the category was missing real winners (Harlon Hill, Frank Gifford, Lenny
  Moore, Bob Griese, Ron Jaworski, among others). The winners category is not a
  complete membership list, so it was replaced.
- Second configuration (players category): every winner was removed, including Mel Hein
  and Johnny Unitas. The players category does not hold these articles directly, so
  the category filter was dropped.
- Current configuration (`LIST_EXCLUDE_TITLES` removes titles ending in " NFL season").
  Dry run: 93 new, 88 excluded. The 88 excluded are the season links, 1938 to 2025
  inclusive. Every new title is a player, with no seasons or teams. Status: working.

**List of river systems by length** (typed as "List of rivers by length"; redirects).
Config: `row_subject`; category `geography`. Dry run: 218 links read, 218 new, names
such as Nile, Amazon River, Yangtze, Mississippi River. Status: plausible; not checked
row by row. Tributaries and seas are excluded. Check the list against the page's
ranking order before generating.

**List of actors with two or more Academy Awards in acting categories.** Config:
`first_cell`; category `actors`. The Actor/Actress column has 46 rows, matching the page's
text ("46 actors and actresses"). Earlier, `row_subject` found 0 of these rows (the rows have
no `scope="row"` header) and counted File-caption links as entries (Academy Awards, African
Americans and others). Fixture: `fixtures/lists/actors_two_plus_oscars.wikitext` (trimmed).
Status: working. Dry run verified: 46 new names, all actors, none excluded. "Elizabeth Taylor"
resolved to a usable article, so no title override was needed.

**List of seas.** Config: no strategy (bullet lists, read by `all`); category `geography`;
`exclude_titles` = `SEAS_NOT_WATER` in `list_sources.py`. The page's terminology and reference
sections link concepts (Bay, River, Strait, Lake), organisations (IHO, IMO), countries
(Haiti, Myanmar), and a few others. The exclusion removes those by exact title. Gulfs, bays,
straits, and named seas (Aral Sea, Dead Sea, Bermuda Triangle) are kept on purpose. Caspian
Sea is excluded here because the lakes list holds it. Dry run before the filter: 520 new.
Red links Kissamou Gulf and Mahomilla Bay are skipped automatically. First run after the
cell change: 490 new, with Oceanic basin, Island, Archipelago, Peninsula, Bay and Glacier
still present, because lowercase link targets were not matched by the filter. Fixed by
capitalising link targets. Second run: 485 new, with Bay still present, because it came in
through a redirect (a link that resolves to Bay, not written as Bay). The title filter now
also checks the resolved article, so redirects into excluded titles are dropped too.
Bay was then kept on purpose (a body of water, per Matt), so it is no longer in the
exclusion. Expected after this change: 485 new, 36 excluded. Status: awaiting dry-run recheck.

**List of lakes by area.** Config: `cell`, `cell` = 3; category `geography`. Each row is
thumbnail (cell 1), rank (cell 2), name (cell 3). The page has two tables: the conventional
list (47 rows) and the geological list (12 rows, of which 11 are already in the conventional
list). Expected dry run: 48 new (the 47 conventional lakes plus Lake Michigan–Huron). Caspian
Sea is included here. The nested continent colour key is dropped. Fixture:
`fixtures/lists/lakes_by_area.wikitext` (trimmed). Before the cell strategy, `row_subject`
found 0 links and `first_cell` would read the thumbnail. Status: configured; the dry run
has not been reviewed yet.

**List of Roman emperors** and **List of United States cities by population** are
registered but not yet checked against a fixture or a dry run. Treat their configuration
as a guess until a dry run has been reviewed.

## 7. Known limits

- Only the first link of a row is used under `row_subject`. A row whose name is not
  the first link will be wrong, and the dry run will show it.
- **Known bug, not fixed:** under `row_subject`, a row header written as a `!` line
  (`! scope="row" | [[Name]]`) loses its link. The parser drops `!` lines before it reads
  links, so the entry becomes the first link in the data cells instead. A `|`-style row
  header works. `KnownBugPinnedTests` in `test_list_parse.py` pins the current output. Fixing
  it changes those expected values and needs Matt's approval.
- `LIST_MEMBER_OF` uses direct category membership. Entries that sit only in a
  subcategory are removed. This is why the NFL winners category was too narrow.
- Redirects: the parser follows the redirect and reports the target title. The
  `LIST_SOURCES`, `LIST_MEMBER_OF`, and `LIST_STRATEGY` keys must match the title typed
  in `--list`, not the redirect target.
- Table cells that wrap onto lines without a leading `|` are read as data under `all`
  and are not read at all under `row_subject` if they are the only links in a row.
- Lists that are prose paragraphs (no bullets, no tables) produce no entries.
- The parser does not read Wikidata. Person lists with no usable category may need a
  Wikidata approach later.

## 8. Rules

- Never commit API keys, personal details, or raw Wikipedia dumps. Trimmed fixtures
  are fine.
- The dry run never writes to `facts.json` or the candidates file.
- Do not change content filters (`BANNED_PATTERNS`) in list work; flag problems in the
  dry run instead.
