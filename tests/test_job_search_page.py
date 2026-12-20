import tempfile
import unittest
import threading
from pathlib import Path
from queue import Queue
from unittest.mock import Mock
from selenium import webdriver
from selenium.common.exceptions import ElementClickInterceptedException, NoSuchElementException, StaleElementReferenceException, TimeoutException, WebDriverException

from pages.job_search_page import JobSearchPage


class _Element:
    def __init__(self, label=None, displayed=True):
        self.label = label
        self.displayed = displayed

    def get_attribute(self, name):
        return self.label if name == "aria-label" else None

    def find_elements(self, by, selector):
        if selector == "[aria-label]" and self.label:
            return [self]
        if selector.startswith("button#jobs-apply-button-id"):
            return [_Element(displayed=True)]
        return []

    def is_displayed(self):
        return self.displayed


class ExternalJobDetailsTests(unittest.TestCase):
    def test_refreshes_job_card_by_stable_job_id(self):
        page = JobSearchPage.__new__(JobSearchPage)
        stale_card = Mock()
        stale_card.get_attribute.return_value = "old"
        current_card = Mock()
        current_card.get_attribute.return_value = "4477723228"
        page.driver = Mock()
        page.driver.find_elements.return_value = [stale_card, current_card]

        self.assertIs(page._refresh_job_card("4477723228", 0), current_card)

    def test_card_click_reacquires_after_stale_reference(self):
        page = JobSearchPage.__new__(JobSearchPage)
        old_card, current_card, clickable = Mock(), Mock(), Mock()
        old_card.get_attribute.side_effect = StaleElementReferenceException("redraw")
        current_card.get_attribute.return_value = "4477723228"
        current_card.find_element.return_value = clickable
        page.driver = Mock()
        page.driver.find_elements.return_value = [old_card, current_card]

        page._click_job_card("4477723228", 0)

        clickable.click.assert_called_once_with()

    def test_clicks_yes_when_offsite_confirmation_is_available(self):
        page = JobSearchPage.__new__(JobSearchPage)
        button = object()
        page.status_queue = Mock()
        page.driver = Mock()
        page.driver.find_element.side_effect = NoSuchElementException("banner closed")
        page._find_clickable_element = Mock(return_value=button)
        page._click_external_apply_button = Mock()

        self.assertTrue(page._confirm_offsite_application())
        page._find_clickable_element.assert_called_once_with(page.OFFSITE_APPLY_CONFIRMATION_YES, 12)
        page._click_external_apply_button.assert_called_once_with(button)

    def test_reports_when_offsite_confirmation_does_not_appear(self):
        page = JobSearchPage.__new__(JobSearchPage)
        page.status_queue = Mock()
        page._find_clickable_element = Mock(return_value=None)
        page._click_external_apply_button = Mock()

        self.assertFalse(page._confirm_offsite_application())
        page._click_external_apply_button.assert_not_called()

    def test_wait_accepts_nested_title_label_on_details_panel(self):
        title = _Element("Candidatar-se à vaga de Assistente TI - Goiânia GO no site da empresa")

        class Job:
            def get_attribute(self, name):
                return None

            def find_element(self, by, selector):
                return _Element("Assistente  TI - Goiânia GO with verification")

        panel = _Element()
        panel.find_elements = lambda by, selector: (
            [title] if selector == "[aria-label]" else [_Element()] if selector.startswith("button#jobs-apply-button-id") else []
        )

        class Driver:
            def find_elements(self, by, selector):
                return [panel] if selector == ".jobs-search__job-details--wrapper" else []

        page = JobSearchPage.__new__(JobSearchPage)
        page.driver = Driver()
        self.assertIs(page._wait_for_job_details(Job()), panel)

    def test_external_tab_monitor_does_not_switch_focus(self):
        class Driver:
            switch_to = None

            def __init__(self):
                self.reads = 0

            @property
            def window_handles(self):
                self.reads += 1
                return ["main", "apply"] if self.reads == 1 else ["main"]

        class FocusGuard:
            def window(self, handle):
                raise AssertionError("monitor must not change browser focus")

        page = JobSearchPage.__new__(JobSearchPage)
        page.driver = Driver()
        page.driver.switch_to = FocusGuard()
        page.stop_event = threading.Event()
        page.pause_event = threading.Event()
        page.status_queue = Queue()
        page._wait_for_external_tab_close("apply", "main")
        self.assertTrue(page.pause_event.is_set())

    def test_external_tab_discovery_does_not_switch_focus(self):
        class Driver:
            window_handles = ["main", "apply"]
            switch_to = None

        class FocusGuard:
            def window(self, handle):
                raise AssertionError("discovery must not change browser focus")

        page = JobSearchPage.__new__(JobSearchPage)
        page.driver = Driver()
        page.driver.switch_to = FocusGuard()
        self.assertEqual(page._find_external_destination("main", "main", timeout=0.1), "apply")
        page.driver.window_handles = ["main", "apply", "gemini"]
        self.assertEqual(
            page._find_external_destination("main", "main", timeout=0.1, tabs_before=["main", "gemini"]), "apply")

    def test_card_click_falls_back_when_a_fixed_bar_covers_it(self):
        page = JobSearchPage.__new__(JobSearchPage)
        page.driver = Mock()
        card = Mock()
        target = card.find_element.return_value
        target.click.side_effect = ElementClickInterceptedException("covered")
        page._refresh_job_card = Mock(return_value=card)
        page._click_job_card("1", 0)
        page.driver.execute_script.assert_called_with("arguments[0].click();", target)

    def test_open_job_clicks_again_only_once_when_details_do_not_load(self):
        page = JobSearchPage.__new__(JobSearchPage)
        page.status_queue = Mock()
        page._check_control_signals = Mock()
        page._click_job_card = Mock()
        wait = Mock(side_effect=[TimeoutException(), "panel"])
        self.assertEqual(page._open_job("1", 0, wait), "panel")
        self.assertEqual(page._click_job_card.call_count, 2)
        with self.assertRaises(TimeoutException):
            page._open_job("1", 0, Mock(side_effect=TimeoutException()))


