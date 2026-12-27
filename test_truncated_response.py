"""Characterization of a Gemini response cut off mid-object (finish=STOP, not valid JSON).

Seen in a live run: 19 articles were sent, the reply had 3 complete article objects and
then stopped inside the fourth. The parser must reject it (no partial guessing), and the
batch must be left unprocessed. Fixture text is invented.
"""
import json
import unittest

from parse_response import parse_articles_response

FACT = {"fact": "Invented fact one.", "source_sentence": "Invented source one."}


def _article(n):
    return {"id": "invented-%d" % n, "facts": [dict(FACT, fact="Invented fact %d." % n)],
            "skipped_reason": None}


FULL = json.dumps({"articles": [_article(1), _article(2), _article(3)]})
# Same shape as the live failure: the fourth object is cut after a complete string value,
# with no closing brace, no closing bracket, and no closing of the outer object.
TRUNCATED = FULL[:-2] + ', {"id": "invented-4", "facts": [{"fact": "Invented fact 4.", ' \
            '"source_sentence": "Invented source 4."}'


class TruncatedResponse(unittest.TestCase):
    def test_control_complete_object_parses(self):
        arts, note = parse_articles_response(FULL)
        self.assertEqual(len(arts), 3)
        self.assertEqual(note, "")

    def test_truncated_output_is_rejected_not_partly_parsed(self):
        with self.assertRaises(ValueError) as cm:
            parse_articles_response(TRUNCATED)
        msg = str(cm.exception)
        self.assertIn("no article list found", msg)
        # The same two attempts as the live log: as sent fails at the end of the text,
        # and the outer span fails at the last complete object.
        self.assertIn("as sent: not JSON (Expecting ',' delimiter", msg)
        self.assertIn("outer JSON span: not JSON (Expecting ',' delimiter", msg)

    def test_truncation_is_the_cause_not_content(self):
        # Closing the open structure by hand makes it valid, so the failure is missing
        # closers, not an invalid character inside a string.
        closed = TRUNCATED + "]}]}"  # facts list, article object, articles list, top object
        self.assertTrue(json.loads(closed))  # parses; a repair would still need verification

    def test_complete_prefix_holds_three_objects(self):
        # Where the cut happens: three full article objects are recoverable by position.
        decoder = json.JSONDecoder()
        i = TRUNCATED.find("[") + 1
        count = 0
        while True:
            while i < len(TRUNCATED) and TRUNCATED[i] in " ,\n\r\t":
                i += 1
            try:
                _, i = decoder.raw_decode(TRUNCATED, i)
            except ValueError:
                break
            count += 1
        self.assertEqual(count, 3)


if __name__ == "__main__":
    unittest.main()
