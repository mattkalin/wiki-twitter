"""Wikipedia HTTP access shared by the pipeline: a rate-limited client, the endpoint
URLs, and the pageviews fetch. Moved out of generate_facts.py (legacy) in step 2 of the
refactor. The client's behaviour is unchanged. Tests replace WikiClient, so no network
is used in the test suite.
"""
import json
import sys
import time
from pathlib import Path

import requests

PAGEVIEWS_URL = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                 "en.wikipedia/all-access/{y}/{m:02d}/all-days")
MEDIAWIKI_URL = "https://en.wikipedia.org/w/api.php"
ARTICLE_URL = "https://en.wikipedia.org/wiki/{}"


class WikiClient:
    def __init__(self, contact: str, delay: float):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = f"FunFactsApp/0.1 ({contact})"
        self.delay = delay
        self._last = 0.0

    def get(self, url, params=None, retries=5):
        for attempt in range(retries):
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                r = self.session.get(url, params=params, timeout=30)
            except requests.RequestException as exc:
                print(f"  network error ({exc}), retrying...", file=sys.stderr)
                time.sleep(2 ** attempt)
                continue

            if r.status_code == 429 or r.status_code >= 500:
                wait_s = int(r.headers.get("Retry-After", 2 ** attempt))
                print(f"  HTTP {r.status_code}, waiting {wait_s}s...", file=sys.stderr)
                time.sleep(wait_s)
                continue
            r.raise_for_status()

            data = r.json()
            if isinstance(data, dict) and data.get("error", {}).get("code") == "maxlag":
                wait_s = int(r.headers.get("Retry-After", 5))
                print(f"  maxlag, waiting {wait_s}s...", file=sys.stderr)
                time.sleep(wait_s)
                continue
            return data
        raise RuntimeError(f"Giving up on {url} after {retries} attempts")


def fetch_pageviews(client, year, month, raw_dir: Path):
    data = client.get(PAGEVIEWS_URL.format(y=year, m=month))
    (raw_dir / f"pageviews-{year}-{month:02d}.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data["items"][0]["articles"]
