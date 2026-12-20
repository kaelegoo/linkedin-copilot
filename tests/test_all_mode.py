import threading
import unittest
from queue import Queue
from unittest.mock import Mock, patch

from bot.linkedin_bot import LinkedinBot
from pages.job_search_page import JobSearchPage


class AllModeFlowTests(unittest.TestCase):
    def _run(self, easy_results, mode="all", pages=1):
        bot = LinkedinBot.__new__(LinkedinBot)
        bot.driver = Mock(current_url="https://www.linkedin.com/jobs/")
        bot.status_queue = Queue()
        bot.application_mode = mode
        bot._is_logged_in = Mock(return_value=True)
        calls = []
        page = bot.job_search_page = Mock()
        results = iter(easy_results)
        page.process_easy_apply_jobs.side_effect = lambda *a, **k: calls.append("easy") or next(results)
        page.process_normal_jobs.side_effect = lambda: calls.append("link")
        remaining = iter([True] * (pages - 1) + [False])
        page.go_to_next_page.side_effect = lambda: calls.append("next") or next(remaining)
        with patch("bot.linkedin_bot.config.validate_runtime_config"), patch("bot.linkedin_bot.config.ensure_runtime_dirs"):
            bot.run()
        return calls

    def test_finishes_easy_jobs_before_links_on_every_page(self):
        calls = self._run(["PAGE_RELOADED", "PAGE_RELOADED", "PROCESSED", "PROCESSED"], pages=2)
        self.assertEqual(calls, ["easy", "easy", "easy", "link", "next", "easy", "link", "next"])

    def test_limit_processes_links_once_per_page(self):
        self.assertEqual(self._run(["LIMIT_REACHED"], pages=2), ["easy", "link", "next", "link", "next"])

    def test_easy_mode_never_opens_links(self):
        self.assertEqual(self._run(["PAGE_RELOADED", "PROCESSED"], mode="easy"), ["easy", "easy", "next"])


class EasyPassTests(unittest.TestCase):
    """The page holds: link, simplified, link, simplified."""

    def setUp(self):
        page = self.page = JobSearchPage.__new__(JobSearchPage)
        page.driver = Mock()
        page.status_queue = Queue()
        page.answer_queue = Queue()
        page.stop_event = threading.Event()
        page.pause_event = threading.Event()
        page.pause_event.set()
        page.answers, page.applied_job_ids, page.location_keywords = {}, [], []
        page.work_type = "Todas"
        page._easy_handled_ids = set()
        page.report_store = Mock(records={})
        page._get_job_count = Mock(return_value=4)
        page._wait_between_jobs = Mock()
        page._highlight_element = Mock(return_value=None)
        page._start_vacancy_report = Mock(side_effect=lambda card: card.id)
        page._card_job_id = lambda card: card.id
        page._card_is_applied = lambda card: False
        page._card_location = lambda card: "Goiânia"
        page._job_title = lambda card: card.id
        page._is_job_relevant = Mock(return_value=True)
        page._save_applied_job = Mock()
        page._open_job = Mock(return_value=(Mock(), ""))
        page._close_application_form = Mock()
        page._capture_job_description = Mock()
        page.wait = Mock()
        self.cards = [self._card("L1", False), self._card("S1", True), self._card("L2", False), self._card("S2", True)]
        page.driver.find_elements.return_value = self.cards

    @staticmethod
    def _card(job_id, easy):
        card = Mock(text="vaga")
        card.id = job_id
        card.find_elements.return_value = [Mock()] if easy else []
        return card

    def _pass(self, *results):
        with patch("pages.job_search_page.ApplicationModal") as modal:
            modal.return_value.process_application.side_effect = results
            return self.page.process_easy_apply_jobs("cv.pdf", defer_normal_jobs=True)

    def _opened(self):
        return [call.args[0] for call in self.page._open_job.call_args_list]

    def test_simplified_jobs_after_a_link_job_are_processed(self):
        self.assertEqual(self._pass("SUCCESS"), "PAGE_RELOADED")
        self.assertEqual(self._pass("SUCCESS"), "PAGE_RELOADED")
        self.assertEqual(self._pass(), "PROCESSED")
        self.assertEqual(self._opened(), ["S1", "S2"])

    def test_missing_work_type_on_card_is_checked_in_the_details(self):
        self.page.work_type = "Presencial"
        for chip, opened_form, reason in (
            ("Presencial", True, None), ("Híbrido", False, "modalidade fora do filtro: Híbrido"),
        ):
            with self.subTest(chip=chip):
                self.page._easy_handled_ids = {"S2"}
                self.page._report_skip = Mock()
                panel = Mock(text=f"Analista\n{chip}\nTempo integral\nTrabalho remoto eventual em alguns projetos")
                self.page.driver.find_elements.side_effect = (
                    lambda by, selector: [panel] if selector == self.page.JOB_DETAILS_PANEL[1] else self.cards
                )
                self.page._open_job.return_value[0].click.reset_mock()
                self._pass("FAIL")
                self.assertEqual(self.page._open_job.return_value[0].click.called, opened_form)
                if reason:
                    self.page._report_skip.assert_called_once_with("S1", reason)

    def test_failed_application_is_not_retried_after_reload(self):
        self.assertEqual(self._pass("FAIL", "SUCCESS"), "PAGE_RELOADED")
        self.assertEqual(self._pass(), "PROCESSED")
        self.assertEqual(self._opened(), ["S1", "S2"])

    def test_link_jobs_wait_for_the_link_pass_and_handled_ones_keep_their_report(self):
        self._pass("FAIL", "FAIL")
        reported = [call.args[0].id for call in self.page._start_vacancy_report.call_args_list]
        self.assertEqual(reported, ["S1", "S2"])
        self.page._start_vacancy_report.reset_mock()
        self.page._is_job_relevant.return_value = False
        self.page.process_normal_jobs()
        reported = [call.args[0].id for call in self.page._start_vacancy_report.call_args_list]
        self.assertEqual(reported, ["L1", "L2"])


if __name__ == "__main__":
    unittest.main()
