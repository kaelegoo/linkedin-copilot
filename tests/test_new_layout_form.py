"""Runs the form code against a local copy of the new layout's structure in headless Chrome."""

import threading
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.support.ui import WebDriverWait

from pages.application_modal import ApplicationModal
from pages.job_search_page import JobSearchPage
from services import answer_memory

FIXTURE = (Path(__file__).parent / "fixtures" / "new_layout_form.html").resolve().as_uri()


class NewLayoutFormTests(unittest.TestCase):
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
        self.status = Queue()
        pause = threading.Event()
        pause.set()
        with patch.object(answer_memory, "load", return_value=({"Possui inglês avançado?": "Sim"}, frozenset())):
            self.modal = ApplicationModal(self.driver, self.status, Queue(), pause, threading.Event(), {})
        self.modal._ask_ai = lambda *args: ""
        self.asked = []
        self.modal._ask_user = lambda question, options, kind, *rest: self.asked.append((question, options, kind)) or "5"
        self.modal._remember_answers = lambda learned: None
        self.modal._save_debug_html = lambda *args: ""

    def _assert_sent(self):
        self.assertEqual(self.driver.execute_script("return window.answers"), {"yes": True, "years": "5", "cv": True})
        self.assertEqual(self.asked, [("Há quantos anos você já usa Python no trabalho?", [], "numeric"), ("LinkedIn profile", [], "text")])

    def test_walks_every_step_even_when_the_form_opens_late(self):
        self.driver.execute_script("start(steps, 1200)")
        self.assertEqual(self.modal.process_application(""), "SUCCESS", list(self.status.queue))
        self._assert_sent()

    def test_single_page_form_is_answered_before_submitting(self):
        self.driver.execute_script("start(single, 0)")
        self.assertEqual(self.modal.process_application(""), "SUCCESS", list(self.status.queue))
        self._assert_sent()

    def test_waits_for_a_form_that_is_drawn_in_pieces(self):
        for flow in ("single", "steps"):
            with self.subTest(flow=flow):
                self.driver.get(FIXTURE)
                self.asked.clear()
                self.driver.execute_script(f"window.inPieces = true; start({flow}, 0)")
                self.assertEqual(self.modal.process_application(""), "SUCCESS", list(self.status.queue))
                self._assert_sent()

    def test_status_on_the_vacancy_page_also_confirms_the_submission(self):
        self.driver.execute_script("window.statusOnly = true; start(single, 0)")
        self.assertEqual(self.modal.process_application(""), "SUCCESS", list(self.status.queue))

    def test_submission_without_confirmation_is_not_reported_as_sent(self):
        self.driver.execute_script("window.statusOnly = true; state.remove(); window.state = {}; start(single, 0)")
        self.assertEqual(self.modal.process_application(""), "FAIL")
        self.assertTrue(any("Confira em Minhas vagas" in str(item) for item in self.status.queue))

    def test_unfinished_form_is_discarded(self):
        self.driver.execute_script("start(steps, 0)")
        WebDriverWait(self.driver, 3).until(lambda _: self.modal._active_modal())
        page = JobSearchPage.__new__(JobSearchPage)
        page.driver, page.status_queue = self.driver, self.status
        page._close_application_form("about:blank")
        self.assertIsNone(self.modal._active_modal())
        self.assertIn("Candidatura incompleta descartada.", list(self.status.queue))


if __name__ == "__main__":
    unittest.main()
