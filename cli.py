"""Command-line entry point for generate_rewrites.py.

Argument parsing and dispatch only. The cmd_* functions and validate_config live in
commands.py. Run the tool as `python3 generate_rewrites.py ...`, as before.
"""
import argparse
import os
import sys

import generate_rewrites as gr
from gemini import DEFAULT_FALLBACK_MODEL, DEFAULT_MODEL
from commands import (
    cmd_approve,
    cmd_assign_categories,
    cmd_batch_report,
    cmd_cache_status,
    cmd_generate,
    cmd_list,
    cmd_reject,
    validate_config,
)
from categories import slug_arg
from generate_rewrites import DEFAULT_BATCH_CHARS, DEFAULT_BATCH_SIZE


def main():
    p = argparse.ArgumentParser(description=gr.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--review", default="review/candidates.json")
    common.add_argument("--facts", default="facts.json")

    g = sub.add_parser("generate", parents=[common])
    g.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"))
    src = g.add_mutually_exclusive_group(required=False)
    src.add_argument("--titles", help="file with 'Title<TAB>category' per line "
                                      "(a line with no tab uses --fact-category)")
    src.add_argument("--category", help="Wikipedia category, e.g. 'Category:Popes'; "
                                        "fact category comes from CATEGORY_SOURCES; --fact-category only confirms it")
    src.add_argument("--pageviews-month", help="completed month, YYYY-MM; needs --fact-category")
    src.add_argument("--list", help="Wikipedia list page title, e.g. 'List of British monarchs'. "
                                    "The category comes from LIST_SOURCES; --fact-category is "
                                    "needed for a list that is not registered there")
    g.add_argument("--fact-category", type=slug_arg,
                   help="category for every title from --category, --pageviews-month, "
                        "or a --titles line with no tab. On its own (no source flag) it selects "
                        "every page in that fact category's CATEGORY_SOURCES (add --subcategories for subcategories too)")
    g.add_argument("--new-category", action="store_true",
                   help="allow a fact category that is not in categories.py. Nothing is added to "
                        "categories.py; the name is carried on the candidates and facts")
    g.add_argument("--subcategories", action="store_true",
                   help="fact-category runs and --category: also read subcategories, "
                        "down to --depth if given (default: off, read only the listed categories)")
    g.add_argument("--depth", type=int, default=None,
                   help="subcategory levels to walk, for fact-category runs and --category "
                        "(default: all levels with --subcategories, otherwise 0; giving --depth "
                        "turns the walk on)")
    g.add_argument("--max-categories", type=int, default=100,
                   help="fact-category runs only: stop the category walk after this many "
                        "categories (default 100; 0 = no cap). Breadth-first, so the cap keeps "
                        "the top levels first.")
    g.add_argument("--limit", type=int, default=None,
                   help="max articles to process (default: 100 for --titles, --category, "
                        "--pageviews-month; no limit for a fact-category run). For --category and "
                        "fact-category runs, a random sample of this many unprocessed articles "
                        "is taken when the category is bigger")
    g.add_argument("--seed", type=int, default=None,
                   help="seed for the random sample of a --category or fact-category run, so a "
                        "run can be repeated. Omit it for a fresh sample; the seed used is printed "
                        "and logged either way")
    g.add_argument("--dry-run", action="store_true",
                   help="--list: read the list and check its links, then print the plan. "
                        "--category and fact-category runs: print the articles (and the sample) "
                        "that would be processed. No article text, no Gemini calls, facts.json "
                        "and candidates untouched")
    g.add_argument("--model", default=DEFAULT_MODEL)
    g.add_argument("--fallback-model", default=DEFAULT_FALLBACK_MODEL,
                   help="tried once per batch if --model fails (quota or 503). "
                        "Pass '' to disable.")
    g.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                   help=f"most articles per Gemini request (default {DEFAULT_BATCH_SIZE})")
    g.add_argument("--batch-chars", type=int, default=DEFAULT_BATCH_CHARS,
                   help=f"article text per Gemini request; articles are added in order until "
                        f"the next would exceed this (default {DEFAULT_BATCH_CHARS:,})")
    g.add_argument("--delay", type=float, default=1.0, help="seconds between Wikipedia requests")
    g.add_argument("--llm-delay", type=float, default=13.0,
                   help="seconds between Gemini requests (default 13: free tier allows 5 RPM)")
    g.add_argument("--raw-dir", default="raw")
    g.add_argument("--refetch", action="store_true",
                   help="ignore raw/articles/ and raw/categories/ caches and fetch from Wikipedia again")
    g.set_defaults(func=cmd_generate)

    l = sub.add_parser("list", parents=[common])
    l.add_argument("--status", choices=["pending", "approved", "rejected"], default="pending")
    l.add_argument("--count", action="store_true")
    l.set_defaults(func=cmd_list)

    a = sub.add_parser("approve", parents=[common])
    a.add_argument("ids", nargs="*")
    a.add_argument("--all", action="store_true", help="approve every pending candidate")
    a.add_argument("--max-per-category", type=int, default=None,
                   help="stop approving a category once facts.json has this many of it")
    a.add_argument("--fact", default=None,
                   help="approve ONE pending candidate with this replacement fact text. The text is "
                        "checked against the candidate's source sentence and cached article. The "
                        "original text is kept in original_fact.")
    a.add_argument("--allow-year", action="store_true",
                   help="with --fact: allow one 'as of YEAR' qualifier the source sentence lacks")
    a.add_argument("--raw-dir", default="raw", help="where the article cache lives (for --fact checks)")
    a.set_defaults(func=cmd_approve)

    ac = sub.add_parser("assign-categories", parents=[common],
                        help="fill in missing categories from Wikipedia (no Gemini calls)")
    ac.add_argument("--file", action="append", required=True,
                    help="candidates or facts file to update (repeat for several)")
    ac.add_argument("--contact", default=os.environ.get("WIKI_CONTACT"))
    ac.add_argument("--delay", type=float, default=1.0)
    ac.add_argument("--write", action="store_true", help="save changes (default: dry run)")
    ac.set_defaults(func=cmd_assign_categories)

    r = sub.add_parser("reject", parents=[common])
    r.add_argument("ids", nargs="*")
    r.add_argument("--all", action="store_true", help="reject every pending candidate")
    r.set_defaults(func=cmd_reject)

    cs = sub.add_parser("cache-status", parents=[common],
                        help="count cached articles with no successful Gemini run, by category")
    cs.add_argument("--raw-dir", default="raw")
    cs.set_defaults(func=cmd_cache_status)

    br = sub.add_parser("batch-report", parents=[common],
                        help="Gemini success rate by batch prompt size, from raw/api-log.jsonl")
    br.add_argument("--raw-dir", default="raw")
    br.set_defaults(func=cmd_batch_report)

    try:
        validate_config()
    except ValueError as exc:
        sys.exit(f"Config error: {exc}")
    args = p.parse_args()
    rc = args.func(args)
    sys.exit(rc or 0)

