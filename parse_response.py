"""Read the article list out of a Gemini response.

The prompt asks for {"articles": [...]}. Responses that differ slightly from that
(a bare list, a code fence, a short preamble, another key name) are still parsed.
Pure functions: no network, no files.
"""
import json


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


def parse_articles_response(text):
    """Return (articles, note). note is "" when the response had the expected shape,
    otherwise a short description of what was different. Raises ValueError with a
    specific message when no article list can be found."""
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
    raise ValueError("no article list found (" + "; ".join(tried) + ")")
