import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from ui.control_panel import ControlPanelApp


class SavedSearchTextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "search_text.json"
        for name, value in (("SEARCH_TEXT_FILE", self.file), ("PALAVRAS_CHAVE", "Padrão"), ("LOCALIZACAO", "Brasil")):
            change = patch.object(config, name, value)
            change.start()
            self.addCleanup(change.stop)

    def _open(self):
        try:
            app = ControlPanelApp()
        except tk.TclError as error:
            self.skipTest(f"Sem interface gráfica: {error}")
        return app, (app.keywords_var.get(), app.location_var.get())

    def test_text_is_kept_after_closing(self):
        app, shown = self._open()
        self.assertEqual(shown, ("Padrão", "Brasil"))
        app.keywords_var.set("Segurança Cibernética")
        app.location_var.set("Goiânia")
        app.on_closing()
        app, shown = self._open()
        app.destroy()
        self.assertEqual(shown, ("Segurança Cibernética", "Goiânia"))

    def test_text_is_kept_when_the_search_starts(self):
        app, _ = self._open()
        app.keywords_var.set("Analista de TI")
        app.check_and_start_chrome_debug = lambda: False
        app.start_bot()
        app.destroy()
        app, shown = self._open()
        app.destroy()
        self.assertEqual(shown, ("Analista de TI", "Brasil"))

    def test_empty_or_damaged_values_fall_back_to_env(self):
        for content in ('{"cargo": "", "localizacao": "Goiânia"}', "{", "[]"):
            with self.subTest(content=content):
                self.file.write_text(content, encoding="utf-8")
                app, shown = self._open()
                app.destroy()
                self.assertEqual(shown, ("Padrão", "Goiânia" if "Goiânia" in content else "Brasil"))

    def test_application_mode_is_kept_and_unknown_values_are_ignored(self):
        app, _ = self._open()
        self.assertEqual(app.application_mode_var.get(), "Todos")
        app.application_mode_var.set("Apenas candidatura simplificada")
        app.on_closing()
        for content, expected in (
            (None, "Apenas candidatura simplificada"),
            ('{"tipo_candidatura": "Outro"}', "Todos"), ('{"tipo_candidatura": []}', "Todos"),
        ):
            with self.subTest(content=content):
                if content:
                    self.file.write_text(content, encoding="utf-8")
                app, _ = self._open()
                shown = app.application_mode_var.get()
                app.destroy()
                self.assertEqual(shown, expected)


if __name__ == "__main__":
    unittest.main()
