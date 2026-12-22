# Wikipedia Fun Facts

A feed of short, fun facts drawn from Wikipedia and shown as cards, in the style of a social media feed. The facts are written to be read by all ages.

**Live site:** https://mattkalin.github.io/wiki-twitter/

## What it is

Wikipedia is full of surprising details, but most articles are too long or too dense for a quick read. This project pulls facts from Wikipedia articles, turns them into short standalone sentences, and presents them as cards that are easy to scan. Each fact has a category, so the feed can be grouped by topic.

## How facts are made

1. **Source.** Article text comes from the Wikimedia APIs, not from scraped web pages. Articles are chosen from Wikipedia categories and list pages.
2. **Generation.** Google Gemini reads the article text and writes short candidate facts. Each candidate keeps a link back to its source sentence.
3. **Review.** Each candidate is reviewed before it is published.
4. **Publication.** Only approved facts are added to the data file the site reads. Nothing reaches the live site without an approval step.

## Content principles

- **All ages.** Facts should suit a 4th grade class. Violent, sexual, and drug-related content is left out.
- **Health topics** are limited to non-graphic information.
- **History and war** can be covered as topics, without graphic detail.
- **Accuracy comes from the source.** Each fact is checked against the Wikipedia sentence it came from. 
- **Time-sensitive facts** stay in only while they are accurate as written.

## Project structure

Data files:

- `facts.json`: the approved facts. This is the only data file the site reads.
- `index.html`: the site. It reads `facts.json` and shows the facts as cards.

Command-line tool (`generate_rewrites.py` and its modules):

- `generate_rewrites.py`: the entry point. It holds the pipeline loop and shared helpers, such as `plan_list`, `walk_pairs`, and the run log.
- `cli.py`: argument parsing and dispatch only.
- `commands.py`: the command functions (`cmd_generate`, `cmd_approve`, and the others) and `validate_config()`.
- `gemini.py`: Gemini calls, with retries, backoff, model fallback, and batching.
- `storage.py`: reads and writes `candidates.json`, `facts.json`, and `processed.json`. Writes use a temp file and a rename, so an interrupted write leaves the old file intact.
- `review.py`: approve and reject logic.
- `verify.py`: fact checks against the source sentence. No network and no files.
- `list_parse.py`: turns list-page wikitext into titles. No network and no files. See `LIST_PARSING.md`.
- `wiki_client.py`: Wikimedia URLs, the rate-limited client, and pageview fetching.
- `wiki_selection.py`: title exclusions and title selection from pageviews.
- `notify.py`: a desktop notification when a run ends (macOS only).
- `coverage.py`: a read-only report of cached articles by category.

Configuration:

- `categories.py`: the fact categories the tool accepts.
- `category_sources.py`: which Wikipedia categories feed each fact category.
- `list_sources.py`: which Wikipedia list pages feed each fact category, with optional settings for each list.

Documentation and tests:

- `COMMANDS.md`: the full command reference.
- `LIST_PARSING.md`: notes on how list pages are read.
- `test_*.py`: unit tests.

Older scripts, not part of the pipeline:

- `generate_facts.py`: an older generator that appends straight to `facts.json` without review. Do not use it for new content. `build_us_cities.py` still imports it.
- `build_us_cities.py`: builds the titles file of US cities from MediaWiki. It makes no Gemini requests.

## Running it locally

### Requirements

- Python 3.7.3. The project is designed for Python 3.7.3. Other versions are not tested.
- The `requests` package. Install it with:

  ```
  pip install requests
  ```

### Setup

You need two things before generating facts.

**A Gemini API key.** Set it as an environment variable:

```
export GEMINI_API_KEY=YOUR_KEY_HERE
```

Or save it in a local file at `~/.config/wiki-twitter/gemini-api-key.txt`. The environment variable takes priority if both are set. Never commit your key.

**A contact address for Wikimedia.** The tool sends this with its requests to Wikipedia, so set it as an environment variable:

```
export WIKI_CONTACT=you@example.com
```

You can also pass it with `--contact` on each command.

### Generating candidates

Each command below writes new candidate facts for review. Nothing is published by these commands. Run a command with `--dry-run` where it is available to see the plan first.

Generate from a Wikipedia category, using the sources set in `category_sources.py`:

```
python3 generate_rewrites.py generate --fact-category popes --limit 10
```

Generate from a Wikipedia category you name directly:

```
python3 generate_rewrites.py generate --category "Category:Popes" --fact-category popes --limit 10
```

Generate from a Wikipedia list page:

```
python3 generate_rewrites.py generate --list "List of British monarchs" --dry-run
python3 generate_rewrites.py generate --list "List of British monarchs"
```

Generate from a titles file, where each line is `Title<TAB>category`:

```
python3 generate_rewrites.py generate --titles your-titles.txt
```

Re-running `generate` is safe. Articles that were already processed are skipped.

### Reviewing and approving

```
python3 generate_rewrites.py list                  # show pending candidates
python3 generate_rewrites.py approve ID1 ID2                       # publish specific candidates
python3 generate_rewrites.py reject ID3            # discard a candidate
```

Approve candidates by ID. Check the list first. Approved candidates are added to `facts.json`.

To approve a candidate with reworded text, pass the new text with `--fact`. The new text is checked against the Wikipedia sentence the candidate came from and against the cached article. A four-digit year from 1500 to 2099 that appears as a whole word in the cached article, but not in that sentence, is allowed. It is saved as `context_years` on the entry. Use one candidate per command:

```
python3 generate_rewrites.py approve ID1 --fact "Replacement text that matches the article."
```

For the full list of options, see [COMMANDS.md](COMMANDS.md).

### Adding a category

A new fact category needs no registration to run. Pass `--new-category` with its name the first time (for example `--fact-category monarchs-of-mars --new-category`). The run prints a `NEW category` line, and the name is carried on the candidates and facts. Nothing is written to `categories.py`.

- Names must be lowercase letters, digits and hyphens. A name close to an existing one (such as `popess` for `popes`) is refused, unless `NEAR_MATCH_POLICY` in `categories.py` is set to `warn`.
- To make a name known, so later runs don't need the flag, add it to `ALLOWED_CATEGORIES` in `categories.py` by hand.
- For a fact-category-only run, add its Wikipedia sources to `CATEGORY_SOURCES` in `category_sources.py`, or its list pages to `LIST_SOURCES` in `list_sources.py`.
- `--category` also accepts an English Wikipedia category URL.
3. Run `--dry-run` and check the results before generating.

## Running the tests

```
python3 -m unittest -v
```

This runs every `test_*.py` module.

## Contributing and feedback

TODO: add how to reach the maintainer or open an issue, if desired.

## License

TODO: license not yet decided. Do not treat the content or code as licensed for reuse until this section is updated.

## Credits

- Article text from [Wikipedia](https://www.wikipedia.org/) and the [Wikimedia](https://www.wikimedia.org/) APIs. TODO: confirm attribution wording and the license statement for Wikipedia text.
- Fact candidates generated with [Google Gemini](https://ai.google.dev/).
