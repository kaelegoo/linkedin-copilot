import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from browser import driver_factory
from browser.driver_factory import _usable_handles


class TabSelectionTests(unittest.TestCase):
    TARGETS = [
        {"id": "A", "url": "https://example.com/?next=linkedin.com"},
        {"id": "B", "url": "https://www.linkedin.com/jobs/"},
    ]

    def test_picks_the_linkedin_tab_in_both_handle_formats(self):
        self.assertEqual(_usable_handles(self.TARGETS, ["gemini", "A", "B"]), ["B"])
        self.assertEqual(_usable_handles(self.TARGETS, ["CDwindow-A", "CDwindow-B"]), ["CDwindow-B"])

    def test_ignores_other_sites_and_panels(self):
        self.assertEqual(_usable_handles(self.TARGETS[:1], ["gemini", "A"]), [])

    def test_blank_tab_is_reused_only_after_linkedin(self):
        blank = {"id": "N", "url": "chrome://newtab/"}
        self.assertEqual(_usable_handles([blank, *self.TARGETS], ["N", "A", "B"]), ["B", "N"])
        self.assertEqual(_usable_handles([blank, self.TARGETS[0]], ["A", "N"]), ["N"])

    def test_starting_chrome_leaves_no_blank_tab_behind(self):
        chrome = Path(config.CHROME_EXECUTABLE_PATH)
        if not chrome.is_file():
            self.skipTest("Chrome indisponível")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            process = subprocess.Popen([
                str(chrome), "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                "--no-first-run", "chrome://newtab/",
            ])
            driver = None
            try:
                with patch.object(driver_factory, "DEBUGGER_ADDRESS", f"127.0.0.1:{port}"):
                    driver = driver_factory.create_driver()
                    driver.get("data:text/html,pronto")
                    pages = [target["url"] for target in driver_factory._debug_page_targets()]
                self.assertEqual(pages, ["data:text/html,pronto"])
            finally:
                if driver:
                    driver.service.stop()
                process.terminate()
                process.wait(10)


if __name__ == "__main__":
    unittest.main()
