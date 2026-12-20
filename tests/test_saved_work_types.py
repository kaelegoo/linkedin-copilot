import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from ui.control_panel import ControlPanelApp


class SavedWorkTypesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "work_types.json"
        for name, value in (("WORK_TYPES_FILE", self.file), ("TIPO_VAGA", "Todas")):
            change = patch.object(config, name, value)
            change.start()
            self.addCleanup(change.stop)

    def _open(self, *clicks):
        """Open the panel, click the boxes and return what was marked on opening."""
        try:
            app = ControlPanelApp()
        except tk.TclError as error:
            self.skipTest(f"Sem interface gráfica: {error}")
        try:
            marked = [name for name, variable in app.work_type_vars.items() if variable.get()]
            for check in app.work_type_checks:
                if check["text"] in clicks:
                    check.invoke()
            return marked
        finally:
            app.destroy()

    def test_choice_is_kept_including_none_marked(self):
        self.assertEqual(self._open("Presencial", "Híbrida"), [])
        self.assertEqual(self._open("Presencial", "Híbrida"), ["Presencial", "Híbrida"])
        with patch.object(config, "TIPO_VAGA", "Remota"):
            self.assertEqual(self._open(), [])

    def test_env_value_is_used_until_the_first_choice_or_if_the_file_is_damaged(self):
        with patch.object(config, "TIPO_VAGA", "Remota"):
            self.assertEqual(self._open(), ["Remota"])
            self.file.write_text("{", encoding="utf-8")
            self.assertEqual(self._open(), ["Remota"])


if __name__ == "__main__":
    unittest.main()
