import json
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from queue import Queue
from unittest.mock import Mock, patch

import config
from pages.application_modal import ApplicationModal
from services import answer_memory as memory


class TemporaryAnswers(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, file in (("ANSWERS_FILE", "answers.json"), ("CONFIRMED_ANSWERS_FILE", "answers_confirmed.json")):
            patcher = patch.object(config, name, str(self.root / file))
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, answers):
        (self.root / "answers.json").write_text(json.dumps(answers), encoding="utf-8")


class SimilarityTests(unittest.TestCase):
    def similar(self, first, second):
        return bool(memory.similar_answers(first, {second: "5"}))

    def test_same_question_in_other_words(self):
        for first, second in (
            ("Quantos anos de experiência você tem com Linux?", "Há quanto tempo trabalha com Linux?"),
            ("How many years of work experience do you have with Linux?", "Há quantos anos você já usa Linux no trabalho?"),
            ("Qual sua pretensão salarial?", "Informe sua expectativa salarial para esta vaga."),
            ("Qual seu nível de inglês?", "What is your level of proficiency in English?"),
            ("Você possui conhecimento em AWS?", "Tem experiência com AWS?"),
        ):
            with self.subTest(first=first):
                self.assertTrue(self.similar(first, second))

    def test_different_questions(self):
        for first, second in (
            ("Quantos anos de experiência com Linux?", "Quantos anos de experiência com Windows?"),
            ("Quantos anos de experiência com Java?", "Quantos anos de experiência com JavaScript?"),
            ("Quantos anos de experiência com C#?", "Quantos anos de experiência com C++?"),
            ("Quantos anos de experiência com Linux?", "Você tem experiência com Linux?"),
            ("Quantos anos de experiência com Linux?", "Quantos anos de experiência você tem?"),
            ("Possui 3 anos de experiência em redes?", "Possui 5 anos de experiência em redes?"),
            ("Qual sua pretensão salarial CLT?", "Qual sua pretensão salarial PJ?"),
            ("Qual sua pretensão salarial?", "Qual seu salário atual?"),
            ("Aceita trabalho presencial em Goiânia?", "Aceita trabalho remoto em Goiânia?"),
            ("Pode viajar?", "Não pode viajar?"),
        ):
            with self.subTest(first=first, second=second):
                self.assertFalse(self.similar(first, second))


class StorageTests(TemporaryAnswers):
    def test_remember_replaces_spellings_keeps_backup_and_external_edits(self):
        self.save({"você usa linux?\nvocê usa linux?": "Não", "Outra?": "1"})
        memory.remember("Você usa Linux?", "Sim")
        answers, confirmed = memory.load()
        self.assertEqual(answers, {"Outra?": "1", "Você usa Linux?": "Sim"})
        self.assertIn(memory.question_key("usa linux"), confirmed)
        self.assertEqual(len(json.loads((self.root / "answers.json.bak").read_text(encoding="utf-8"))), 2)
        memory.forget("VOCÊ USA LINUX")
        self.assertEqual(memory.load(), ({"Outra?": "1"}, set()))

    def test_multiline_question_keeps_the_same_key(self):
        question = "Você tem CNH?\nVocê dirige?\nVOCÊ DIRIGE?"
        with patch.object(memory, "may_store", return_value=True):
            answers, confirmed = memory.remember(question, "Sim")
        self.assertEqual({memory.question_key(saved) for saved in answers}, confirmed)

    def test_damaged_file_is_never_overwritten(self):
        (self.root / "answers.json").write_text("{quebrado", encoding="utf-8")
        with self.assertRaises(memory.AnswerFileError):
            memory.remember("Usa Linux?", "Sim")
        self.assertEqual((self.root / "answers.json").read_text(encoding="utf-8"), "{quebrado")

    def test_documents_and_secrets_are_not_stored(self):
        for question in ("Qual seu CPF?", "Informe sua senha", "Data de nascimento", "Passport number"):
            memory.remember(question, "123")
        self.assertEqual(memory.load()[0], {})
        self.assertTrue(memory.may_store("Possui CNH válida categoria B?"))


