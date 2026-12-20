import unittest
from queue import Queue
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from pages.job_search_page import JobSearchPage


class WorkTypeFilterTests(unittest.TestCase):
    def _search(self, work_type):
        page = JobSearchPage.__new__(JobSearchPage)
        page.status_queue, page.report_store, page.open_url = Queue(), Mock(), Mock()
        page.search_jobs("TI", "Goiânia", "https://www.linkedin.com/jobs/search/?f_WT=2", work_type=work_type)
        query = parse_qs(urlsplit(page.open_url.call_args.args[0]).query)
        accepted = [text for text in ("Presencial", "Híbrido", "Remoto") if page._matches_work_type(f"Goiânia, GO ({text})")]
        return query.get("f_WT"), accepted

    def test_combines_the_chosen_work_types(self):
        for work_type, parameter, accepted in (
            ("Presencial, Híbrida", ["1,3"], ["Presencial", "Híbrido"]),
            ("Híbrida", ["3"], ["Híbrido"]),
            ("Todas", None, ["Presencial", "Híbrido", "Remoto"]),
            ("Presencial, Híbrida, Remota", None, ["Presencial", "Híbrido", "Remoto"]),
        ):
            with self.subTest(work_type=work_type):
                self.assertEqual(self._search(work_type), (parameter, accepted))

    def test_simplified_mode_does_not_change_the_search_text(self):
        page = JobSearchPage.__new__(JobSearchPage)
        page.status_queue, page.report_store, page.open_url = Queue(), Mock(), Mock()
        page.search_jobs("TI", "Goiânia", "https://www.linkedin.com/jobs/search/?f_AL=true", easy_apply_mode=True)
        query = parse_qs(urlsplit(page.open_url.call_args.args[0]).query)
        self.assertEqual(query, {"keywords": ["TI"], "location": ["Goiânia"]})


if __name__ == "__main__":
    unittest.main()
