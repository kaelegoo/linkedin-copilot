import unittest
from unittest.mock import Mock

from selenium import webdriver
from selenium.common.exceptions import (
    InvalidSessionIdException, NoSuchElementException, WebDriverException,
)

import test_all_mode
from utils.browser_errors import BrowserClosedError, is_browser_closed
from utils.privacy import sanitize_text


class BrowserClosedTests(unittest.TestCase):
    # Same simulated results page: two link vacancies and two simplified ones.
    setUp = test_all_mode.EasyPassTests.setUp
    _card = staticmethod(test_all_mode.EasyPassTests._card)

    def test_search_stops_at_once_in_both_flows(self):
        for card in self.cards:
            if card.id.startswith("L"):
                card.find_element.side_effect = NoSuchElementException("candidatura simplificada")
        for flow in (
            lambda: self.page.process_easy_apply_jobs("cv.pdf", defer_normal_jobs=True),
            self.page.process_normal_jobs,
        ):
            with self.subTest(flow=flow):
                self.page._easy_handled_ids = set()
                self.page._open_job = Mock(side_effect=InvalidSessionIdException("invalid session id"))
                self.page._report_outcome = Mock()
                with self.assertRaises(BrowserClosedError):
                    flow()
                self.page._open_job.assert_called_once()
                self.assertEqual([call.args[1] for call in self.page._report_outcome.call_args_list], ["interrompida"])

    def test_ordinary_failures_do_not_stop_the_search(self):
        self.assertFalse(is_browser_closed(NoSuchElementException("botão")))
        self.assertFalse(is_browser_closed(ValueError("invalid session id")))

    def test_recognizes_a_browser_that_was_really_closed(self):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        try:
            driver = webdriver.Chrome(options=options)
        except WebDriverException as error:
            self.skipTest(f"Chrome indisponível: {error.msg}")
        self.addCleanup(driver.service.stop)
        try:
            driver.execute_cdp_cmd("Browser.close", {})
        except WebDriverException:
            pass
        with self.assertRaises(Exception) as raised:
            for _ in range(50):
                _ = driver.window_handles
        self.assertTrue(is_browser_closed(raised.exception), raised.exception)
        self.assertNotIn("Stacktrace", sanitize_text(raised.exception))

    def test_driver_internals_are_removed_but_job_text_is_kept(self):
        message = ("Message: invalid session id\n  (Session info: chrome=1.2.3); For documentation on this error, "
                   "please visit: https://www.selenium.dev/x\nStacktrace:\n\tchromedriver!GetHandleVerifier [0x1]\n")
        self.assertEqual(sanitize_text(message), "Message: invalid session id")
        self.assertEqual(sanitize_text("Analisar Stacktrace: Java e Python"), "Analisar Stacktrace: Java e Python")


if __name__ == "__main__":
    unittest.main()
