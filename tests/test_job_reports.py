import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from utils.job_reports import JobReportStore


class ReportLockTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "vaga.json"
        self.store = JobReportStore.__new__(JobReportStore)
        sleep = patch("utils.job_reports.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_brief_lock_is_retried(self):
        real = Path.replace
        failures = iter([PermissionError(13, "negado"), PermissionError(13, "negado")])

        def replace(path, target):
            for error in failures:
                raise error
            return real(path, target)

        with patch.object(Path, "replace", replace):
            self.store._write_json(self.path, {"a": 1})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"a": 1})

    def test_lasting_lock_does_not_drop_the_vacancy(self):
        with patch.object(Path, "replace", side_effect=PermissionError(13, "negado")), self.assertLogs(level="WARNING"):
            self.store._write_json(self.path, {"a": 1})


if __name__ == "__main__":
    unittest.main()