NEW_LAYOUT_HTML = """<!doctype html><meta charset="utf-8"><main>
<div role="button" componentkey="job-card-component-ref-111"><div componentkey="job-card-component-ref-111">
<p><span>Selecionada, Analista de TI (vaga verificada)</span><span aria-hidden="true">Analista de TI<span> </span></span></p>
<div><p>Acme</p></div><p>Goiânia, GO (Remoto)</p><p>há 2 dias</p></div></div>
<div role="button" componentkey="job-card-component-ref-222"><div componentkey="job-card-component-ref-222">
<p>Suporte</p><div><p>Beta</p></div><p>Goiânia, GO</p><p>Candidatou-se</p><p>Candidatura simplificada</p></div></div>
<div data-sdui-screen="x.SemanticJobDetails"><a href="/jobs/view/111/">Analista de TI</a>
<a aria-label="Candidatar-se no site da empresa" href="/safety/go/?url=x">Candidatar-se</a>
<button aria-label="Candidatura simplificada a outra vaga" hidden>x</button></div></main>"""


class NewResultsLayoutTests(unittest.TestCase):
    """Run the selectors in a real headless browser against the new LinkedIn markup."""

    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        try:
            cls.driver = webdriver.Chrome(options=options)
        except WebDriverException as error:
            raise unittest.SkipTest(f"Chrome indisponivel: {error}")
        cls.addClassCleanup(cls.driver.quit)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "page.html"
            path.write_text(NEW_LAYOUT_HTML, encoding="utf-8")
            cls.driver.get(path.as_uri())

    def setUp(self):
        self.page = JobSearchPage.__new__(JobSearchPage)
        self.page.driver = self.driver
        self.cards = self.driver.find_elements(*JobSearchPage.JOB_LIST_ITEM)

    def test_reads_cards(self):
        self.assertEqual([self.page._card_job_id(card) for card in self.cards], ["111", "222"])
        details = self.page._job_report_details(self.cards[0])
        self.assertEqual((details["title"], details["company"]), ("Analista de TI", "Acme"))
        self.assertEqual((details["cidade"], details["modalidade"]), ("Goiânia", "Remota"))
        self.assertEqual(details["url"], "https://www.linkedin.com/jobs/view/111/")
        self.assertEqual([self.page._card_is_applied(card) for card in self.cards], [False, True])

    def test_apply_control_belongs_to_the_selected_job(self):
        panel, control = self.page._new_details_control("111", easy_apply=False)
        self.assertEqual(control.text, "Candidatar-se")
        self.assertEqual(self.page._wait_for_job_details(self.cards[0], timeout=1, job_id="111"), panel)
        self.assertEqual(self.page._new_details_control("222", easy_apply=False), (None, None))
        self.assertEqual(self.page._new_details_control("111", easy_apply=True), (panel, None))


if __name__ == "__main__":
    unittest.main()
