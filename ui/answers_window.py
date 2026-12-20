"""Dialogs of the answer memory: confirm one answer, and browse/edit the saved ones."""

import tkinter as tk
from tkinter import messagebox, ttk

from services import answer_memory


class AnswerDialog(tk.Toplevel):
    """Ask for one answer, pre-filled with the suggestion. `result` is None when skipped."""

    def __init__(self, parent, question, options=(), suggestion="", origin="", notice="",
                 title="Pergunta do recrutador", cancel_text="Pular candidatura"):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.result = None
        body = ttk.Frame(self, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=question, wraplength=520, font=("Arial", 10, "bold")).pack(anchor="w")
        if notice:
            ttk.Label(body, text=notice, wraplength=520, foreground="#c62828").pack(anchor="w", pady=(8, 0))
        if origin:
            ttk.Label(body, text=origin, wraplength=520, foreground="#1565c0").pack(anchor="w", pady=(8, 0))
        self.value = tk.StringVar(self, value=suggestion)
        if options:
            self.field = ttk.Combobox(body, textvariable=self.value, values=list(options), state="readonly", width=70)
        else:
            self.field = ttk.Entry(body, textvariable=self.value, width=73)
            self.field.selection_range(0, tk.END)
        self.field.pack(fill=tk.X, pady=12)
        buttons = ttk.Frame(body)
        buttons.pack(fill=tk.X)
        self.confirm_button = ttk.Button(buttons, text="Confirmar resposta", command=self.confirm)
        self.confirm_button.pack(side=tk.RIGHT)
        ttk.Button(buttons, text=cancel_text, command=self.destroy).pack(side=tk.RIGHT, padx=6)
        self.value.trace_add("write", lambda *_: self._refresh())
        self._refresh()
        self.bind("<Return>", lambda _event: self.confirm())
        self.bind("<Escape>", lambda _event: self.destroy())
        self.lift()
        self.field.focus_set()

    def _refresh(self):
        self.confirm_button.config(state=tk.NORMAL if self.value.get().strip() else tk.DISABLED)

    def confirm(self):
        if self.value.get().strip():
            self.result = self.value.get().strip()
            self.destroy()

    def ask(self):
        self.grab_set()
        self.wait_window()
        return self.result


class AnswersWindow(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Respostas salvas")
        self.geometry("960x560")
        self.minsize(700, 360)
        top = ttk.Frame(self, padding=8)
        top.pack(fill=tk.X)
        ttk.Label(top, text="Buscar:").pack(side=tk.LEFT)
        self.search = tk.StringVar(self)
        ttk.Entry(top, textvariable=self.search, width=40).pack(side=tk.LEFT, padx=6)
        self.search.trace_add("write", lambda *_: self.refresh())
        self.count = ttk.Label(top)
        self.count.pack(side=tk.LEFT, padx=6)
        ttk.Button(top, text="Apagar", command=self.delete).pack(side=tk.RIGHT)
        ttk.Button(top, text="Editar", command=self.edit).pack(side=tk.RIGHT, padx=4)
        ttk.Button(top, text="Confirmar", command=self.confirm).pack(side=tk.RIGHT)
        ttk.Label(
            self, padding=(8, 0, 8, 6), wraplength=920,
            text="Automática: usada sem perguntar. A confirmar: aparece como sugestão na próxima vez. "
                 "Sempre confirma: depende da vaga, como salário. Alterações valem a partir da próxima candidatura.",
        ).pack(fill=tk.X)
        frame = ttk.Frame(self, padding=(8, 0, 8, 8))
        frame.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(frame, columns=("question", "answer", "status"), show="headings")
        for key, title, width in (("question", "Pergunta", 560), ("answer", "Resposta", 210), ("status", "Uso", 120)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor=tk.W)
        scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<Double-1>", lambda _event: self.edit())
        self.tree.bind("<Delete>", lambda _event: self.delete())
        self.rows = {}
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        try:
            answers, confirmed = answer_memory.load()
        except answer_memory.AnswerFileError as error:
            self.count.config(text=f"Erro: {error}")
            return
        term = answer_memory.question_key(self.search.get())
        for question, answer in answers.items():
            key = answer_memory.question_key(question)
            if term and term not in key and term not in answer_memory.question_key(answer):
                continue
            status = (
                "Sempre confirma" if answer_memory.always_confirm(question)
                else "Automática" if key in confirmed else "A confirmar"
            )
            shown = " ".join(dict.fromkeys(line.strip() for line in question.splitlines() if line.strip()))
            item = self.tree.insert("", tk.END, values=(shown, answer, status))
            self.rows[item] = (question, str(answer))
        self.count.config(text=f"{len(self.rows)} de {len(answers)}")

    def _change(self, action, *arguments):
        try:
            action(*arguments)
        except (answer_memory.AnswerFileError, OSError) as error:
            messagebox.showerror("Respostas salvas", f"Nada foi alterado: {error}", parent=self)
        self.refresh()

    def _selected(self):
        return [self.rows[item] for item in self.tree.selection() if item in self.rows]

    def confirm(self):
        for question, answer in self._selected():
            self._change(answer_memory.remember, question, answer)

    def edit(self):
        selected = self._selected()
        if selected:
            question, answer = selected[0]
            changed = AnswerDialog(
                self, question, suggestion=answer, title="Editar resposta", cancel_text="Cancelar"
            ).ask()
            if changed:
                self._change(answer_memory.remember, question, changed)

    def delete(self):
        selected = self._selected()
        if selected and messagebox.askyesno(
            "Apagar respostas", f"Apagar {len(selected)} resposta(s) salva(s)?", parent=self
        ):
            for question, _ in selected:
                self._change(answer_memory.forget, question)
