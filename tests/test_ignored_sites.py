import unittest
from unittest.mock import Mock, patch

from selenium.common.exceptions import NoSuchElementException

import test_all_mode
from pages.job_search_page import JobSearchPage

REDIRECT = "https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fevents-api%2Ebne%2Ecom%2Ebr%2Fapi%3FidVaga%3D1"


class IgnoredSiteTests(unittest.TestCase):
    _card = staticmethod(test_all_mode.EasyPassTests._card)

    def setUp(self):
        test_all_mode.EasyPassTests.setUp(self)
        self.cards[:] = [self.cards[0]]
        self.cards[0].find_element.side_effect = NoSuchElementException("simplificada")
        page = self.page
        page._get_job_count.return_value = 1
        page.driver.window_handles = ["main"]
        page.driver.current_window_handle = "main"
        page.driver.current_url = "https://www.linkedin.com/jobs/search-results/"
        page._closed_notice_in_details = Mock(return_value="")
        page._click_external_apply_button = Mock()
        page._find_clickable_element = Mock(return_value=None)
        page._find_external_destination = Mock(return_value="site")
        page._wait_for_external_tab_close = Mock()
        page._confirm_offsite_application = Mock(return_value=True)
        page._restore_main_window = Mock()
        page._report_skip = Mock()
        page._report_outcome = Mock()

    def _run(self, link, final_url):
        button = Mock()
        button.get_attribute.return_value = link
        self.page._new_details_control = Mock(return_value=(Mock(), button))

        def read(*_):
            self.page.driver.current_url = final_url
        self.page._read_external_posting = Mock(side_effect=read)
        with patch("pages.job_search_page.config.EXTERNAL_IGNORED_SITES", ("bne.com.br",)):
            self.page.process_normal_jobs()

    def test_ignored_site_is_skipped_before_the_click(self):
        self._run(REDIRECT, "")
        self.page._click_external_apply_button.assert_not_called()
        self.page._report_skip.assert_called_once_with("L1", "site externo ignorado: bne.com.br")

    def test_hidden_ignored_site_is_closed_without_confirming(self):
        self._run("https://track.example.com/1", "https://www.bne.com.br/vaga/1")
        self.page.driver.close.assert_called_once_with()
        self.page._restore_main_window.assert_called_with("main")
        self.page._confirm_offsite_application.assert_not_called()
        self.page._report_skip.assert_called_once_with("L1", "site externo ignorado: bne.com.br")

    def test_other_sites_follow_the_normal_flow(self):
        self._run("https://jobs.example.com/1", "https://jobs.example.com/1")
        self.page.driver.close.assert_not_called()
        self.page._report_skip.assert_not_called()
        self.page._confirm_offsite_application.assert_called_once()

    def test_only_the_real_domain_matches(self):
        with patch("pages.job_search_page.config.EXTERNAL_IGNORED_SITES", ("bne.com.br",)):
            for url, expected in (
                (REDIRECT, "bne.com.br"), ("https://www.bne.com.br/x", "bne.com.br"),
                ("https://notbne.com.br/", ""), ("https://example.com/?url=https://bne.com.br", ""), (None, ""),
            ):
                with self.subTest(url=url):
                    self.assertEqual(JobSearchPage._ignored_site(url), expected)


if __name__ == "__main__":
    unittest.main()