class FormMemoryTests(TemporaryAnswers):
    def modal(self, question, options=(), field_type="text", replies=(), ai=""):
        modal = ApplicationModal.__new__(ApplicationModal)
        modal.status_queue, modal.answer_queue = Queue(), Queue()
        modal.pause_event, modal.stop_event = threading.Event(), threading.Event()
        modal.pause_event.set()
        for reply in replies:
            modal.answer_queue.put(reply)
        modal.answers = modal._load_answers()
        label = Mock(text=question)
        group = Mock()
        group.find_elements.return_value = [label]
        modal.driver = Mock()
        modal.driver.find_elements.return_value = [group]
        modal.applied = []
        modal._group_has_answer = lambda _group: bool(modal.applied)
        modal._apply_group_answer = lambda _group, answer, _options: modal.applied.append(answer) or True
        modal._get_available_options = lambda _group: list(options)
        modal._get_question_field_type = lambda _group: field_type
        modal._require_valid_form = Mock()
        modal._ask_ai = Mock(return_value=ai)
        modal._pause_after_ai_answer = Mock()
        return modal

    def requests(self, modal):
        return [item for item in modal.status_queue.queue if isinstance(item, memory.InputRequest)]

    def test_learns_once_then_answers_alone(self):
        question = "Quantos anos de experiência com Linux?"
        first = self.modal(question, field_type="numeric", replies=["7 anos", "7"])
        first._handle_questions_screen()
        self.assertEqual(first.applied, ["7"])
        self.assertEqual(len(self.requests(first)), 2)
        second = self.modal(question, field_type="numeric")
        second._handle_questions_screen()
        self.assertEqual((second.applied, self.requests(second)), (["7"], []))
        second._ask_ai.assert_not_called()

    def test_similar_question_is_suggested_then_learned(self):
        self.save({"Há quanto tempo trabalha com Linux?": "7"})
        question = "Quantos anos de experiência com Linux?"
        modal = self.modal(question, field_type="numeric", replies=["7"])
        modal._handle_questions_screen()
        request = self.requests(modal)[0]
        self.assertEqual(request.suggestion, "7")
        self.assertIn("Há quanto tempo", request.origin)
        again = self.modal(question, field_type="numeric")
        again._handle_questions_screen()
        self.assertEqual(self.requests(again), [])

    def test_old_free_answer_needs_confirmation_but_old_choice_does_not(self):
        self.save({"Anos com redes?": "9", "Aceita viajar?": "Sim"})
        self.assertEqual(len(self.requests(self._run(self.modal("Anos com redes?", field_type="numeric", replies=["9"])))), 1)
        choice = self._run(self.modal("Aceita viajar?", options=["Sim", "Não"]))
        self.assertEqual((choice.applied, self.requests(choice)), (["Sim"], []))

    def _run(self, modal):
        modal._handle_questions_screen()
        return modal

    def test_salary_is_confirmed_every_time_even_from_ai(self):
        for ai, replies in (("5000", ["6000"]), ("", ["6000"])):
            modal = self._run(self.modal("Qual sua pretensão salarial?", field_type="numeric", replies=replies, ai=ai))
            self.assertEqual(modal.applied, ["6000"])
            self.assertEqual(len(self.requests(modal)), 1)
        self.assertEqual(self.requests(modal)[0].suggestion, "6000")

    def test_saved_answer_of_wrong_type_is_not_suggested(self):
        self.save({"Há quanto tempo trabalha com Linux?": "muito tempo"})
        modal = self._run(self.modal("Quantos anos de experiência com Linux?", field_type="numeric", replies=["7"]))
        self.assertEqual(self.requests(modal)[0].suggestion, "")

    def test_answer_rejected_by_the_form_is_not_learned(self):
        modal = self.modal("Anos com redes?", field_type="numeric", replies=["999"])
        modal._require_valid_form.side_effect = ValueError("invalido")
        with self.assertRaises(ValueError):
            modal._handle_questions_screen()
        self.assertEqual(memory.load()[0], {})


class WindowTests(TemporaryAnswers):
    def setUp(self):
        super().setUp()
        try:
            self.window = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.window.withdraw()
        self.addCleanup(self.window.destroy)

    def test_dialog_prefills_suggestion_and_returns_choice(self):
        from ui.answers_window import AnswerDialog
        dialog = AnswerDialog(self.window, "Anos?", suggestion="7", origin="parecida")
        dialog.after(50, dialog.confirm)
        self.assertEqual(dialog.ask(), "7")
        dialog = AnswerDialog(self.window, "Aceita?", options=["Sim", "Não"])
        self.assertEqual(str(dialog.confirm_button["state"]), "disabled")
        dialog.after(50, dialog.destroy)
        self.assertIsNone(dialog.ask())

    def test_window_lists_filters_confirms_and_deletes(self):
        from ui.answers_window import AnswersWindow
        self.save({"Usa Linux?": "Sim", "Pretensão salarial?": "5000"})
        window = AnswersWindow(self.window)
        statuses = lambda: [window.tree.item(item, "values")[2] for item in window.tree.get_children()]
        self.assertEqual(statuses(), ["A confirmar", "Sempre confirma"])
        window.search.set("linux")
        self.assertEqual(len(window.rows), 1)
        window.tree.selection_set(*window.tree.get_children())
        window.confirm()
        self.assertEqual(statuses(), ["Automática"])
        window.tree.selection_set(*window.tree.get_children())
        with patch("ui.answers_window.messagebox.askyesno", return_value=True):
            window.delete()
        self.assertEqual(list(memory.load()[0]), ["Pretensão salarial?"])


if __name__ == "__main__":
    unittest.main()
