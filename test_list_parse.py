"""Direct tests of list_parse.py (pure: no network, no files). Run: python3 -m unittest -v test_list_parse

The last test class pins a KNOWN BUG as current behaviour. It must not change during the refactor.
Any change to it is a behaviour change and needs Matt's approval.
"""
import unittest

import list_parse as lp

BULLETS = """Intro prose [[Not Here]].
* [[Alpha]] and [[beta|Beta]]
* [[alpha]] again
** [[Gamma]]
== See also ==
* [[Delta]]
"""

TABLE_ONE_CELL_PER_LINE = """{| class="wikitable"
! Rank !! Name !! Area
|-
| [[File:Thumb.jpg|thumb|see [[Person Link]]]]
| 1
| [[Lake Superior]]
| [[Canada]]
|-
| [[File:Thumb2.jpg|thumb]]
| 2
| [[Lake Huron]]
| [[Michigan]]
|}"""

ROW_HEADER_PIPE = """{|
|-
| scope="row" | [[Lake Superior]]
| [[Canada]]
|-
| scope="row" | [[Lake Huron]]
| [[Michigan]]
|}"""

ROW_HEADER_BANG = """{|
|-
! scope="row" | [[Lake Superior]]
| [[Canada]]
|-
! scope="row" | [[Lake Huron]]
| [[Michigan]]
|}"""


class BulletAndTextTests(unittest.TestCase):
    def test_bullets_give_titles_in_order_with_prose_and_skipped_sections_excluded(self):
        titles, skips = lp.parse_list_wikitext(BULLETS, "all")
        self.assertEqual(titles, ["Alpha", "Beta", "Gamma"])
        self.assertEqual(skips["link in prose, not a list entry"], 1)
        self.assertEqual(skips["link in a skipped section"], 1)
        self.assertEqual(skips["repeated link"], 1)

    def test_link_target_first_letter_is_capitalised(self):
        titles, _ = lp.parse_list_wikitext("* [[bay]]\n* [[Bay]]\n", "all")
        self.assertEqual(titles, ["Bay"])

    def test_ref_tags_and_comments_are_removed_before_reading(self):
        titles, _ = lp.parse_list_wikitext("* [[A Name]]<ref>[[Ref Link]]</ref><!-- [[Hidden]] -->", "all")
        self.assertEqual(titles, ["A Name"])

    def test_strip_file_links_removes_caption_including_nested_links(self):
        text = "a [[File:X.jpg|thumb|see [[Person]]]] b"
        self.assertNotIn("Person", lp.strip_file_links(text))
        self.assertIn("a", lp.strip_file_links(text))


class TableTests(unittest.TestCase):
    def test_all_strategy_reads_every_article_link_in_table_rows(self):
        titles, _ = lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "all")
        self.assertEqual(titles, ["Lake Superior", "Canada", "Lake Huron", "Michigan"])

    def test_file_caption_links_are_never_entries(self):
        titles, _ = lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "all")
        self.assertNotIn("Person Link", titles)

    def test_cell_strategy_reads_the_numbered_cell(self):
        titles, _ = lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "cell", 3)
        self.assertEqual(titles, ["Lake Superior", "Lake Huron"])

    def test_cell_past_the_row_length_is_counted_not_read(self):
        titles, skips = lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "cell", 9)
        self.assertEqual(titles, [])
        self.assertEqual(skips["table row with fewer than 9 data cells"], 2)

    def test_row_subject_with_pipe_row_header_takes_the_rows_own_link(self):
        titles, _ = lp.parse_list_wikitext(ROW_HEADER_PIPE, "row_subject")
        self.assertEqual(titles, ["Lake Superior", "Lake Huron"])

    def test_row_subject_without_row_header_counts_the_row_as_skipped(self):
        titles, skips = lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "row_subject")
        self.assertEqual(titles, [])
        self.assertEqual(skips["table row without a row header"], 4)


class ArgumentTests(unittest.TestCase):
    def test_unknown_strategy_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown list strategy 'bogus'"):
            lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "bogus")

    def test_cell_strategy_needs_a_cell_number(self):
        with self.assertRaisesRegex(ValueError, "needs a cell number"):
            lp.parse_list_wikitext(TABLE_ONE_CELL_PER_LINE, "cell")


class KnownBugPinnedTests(unittest.TestCase):
    """KNOWN BUG (found in step 4, not fixed: a refactor must not change behaviour).

    In row_subject, a row whose header is a '!' line (`! scope="row" | [[Name]]`) loses that
    header's link: the parser filters out '!' lines before reading links, so the entry becomes
    the first LINK IN THE DATA CELLS. The documented rule (LIST_PARSING.md section 2) says the
    row header's link is the entry. The '|'-style header works (see ROW_HEADER_PIPE above).

    These tests pin the current (wrong) output. When Matt approves a fix, change the expected
    values here in the same commit, and say so in the commit message.
    """

    def test_known_bug_bang_row_header_name_is_dropped_current_output(self):
        titles, _ = lp.parse_list_wikitext(ROW_HEADER_BANG, "row_subject")
        self.assertEqual(titles, ["Canada", "Michigan"])  # expected per docs: Lake Superior, Lake Huron

    def test_known_bug_bang_row_header_is_not_counted_as_other_link(self):
        _, skips = lp.parse_list_wikitext(ROW_HEADER_BANG, "row_subject")
        self.assertEqual(skips["other links in an entry row"], 0)


if __name__ == "__main__":
    unittest.main()
