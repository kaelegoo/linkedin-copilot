import unittest

from browser.driver_factory import _linkedin_handles


class TabSelectionTests(unittest.TestCase):
    TARGETS = [
        {"id": "A", "url": "https://example.com/?next=linkedin.com"},
        {"id": "B", "url": "https://www.linkedin.com/jobs/"},
    ]

    def test_picks_the_linkedin_tab_in_both_handle_formats(self):
        self.assertEqual(_linkedin_handles(self.TARGETS, ["gemini", "A", "B"]), ["B"])
        self.assertEqual(_linkedin_handles(self.TARGETS, ["CDwindow-A", "CDwindow-B"]), ["CDwindow-B"])

    def test_ignores_other_sites_and_panels(self):
        self.assertEqual(_linkedin_handles(self.TARGETS[:1], ["gemini", "A"]), [])


if __name__ == "__main__":
    unittest.main()
