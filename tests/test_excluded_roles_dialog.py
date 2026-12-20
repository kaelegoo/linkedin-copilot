import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import config
from ui.control_panel import ControlPanelApp


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


class ExcludedRolesDialogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "terms.json"
        for name, value in (
            ("DATA_DIR", Path(folder.name)), ("AI_EXCLUDED_ROLE_TERMS_FILE", self.file),
            ("CUSTOM_ROLE_TERMS_FILE", Path(folder.name) / "custom.json"),
            ("AI_EXCLUDED_ROLE_TERMS", ("vendedor",)),
        ):
            change = patch.object(config, name, value)
            change.start()
            self.addCleanup(change.stop)

    def _apply(self, typed=None, unmark=None):
        """Open the dialog, type without pressing Adicionar, press Aplicar and return what was saved."""
        try:
            app = ControlPanelApp()
        except tk.TclError as error:
            self.skipTest(f"Sem interface gráfica: {error}")
        try:
            app.update()
            app._select_excluded_role_terms()
            dialog = next(child for child in app.winfo_children() if isinstance(child, tk.Toplevel))
            widgets = list(_descendants(dialog))
            entry = next(widget for widget in widgets if isinstance(widget, tk.Entry))
            listbox = next(widget for widget in widgets if isinstance(widget, tk.Listbox))
            self.listed = list(listbox.get(0, tk.END))
            if unmark:
                listbox.selection_clear(self.listed.index(unmark))
            if typed is not None:
                dialog.update()
                entry.event_generate("<Button-1>", x=2, y=2)
                entry.insert(tk.END, typed)
            next(w for w in widgets if isinstance(w, tk.Button) and w["text"] == "Aplicar").invoke()
            self.assertFalse(dialog.winfo_exists())
            return json.loads(self.file.read_text(encoding="utf-8"))
        finally:
            app.destroy()

    def test_apply_includes_typed_terms(self):
        self.assertEqual(self._apply("Motorista,  Cozinheiro, motorista,"), ["vendedor", "Motorista", "Cozinheiro"])

    def test_typing_an_unmarked_term_marks_it_without_duplicating(self):
        self.assertEqual(sorted(self._apply("SDR")), ["sdr", "vendedor"])

    def test_example_text_is_never_saved(self):
        self.assertEqual(self._apply(), ["vendedor"])

    def test_unmarked_custom_term_stays_in_the_list(self):
        self._apply("Motorista")
        self.assertEqual(self._apply(unmark="Motorista"), ["vendedor"])
        self.assertEqual(self._apply(), ["vendedor"])
        self.assertEqual(self.listed.count("Motorista"), 1)
        self.assertEqual(self._apply("motorista"), ["vendedor", "Motorista"])


if __name__ == "__main__":
    unittest.main()
