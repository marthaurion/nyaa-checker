"""The synopsis shown on catalog cards."""
import unittest

from nyaa_checker.anime.report import _synopsis


class SynopsisTest(unittest.TestCase):
    def test_full_text_with_paragraphs(self):
        long = "word " * 300
        self.assertEqual(_synopsis(f"<i>First</i> line.<br><br>\n\n{long}<br>\n<BR />End"),
                         f"First line.\n\n{long.strip()}\n\nEnd")

    def test_single_break_is_kept(self):
        self.assertEqual(_synopsis("One<br>\nTwo<br>Three"), "One\nTwo\nThree")

    def test_no_synopsis(self):
        self.assertEqual(_synopsis(None), "")


if __name__ == "__main__":
    unittest.main()
