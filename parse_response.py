"""Read the article list out of a Gemini response.

The prompt asks for {"articles": [...]}. Responses that differ slightly from that
(a bare list, a code fence, a short preamble, another key name) are still parsed.
A reply cut off mid-list (finish=STOP but not valid JSON) raises TruncatedResponseError,
which carries the complete article objects that were before the cut.
Pure functions: no network, no files.
"""
import json


class TruncatedResponseError(ValueError):
    """The reply looks cut off. `articles` holds the complete article dicts before the cut."""

    def __init__(self, message, articles):
        super().__init__(message)
        self.articles = articles


def _articles_from(data):
    """Return the list of article dicts found in parsed JSON, or None if there is none."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        arts = data.get("articles")
        if isinstance(arts, list):
            return [x for x in arts if isinstance(x, dict)]
        # Another key name: accept the one list whose items look like articles.
        found = [v for v in data.values()
                 if isinstance(v, list) and v and all(isinstance(x, dict) and "id" in x for x in v)]
        if len(found) == 1:
            return found[0]
        if "id" in data and "facts" in data:  # a single article object
            return [data]
    return None


def _strip_code_fence(text):
    s = text.strip()
    if not s.startswith("```"):
        return None
    lines = s.split("\n")[1:]  # drop the opening fence line
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines)


def _outer_json_span(text):
    """Text from the first { or [ to the last } or ], for a response with a preamble."""
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    ends = [i for i in (text.rfind("}"), text.rfind("]")) if i >= 0]
    if not starts or not ends or max(ends) <= min(starts):
        return None
    return text[min(starts):max(ends) + 1]


def salvage_complete_articles(text):
    """Complete article objects from the start of a reply that was cut off.

    Reads the articles array one whole object at a time and stops at the first object that
    does not parse. A partly written object is never used. Returns None when the text does
    not look like a JSON reply at all."""
    s = text.strip()
    if not s or s[0] not in "{[":
        return None
    decoder = json.JSONDecoder()
    if s[0] == "[":
        start = 0
    else:
        key = s.find('"articles"')
        if key < 0:
            return None
        start = s.find("[", key)
        if start < 0:
            return None
    out = []
    i = start + 1
    while True:
        while i < len(s) and s[i] in " ,\n\r\t":
            i += 1
        if i >= len(s) or s[i] == "]":
            break
        try:
            obj, i = decoder.raw_decode(s, i)
        except ValueError:
            break  # the cut: this object and anything after it is not used
        if isinstance(obj, dict) and "id" in obj:
            out.append(obj)
    return out


def parse_articles_response(text):
    """Return (articles, note). note is "" when the response had the expected shape,
    otherwise a short description of what was different. Raises ValueError with a
    specific message when no article list can be found. Raises TruncatedResponseError
    (a ValueError) when the reply is cut off; its .articles are the complete ones."""
    tried = []
    attempts = [("as sent", text), ("code fence removed", _strip_code_fence(text)),
                ("outer JSON span", _outer_json_span(text))]
    for label, candidate in attempts:
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
        except ValueError as exc:
            tried.append(f"{label}: not JSON ({exc})")
            continue
        articles = _articles_from(data)
        if articles is not None:
            if label == "as sent" and isinstance(data, dict):
                if "articles" in data:
                    return articles, ""
                return articles, "article list under a different key"
            if label == "as sent":
                return articles, f"top-level {type(data).__name__}, expected an object"
            return articles, f"accepted after {label}"
        tried.append(f"{label}: parsed as {type(data).__name__} with no article list")
    salvaged = salvage_complete_articles(text)
    if salvaged is not None and salvaged:
        raise TruncatedResponseError(
            "no article list found (" + "; ".join(tried) + f"; reply looks cut off, "
            f"{len(salvaged)} complete article(s) before the cut)", salvaged)
    if salvaged is not None:
        raise TruncatedResponseError(
            "no article list found (" + "; ".join(tried) + "; reply looks cut off, "
            "no complete article before the cut)", [])
    raise ValueError("no article list found (" + "; ".join(tried) + ")")


def batch_marking(batch_titles, responded, truncated):
    """Decide what a finished batch does to processed.json.

    Returns (mark_processed, unfinished). For a complete reply, every article in the batch is
    marked processed, as before (an article the model left out gets a skip reason and is not
    retried). For a truncated reply, only articles that got a response are marked; the rest
    are returned as unfinished, to be retried or left for a later run."""
    responded = set(responded)
    if not truncated:
        return list(batch_titles), []
    mark = [t for t in batch_titles if t in responded]
    unfinished = [t for t in batch_titles if t not in responded]
    return mark, unfinished
