"""Clicks the external application notice in a local copy of LinkedIn's structure."""

import threading
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from selenium import webdriver
from selenium.common.exceptions import WebDriverException

from pages.job_search_page import JobSearchPage

FIXTURE = (Path(__file__).parent / "fixtures" / "offsite_notice.html").resolve().as_uri()


class OffsiteNoticeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        try:
            cls.driver = webdriver.Chrome(options=options)
        except WebDriverException as error:
            raise unittest.SkipTest(f"Chrome indisponível: {error.msg}")
        cls.addClassCleanup(cls.driver.quit)

    def setUp(self):
        self.driver.get(FIXTURE)
        self.page = JobSearchPage.__new__(JobSearchPage)
        self.page.driver, self.page.status_queue, self.page.stop_event = self.driver, Queue(), threading.Event()

    def _answer(self):
        return self.driver.execute_script("return [window.answer || null, window.wrong || false]")

    def test_clicks_only_the_application_yes(self):
        self.assertTrue(self.page._confirm_offsite_application("123"))
        self.assertEqual(self._answer(), ["sim", False])

    def test_does_not_confirm_another_vacancy(self):
        find = self.page._find_offsite_yes
        with patch.object(self.page, "_find_offsite_yes", lambda job_id, timeout: find(job_id, 0), create=True):
            self.assertFalse(self.page._confirm_offsite_application("999"))
        self.assertEqual(self._answer(), [None, False])

    def test_old_layout_still_works(self):
        self.driver.execute_script("notice.remove(); old.hidden = false")
        self.assertTrue(self.page._confirm_offsite_application("123"))
        self.assertEqual(self._answer(), ["antigo", False])


if __name__ == "__main__":
    unittest.main()
