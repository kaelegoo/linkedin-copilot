import json
import threading
import unittest
from datetime import datetime, timezone
from queue import Queue
from unittest.mock import Mock

from selenium.common.exceptions import WebDriverException

from pages.job_search_page import JobSearchPage
from utils.job_posting import (
    find_closed_notice, format_salary, is_expired, normalize_contract_type, parse_job_postings, parse_salary,
)
from utils.privacy import sanitize_text


POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Analista de TI",
    "description": "&lt;p&gt;Suporte &amp;amp; redes&lt;/p&gt;",
    "employmentType": ["FULL_TIME"],
    "hiringOrganization": {"@type": "Organization", "name": "Acme"},
    "jobLocation": {"address": {"addressLocality": "Goiânia", "addressRegion": "GO", "addressCountry": {"name": "BR"}}},
    "jobLocationType": "TELECOMMUTE",
    "baseSalary": {"currency": "BRL", "value": {"minValue": 5000, "maxValue": "7000.50", "unitText": "MONTH"}},
    "validThrough": "2020-01-31",
}


class JobPostingTests(unittest.TestCase):
    def test_reads_posting_inside_graph_and_ignores_invalid_blocks(self):
        result = parse_job_postings(["{broken", json.dumps({"@graph": [{"@type": "WebSite"}, POSTING]})])
        self.assertEqual(result["cargo"], "Analista de TI")
        self.assertEqual(result["empresa"], "Acme")
        self.assertEqual((result["cidade"], result["regiao"], result["pais"]), ("Goiânia", "GO", "BR"))
        self.assertEqual(result["modalidade"], "Remota")
        self.assertEqual(result["vinculo_categoria"], "Tempo integral")
        self.assertEqual(result["descricao"], "Suporte & redes")
        self.assertEqual(result["salario"], {"minimo": 5000.0, "maximo": 7000.5, "moeda": "BRL", "unidade": "mes"})

    def test_several_postings_only_match_by_title(self):
        script = json.dumps([POSTING, {**POSTING, "title": "Vendedor"}])
        self.assertEqual(parse_job_postings([script], "vendedor")["cargo"], "Vendedor")
        self.assertEqual(parse_job_postings([script], "Outro"), {})

    def test_tolerates_unexpected_shapes(self):
        for field in ("title", "jobLocation", "baseSalary", "hiringOrganization", "employmentType", "validThrough"):
            for value in (None, [], {}, "", 3, True, [None], {"value": []}):
                with self.subTest(field=field, value=value):
                    parse_job_postings([json.dumps({**POSTING, field: value})])
        self.assertEqual(parse_job_postings(None), {})

    def test_salary_formats(self):
        cases = {
            "R$ 5.000,00 – R$ 7.000,00 / mês": (5000, 7000, "BRL", "mes"),
            "R$ 5.000 - 7.000": (5000, 7000, "BRL", ""),
            "US$80K/yr - US$120K/yr": (80000, 120000, "USD", "ano"),
            "$45.50 per hour": (45.5, 45.5, "USD", "hora"),
            "R$ 5 a 7 mil por mês": (5000, 7000, "BRL", "mes"),
            "Salário: R$ 3.500.": (3500, 3500, "BRL", ""),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                salary = parse_salary(text)[1]
                self.assertEqual(tuple(salary[k] for k in ("minimo", "maximo", "moeda", "unidade")), expected)
        self.assertEqual(parse_salary("Sem salário"), ("", {}))
        self.assertEqual(format_salary(parse_salary("R$ 5.000 - 7.000 / mês")[1]), "BRL 5.000,00 - 7.000,00 / mes")

    def test_contract_types(self):
        self.assertEqual(normalize_contract_type("Meio período"), "Meio periodo")
        self.assertEqual(normalize_contract_type("Estágio"), "Estagio")
        self.assertEqual(normalize_contract_type("Empresa internacional"), "")

    def test_closed_notice_requires_whole_line(self):
        self.assertTrue(find_closed_notice("Analista\nNão aceita mais candidaturas\nGoiânia"))
        self.assertTrue(find_closed_notice("Goiânia · No longer accepting applications"))
        self.assertFalse(find_closed_notice("Avisaremos quando a vaga for encerrada ou a vaga preenchida por outro."))
        self.assertFalse(find_closed_notice("Aceita candidaturas"))

    def test_expiry(self):
        now = datetime(2026, 1, 31, 12, tzinfo=timezone.utc)
        self.assertTrue(is_expired("2026-01-29", now))
        self.assertFalse(is_expired("2026-01-31T00:00:00Z", now))
        self.assertTrue(is_expired("2026-01-31T11:59:00.000Z", now))
        self.assertFalse(is_expired("2026-01-31T11:59:00-0300", now))
        for value in ("", None, "31/01/2020", "em breve"):
            self.assertFalse(is_expired(value, now))


class SanitizeNumbersTests(unittest.TestCase):
    def test_keeps_dates_and_salaries_but_masks_phones(self):
        for text in ("2026-12-19 10:20:30", "2026-12-19", "R$ 5.000 - 7.000"):
            self.assertEqual(sanitize_text(text), text)
        for phone in ("(62) 99999-1234", "+55 62 99999-1234", "62999991234"):
            self.assertIn("[telefone ocultado]", sanitize_text(phone))
            self.assertNotIn("1234", sanitize_text(phone))


class SearchPageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.page = JobSearchPage.__new__(JobSearchPage)
        self.page.driver = Mock()
        self.page.status_queue = Queue()
        self.page.stop_event = threading.Event()
        self.page.report_store = Mock()
        self.page.report_store.records = {"r1": {"vaga": {"title": "Analista de TI"}}}

    def _panel(self, title, text):
        panel = Mock(text=text)
        panel.find_elements.return_value = [Mock(text=title)]
        self.page.driver.find_elements.return_value = [panel]
        return panel

    def test_closed_notice_is_ignored_on_panel_of_another_job(self):
        self._panel("Vendedor", "Vendedor\nNão aceita mais candidaturas")
        self.assertEqual(self.page._closed_notice_in_details("Analista de TI"), "")

    def test_closed_job_does_not_wait_for_apply_button(self):
        panel = self._panel("Analista de TI", "Analista de TI\nNão aceita mais candidaturas")
        link = Mock()
        link.get_attribute.return_value = "Analista de TI with verification"
        job = Mock()
        job.find_element.return_value = link
        job.get_attribute.return_value = None
        self.assertIs(self.page._wait_for_job_details(job, timeout=1), panel)

    def test_expired_external_posting_is_recorded_and_warned(self):
        self.page.driver.current_window_handle = "main"
        self.page.driver.timeouts.page_load = 300
        self.page.driver.execute_script.return_value = [json.dumps(POSTING)]
        self.page._read_external_posting("apply", "r1")
        self.page.driver.switch_to.window.assert_called_once_with("apply")
        data = self.page.report_store.update_job.call_args.kwargs["vaga"]["dados_site_empresa"]
        self.assertTrue(data["expirada"])
        self.assertIn("expirou", " ".join(self.page.status_queue.queue))
        self.page.driver.set_page_load_timeout.assert_called_with(300)

    def test_unreadable_external_page_does_not_break_flow(self):
        self.page.driver.current_window_handle = "main"
        self.page.driver.timeouts.page_load = 300
        self.page.driver.execute_script.side_effect = WebDriverException("blocked")
        self.page._read_external_posting("apply", "r1")
        self.page.report_store.update_job.assert_not_called()
        self.page.driver.set_page_load_timeout.assert_called_with(300)


if __name__ == "__main__":
    unittest.main()
