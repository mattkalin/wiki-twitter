import json
import unittest

from parse_response import parse_articles_response

ART = {"id": "invented-one", "facts": [{"fact": "Invented fact one.", "source_sentence": "Invented source one."}],
       "skipped_reason": None}
OBJ = json.dumps({"articles": [ART]})
LIST = json.dumps([ART])


class ParseArticlesResponse(unittest.TestCase):
    def test_expected_object_has_no_note(self):
        arts, note = parse_articles_response(OBJ)
        self.assertEqual(arts, [ART])
        self.assertEqual(note, "")

    def test_bare_list_is_accepted_with_note(self):
        arts, note = parse_articles_response(LIST)
        self.assertEqual(arts, [ART])
        self.assertIn("list", note)
        self.assertIn("expected an object", note)

    def test_code_fence_is_removed(self):
        arts, note = parse_articles_response("```json\n" + OBJ + "\n```")
        self.assertEqual(arts, [ART])
        self.assertIn("code fence", note)

    def test_preamble_is_skipped(self):
        arts, note = parse_articles_response("Here is the JSON:\n" + LIST + "\nDone.")
        self.assertEqual(arts, [ART])
        self.assertIn("outer JSON span", note)

    def test_other_key_name_with_article_list(self):
        arts, note = parse_articles_response(json.dumps({"items": [ART]}))
        self.assertEqual(arts, [ART])
        self.assertEqual(note, "article list under a different key")

    def test_single_article_object_is_wrapped(self):
        arts, _ = parse_articles_response(json.dumps(ART))
        self.assertEqual(arts, [ART])

    def test_non_dict_items_are_dropped(self):
        arts, _ = parse_articles_response(json.dumps([ART, "stray", 3]))
        self.assertEqual(arts, [ART])

    def test_empty_list_is_no_articles_not_an_error(self):
        arts, note = parse_articles_response("[]")
        self.assertEqual(arts, [])
        self.assertIn("list", note)

    def test_garbage_raises_specific_error(self):
        with self.assertRaises(ValueError) as cm:
            parse_articles_response("Sorry, I cannot help with that.")
        self.assertIn("no article list found", str(cm.exception))

    def test_object_without_article_list_raises(self):
        with self.assertRaises(ValueError) as cm:
            parse_articles_response(json.dumps({"status": "ok"}))
        self.assertIn("parsed as dict with no article list", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
