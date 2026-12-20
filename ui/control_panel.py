# main_tkinter.py
import tkinter as tk
from tkinter import scrolledtext, messagebox, ttk
import os
import threading
import queue
import time
import socket
import subprocess
import logging
import json
import re
from browser.driver_factory import create_driver
from bot.linkedin_bot import LinkedinBot
from services.ai_service import AIService
import config
from ui.answers_window import AnswerDialog, AnswersWindow
from utils.job_posting import format_salary
from utils.privacy import sanitize_text

config.ensure_runtime_dirs()

# --- Configuração do Logging ---
logging.basicConfig(
    filename=config.LOG_FILE,
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    encoding='utf-8',
)

def bot_thread_worker(status_queue, answer_queue, pause_event, stop_event, application_mode, keywords, location, work_type, excluded_role_terms, ignored_sites):
    """Função alvo da thread do robô."""
    driver = None
    try:
        # Atualiza o config com os valores digitados na UI
        config.PALAVRAS_CHAVE = keywords
        config.LOCALIZACAO = location
        config.TIPO_VAGA = work_type
        config.AI_EXCLUDED_ROLE_TERMS = tuple(excluded_role_terms)
        config.EXTERNAL_IGNORED_SITES = tuple(ignored_sites)

        status_queue.put("Conectando a uma guia ativa do Chrome...")
        driver = create_driver(stop_event=stop_event)
        bot = LinkedinBot(driver, status_queue, answer_queue, pause_event, stop_event, application_mode)
        bot.run()
    except InterruptedError as e:
        status_queue.put(f"Processo interrompido pelo usuário: {sanitize_text(e)}")
    except Exception as e:
        error_msg = f"Um erro crítico ocorreu na thread do bot: {sanitize_text(e)}"
        logging.error(error_msg)
        status_queue.put(error_msg)
    finally:
        if driver:
            status_queue.put("O robô terminou. Você pode fechar o navegador manualmente.")
        status_queue.put("--- THREAD DO BOT ENCERRADA ---")

# Text shown in the panel -> mode used by the bot. The first one is the default.
APPLICATION_MODES = {
    "Todos": "all",
    "Apenas candidatura simplificada": "easy",
    "Candidatura por link de acesso": "link",
}


class ControlPanelApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Painel de Controle do Robô")
        self.geometry("760x650")
        self.attributes('-topmost', False)

        self.bot_thread = None
        self.status_queue = queue.Queue()
        self.answer_queue = queue.Queue()
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        
        # Variáveis da interface
        saved_work_types = self._load_work_types()
        self.work_type_vars = {
            name: tk.BooleanVar(value=name in saved_work_types) for name in ("Presencial", "Híbrida", "Remota")
        }
        keywords, location, application_mode, ignored_sites = self._load_search_text()
        self.application_mode_var = tk.StringVar(value=application_mode)
        self.ignored_sites_var = tk.StringVar(value=ignored_sites)
        self.keywords_var = tk.StringVar(value=keywords)
        self.location_var = tk.StringVar(value=location)
        from services.ai_service import DEFAULT_EXCLUDED_ROLE_TERMS
        self.excluded_role_terms = tuple(
            config.AI_EXCLUDED_ROLE_TERMS
            if config.AI_EXCLUDED_ROLE_TERMS is not None
            else DEFAULT_EXCLUDED_ROLE_TERMS
        )
        self.excluded_terms_summary_var = tk.StringVar(
            value=f"{len(self.excluded_role_terms)} selecionados"
        )
        self.activity_state_var = tk.StringVar(value="Aguardando início")
        self.activity_detail_var = tk.StringVar(value="Configure a busca e clique em Iniciar.")
        self.progress_text_var = tk.StringVar(value="Nenhuma vaga processada")

        self._create_widgets()
        self.check_queue()
        self.protocol("WM_DELETE_WINDOW", self.on_closing)

    @staticmethod
    def _load_work_types() -> list:
        """Last choice made in the panel; before the first one, TIPO_VAGA from .env."""
        try:
            saved = json.loads(config.WORK_TYPES_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, list):
                return saved
        except (OSError, ValueError):
            pass
        return [name.strip() for name in config.TIPO_VAGA.split(",")]

    def _save_work_types(self):
        chosen = [name for name, variable in self.work_type_vars.items() if variable.get()]
        try:
            config.WORK_TYPES_FILE.write_text(json.dumps(chosen, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            self.update_log_visual(f"AVISO: modalidades não salvas para a próxima vez: {sanitize_text(error)}")

    @staticmethod
    def _load_search_text() -> tuple:
        """Last keywords, location, application mode and ignored sites; invalid ones get their default."""
        try:
            saved = json.loads(config.SEARCH_TEXT_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        mode = saved.get("tipo_candidatura")
        if not isinstance(mode, str) or mode not in APPLICATION_MODES:
            mode = next(iter(APPLICATION_MODES))
        sites = saved.get("sites_ignorados")
        if not isinstance(sites, str):  # An empty text is a choice: ignore no site.
            sites = ", ".join(config.EXTERNAL_IGNORED_SITES)
        return *(
            value if isinstance(value, str) and value.strip() else default
            for value, default in (
                (saved.get("cargo"), config.PALAVRAS_CHAVE), (saved.get("localizacao"), config.LOCALIZACAO),
            )
        ), mode, sites

    def _save_search_text(self):
        values = {
            "cargo": self.keywords_var.get().strip(),
            "localizacao": self.location_var.get().strip(),
            "tipo_candidatura": self.application_mode_var.get(),
            "sites_ignorados": ", ".join(config.parse_sites(self.ignored_sites_var.get())),
        }
        try:
            config.SEARCH_TEXT_FILE.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            self.update_log_visual(f"AVISO: dados da busca não salvos para a próxima vez: {sanitize_text(error)}")

    def _create_widgets(self):
        # Frame de Configurações
        settings_frame = tk.LabelFrame(self, text="Configurações da Busca", padx=10, pady=10)
        settings_frame.pack(pady=10, padx=10, fill=tk.X)

        # Palavras-chave
        tk.Label(settings_frame, text="Cargo / Palavras-chave:").grid(row=0, column=0, sticky='w', pady=2)
        self.entry_keywords = tk.Entry(settings_frame, textvariable=self.keywords_var, width=50)
        self.entry_keywords.grid(row=0, column=1, sticky='w', pady=2, padx=5)

        # Localização
        tk.Label(settings_frame, text="Localização:").grid(row=1, column=0, sticky='w', pady=2)
        self.entry_location = tk.Entry(settings_frame, textvariable=self.location_var, width=50)
        self.entry_location.grid(row=1, column=1, sticky='w', pady=2, padx=5)

        # Termos de cargos que a relevancia deve rejeitar
        tk.Label(settings_frame, text="Cargos a excluir:").grid(row=2, column=0, sticky='w', pady=2)
        self.excluded_terms_button = tk.Button(
            settings_frame,
            text="Selecionar termos...",
            command=self._select_excluded_role_terms,
        )
        self.excluded_terms_button.grid(row=2, column=1, sticky='w', pady=2, padx=5)
        tk.Label(settings_frame, textvariable=self.excluded_terms_summary_var).grid(
            row=2, column=1, sticky='w', padx=(125, 5)
        )

        # Modalidade de trabalho
        tk.Label(settings_frame, text="Modalidade da vaga:").grid(row=3, column=0, sticky='w', pady=2)
        work_type_frame = tk.Frame(settings_frame)
        work_type_frame.grid(row=3, column=1, sticky='w', pady=2)
        self.work_type_checks = []
        for name, variable in self.work_type_vars.items():
            check = tk.Checkbutton(work_type_frame, text=name, variable=variable, command=self._save_work_types)
            check.pack(side=tk.LEFT)
            self.work_type_checks.append(check)
        tk.Label(work_type_frame, text="(nenhuma marcada = todas)", fg="gray").pack(side=tk.LEFT, padx=5)

        # Tipo de candidatura
        tk.Label(settings_frame, text="Tipo de candidatura:").grid(row=4, column=0, sticky='w', pady=2)
        self.application_mode_combo = ttk.Combobox(
            settings_frame,
            textvariable=self.application_mode_var,
            values=tuple(APPLICATION_MODES),
            state="readonly",
            width=47,
        )
        self.application_mode_combo.grid(row=4, column=1, sticky='w', pady=2, padx=5)

        # Sites de candidatura externa a ignorar
        tk.Label(settings_frame, text="Sites a ignorar:").grid(row=5, column=0, sticky='w', pady=2)
        sites_frame = tk.Frame(settings_frame)
        sites_frame.grid(row=5, column=1, sticky='w', pady=2, padx=5)
        self.entry_ignored_sites = tk.Entry(sites_frame, textvariable=self.ignored_sites_var, width=50)
        self.entry_ignored_sites.pack(side=tk.LEFT)
        tk.Label(sites_frame, text="(separe por vírgula)", fg="gray").pack(side=tk.LEFT, padx=5)

        activity_frame = tk.LabelFrame(self, text="Acompanhamento visual", padx=10, pady=6)
        activity_frame.pack(padx=10, pady=(0, 5), fill=tk.X)
        self.activity_state_label = tk.Label(
            activity_frame,
            textvariable=self.activity_state_var,
            anchor="w",
            font=("Arial", 10, "bold"),
        )
        self.activity_state_label.pack(fill=tk.X)
        tk.Label(activity_frame, textvariable=self.activity_detail_var, anchor="w").pack(fill=tk.X, pady=(2, 4))
        self.activity_progress = ttk.Progressbar(activity_frame, mode="determinate", maximum=100, value=0)
        self.activity_progress.pack(fill=tk.X)
        tk.Label(activity_frame, textvariable=self.progress_text_var, anchor="e").pack(fill=tk.X)

        # Frame de Controles
        control_frame = tk.Frame(self)
        control_frame.pack(pady=5, padx=10, fill=tk.X)

        self.start_button = tk.Button(control_frame, text="Iniciar", command=self.start_bot, bg="#4CAF50", fg="white", font=("Arial", 10, "bold"))
        self.pause_button = tk.Button(control_frame, text="Pausar", command=self.pause_bot, state=tk.DISABLED, bg="#FF9800", fg="white", font=("Arial", 10, "bold"))
        self.resume_button = tk.Button(control_frame, text="Continuar", command=self.resume_bot, state=tk.DISABLED, bg="#2196F3", fg="white", font=("Arial", 10, "bold"))
        self.stop_button = tk.Button(control_frame, text="Parar", command=self.stop_bot, state=tk.DISABLED, bg="#F44336", fg="white", font=("Arial", 10, "bold"))
        
        self.start_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        self.pause_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        self.resume_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)
        self.stop_button.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=2)

        reports_frame = tk.Frame(self)
        reports_frame.pack(fill=tk.X, padx=10, pady=(0, 4))
        ttk.Button(reports_frame, text="Visualizar relatórios de vagas", command=self.open_reports_window).pack(side=tk.RIGHT)
        ttk.Button(reports_frame, text="Respostas salvas", command=self.open_answers_window).pack(side=tk.RIGHT, padx=6)

        # Terminal Visual (Log)
        self.log_text = scrolledtext.ScrolledText(self, wrap=tk.WORD, state=tk.DISABLED, bg="black", fg="#00FF00", font=("Consolas", 9))
        self.log_text.tag_configure("error", foreground="#ff6b6b")
        self.log_text.tag_configure("warning", foreground="#ffd166")
        self.log_text.tag_configure("success", foreground="#7bed9f")
        self.log_text.pack(pady=10, padx=10, expand=True, fill=tk.BOTH)

    def open_answers_window(self):
        existing = getattr(self, "_answers_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            return
        self._answers_window = AnswersWindow(self)

    def open_reports_window(self):
        """Open the local report browser without blocking the bot or this panel."""
        existing = getattr(self, "_reports_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            return
        window = tk.Toplevel(self)
        self._reports_window = window
        window.title("Relatórios de vagas")
        window.geometry("1180x700")
        window.minsize(850, 500)
        window.transient(self)

        toolbar = ttk.Frame(window, padding=(8, 8, 8, 4))
        toolbar.pack(fill=tk.X)
        ttk.Label(toolbar, text=f"Pasta dos relatórios: {config.JOB_REPORTS_DIR}").pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(toolbar, text="Atualizar", command=lambda: self._refresh_report_runs(window)).pack(side=tk.LEFT, padx=4)
        ttk.Button(toolbar, text="Abrir pasta", command=self._open_reports_folder).pack(side=tk.LEFT)

        panes = ttk.Panedwindow(window, orient=tk.HORIZONTAL)
        panes.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 8))

        run_frame = ttk.LabelFrame(panes, text="Execuções", padding=5)
        job_frame = ttk.LabelFrame(panes, text="Vagas da execução", padding=5)
        detail_frame = ttk.LabelFrame(panes, text="Detalhes do relatório", padding=5)
        panes.add(run_frame, weight=1)
        panes.add(job_frame, weight=2)
        panes.add(detail_frame, weight=3)

        self.report_runs_tree = ttk.Treeview(run_frame, columns=("started", "status", "count"), show="headings", selectmode="browse")
        for key, title, width in (("started", "Iniciada", 130), ("status", "Status", 100), ("count", "Vagas", 55)):
            self.report_runs_tree.heading(key, text=title)
            self.report_runs_tree.column(key, width=width, anchor=tk.W)
        self.report_runs_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        run_scroll = ttk.Scrollbar(run_frame, orient=tk.VERTICAL, command=self.report_runs_tree.yview)
        run_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.report_runs_tree.configure(yscrollcommand=run_scroll.set)

        self.report_jobs_tree = ttk.Treeview(job_frame, columns=("title", "company", "place", "salary", "status", "reason"), show="headings", selectmode="browse")
        for key, title, width in (("title", "Cargo", 220), ("company", "Empresa", 150), ("place", "Cidade / modalidade", 160), ("salary", "Salário", 170), ("status", "Resultado", 145), ("reason", "Motivo", 260)):
            self.report_jobs_tree.heading(key, text=title)
            self.report_jobs_tree.column(key, width=width, anchor=tk.W)
        self.report_jobs_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        job_scroll = ttk.Scrollbar(job_frame, orient=tk.VERTICAL, command=self.report_jobs_tree.yview)
        job_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.report_jobs_tree.configure(yscrollcommand=job_scroll.set)
        job_x_scroll = ttk.Scrollbar(job_frame, orient=tk.HORIZONTAL, command=self.report_jobs_tree.xview)
        job_x_scroll.pack(side=tk.BOTTOM, fill=tk.X)
        self.report_jobs_tree.configure(xscrollcommand=job_x_scroll.set)

        self.report_detail_text = scrolledtext.ScrolledText(detail_frame, wrap=tk.WORD, state=tk.DISABLED, font=("Consolas", 9))
        self.report_detail_text.pack(fill=tk.BOTH, expand=True)
        self.report_runs_tree.bind("<<TreeviewSelect>>", lambda _event: self._select_report_run())
        self.report_jobs_tree.bind("<<TreeviewSelect>>", lambda _event: self._select_report_job())
        self.report_runs_tree.bind("<Double-1>", lambda _event: self._select_report_run())
        self.report_jobs_tree.bind("<Double-1>", lambda _event: self._select_report_job())

        self._report_run_paths = {}
        self._report_job_paths = {}
        self._refresh_report_runs(window)

    def _refresh_report_runs(self, window=None):
        if not hasattr(self, "report_runs_tree") or not self.report_runs_tree.winfo_exists():
            return
        self.report_runs_tree.delete(*self.report_runs_tree.get_children())
        self._report_run_paths = {}
        config.JOB_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        for run_dir in sorted(config.JOB_REPORTS_DIR.iterdir(), key=lambda path: path.name, reverse=True):
            if not run_dir.is_dir():
                continue
            summary_path = run_dir / "relatorio_execucao.json"
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                summary = {"id_execucao": run_dir.name, "status": "relatorio incompleto", "total_vagas_lidas": 0}
            run_id = str(summary.get("id_execucao") or run_dir.name)
            item_id = self.report_runs_tree.insert("", tk.END, values=(
                summary.get("iniciada_em", ""), summary.get("status", "em andamento"),
                summary.get("total_vagas_lidas", 0),
            ), text=run_id)
            self._report_run_paths[item_id] = (run_dir, summary)
        if self.report_runs_tree.get_children():
            first = self.report_runs_tree.get_children()[0]
            self.report_runs_tree.selection_set(first)
            self.report_runs_tree.focus(first)
            self._select_report_run()
        elif hasattr(self, "report_detail_text"):
            self._set_report_detail("Nenhum relatório encontrado. Execute uma busca para gerar relatórios de vagas.")

    def _select_report_run(self):
        selection = self.report_runs_tree.selection()
        if not selection:
            return
        run_dir, summary = self._report_run_paths[selection[0]]
        self.report_jobs_tree.delete(*self.report_jobs_tree.get_children())
        self._report_job_paths = {}
        jobs_dir = run_dir / "vagas"
        if jobs_dir.is_dir():
            for job_path in sorted(jobs_dir.glob("*.json"), key=lambda path: path.name):
                try:
                    report = json.loads(job_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                job = report.get("vaga", {})
                place = " / ".join(value for value in (job.get("cidade"), job.get("regiao"), job.get("modalidade")) if value)
                item_id = self.report_jobs_tree.insert("", tk.END, values=(
                    job.get("title", "(cargo não identificado)"), job.get("company", ""), place,
                    format_salary(job.get("salario")) or format_salary(job.get("dados_site_empresa", {}).get("salario"))
                    or job.get("salario_exibido", ""),
                    report.get("status", report.get("avaliacao_relevancia", {}).get("resultado", "pendente")),
                    report.get("motivo") or report.get("erro") or (
                        "Motivo não registrado neste relatório antigo."
                        if report.get("status") == "ignorada" else ""
                    ),
                ))
                self._report_job_paths[item_id] = job_path
        self._set_report_detail(json.dumps(summary, ensure_ascii=False, indent=2))

    def _select_report_job(self):
        selection = self.report_jobs_tree.selection()
        if not selection:
            return
        report_path = self._report_job_paths.get(selection[0])
        if not report_path:
            return
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self._set_report_detail(json.dumps(report, ensure_ascii=False, indent=2))
        except (OSError, json.JSONDecodeError) as error:
            self._set_report_detail(f"Não foi possível ler este relatório:\n{error}")

    def _set_report_detail(self, content: str):
        self.report_detail_text.configure(state=tk.NORMAL)
        self.report_detail_text.delete("1.0", tk.END)
        self.report_detail_text.insert(tk.END, content)
        self.report_detail_text.configure(state=tk.DISABLED)

    def _open_reports_folder(self):
        config.JOB_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(config.JOB_REPORTS_DIR))
        except AttributeError:
            import webbrowser
            webbrowser.open(config.JOB_REPORTS_DIR.as_uri())
        except OSError as error:
            messagebox.showerror("Relatórios", f"Não foi possível abrir a pasta:\n{error}", parent=self)

    @staticmethod
    def _load_custom_role_terms() -> list:
        try:
            saved = json.loads(config.CUSTOM_ROLE_TERMS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [term for term in saved if isinstance(term, str) and term.strip()] if isinstance(saved, list) else []

    def _select_excluded_role_terms(self):
        from services.ai_service import DEFAULT_EXCLUDED_ROLE_TERMS

        dialog = tk.Toplevel(self)
        dialog.title("Selecionar cargos a excluir")
        dialog.geometry("560x540")
        dialog.transient(self)
        dialog.grab_set()

        tk.Label(
            dialog,
            text="Selecione títulos que devem ser ignorados na avaliação de relevância.",
            wraplength=490,
        ).pack(padx=12, pady=(12, 6), anchor="w")
        add_frame = tk.Frame(dialog)
        add_frame.pack(fill=tk.X, padx=12, pady=(0, 6))
        new_terms_entry = tk.Entry(add_frame)
        new_terms_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        placeholder = "Digite cargos separados por vírgula"
        new_terms_entry.insert(0, placeholder)

        def clear_placeholder(_event=None):
            if new_terms_entry.get() == placeholder:
                new_terms_entry.delete(0, tk.END)

        for event in ("<FocusIn>", "<Button-1>", "<Key>"):
            new_terms_entry.bind(event, clear_placeholder)

        list_frame = tk.Frame(dialog)
        list_frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=6)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        listbox = tk.Listbox(list_frame, selectmode=tk.MULTIPLE, yscrollcommand=scrollbar.set, exportselection=False)
        listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=listbox.yview)

        terms = list(dict.fromkeys(
            (*DEFAULT_EXCLUDED_ROLE_TERMS, *self._load_custom_role_terms(), *self.excluded_role_terms)
        ))
        selected = set(self.excluded_role_terms)
        for index, term in enumerate(terms):
            listbox.insert(tk.END, term)
            if term in selected:
                listbox.selection_set(index)

        def add_terms():
            clear_placeholder()
            positions = {term.casefold(): index for index, term in enumerate(terms)}
            for candidate in new_terms_entry.get().split(","):
                term = candidate.strip()
                if not term:
                    continue
                key = term.casefold()
                if key not in positions:
                    positions[key] = len(terms)
                    terms.append(term)
                    listbox.insert(tk.END, term)
                listbox.selection_set(positions[key])
                listbox.see(positions[key])
            new_terms_entry.delete(0, tk.END)

        tk.Button(add_frame, text="Adicionar", command=add_terms).pack(side=tk.LEFT, padx=(6, 0))
        new_terms_entry.bind("<Return>", lambda _event: add_terms())

        actions = tk.Frame(dialog)
        actions.pack(fill=tk.X, padx=12, pady=(0, 12))
        tk.Button(actions, text="Selecionar todos", command=lambda: listbox.selection_set(0, tk.END)).pack(side=tk.LEFT)
        tk.Button(actions, text="Limpar", command=lambda: listbox.selection_clear(0, tk.END)).pack(side=tk.LEFT, padx=6)

        # A click also marks or unmarks, so the button names the term it would remove.
        removable = {"index": None}
        remove_button = tk.Button(actions, text="Remover termo", state=tk.DISABLED)
        remove_button.pack(side=tk.LEFT)

        def point_at(index):
            custom = 0 <= index < len(terms) and terms[index] not in DEFAULT_EXCLUDED_ROLE_TERMS
            removable["index"] = index if custom else None
            name = terms[index] if custom else ""
            remove_button.config(
                text=f"Remover \"{name if len(name) <= 24 else name[:23] + '…'}\"" if custom else "Remover termo",
                state=tk.NORMAL if custom else tk.DISABLED,
            )

        def remove_term():
            index = removable["index"]
            if index is not None:
                del terms[index]
                listbox.delete(index)
                point_at(-1)

        remove_button.config(command=remove_term)
        listbox.bind("<ButtonRelease-1>", lambda event: point_at(listbox.nearest(event.y)))
        listbox.bind("<KeyRelease>", lambda _event: point_at(listbox.index(tk.ACTIVE)))

        def apply_selection():
            add_terms()  # Include what was typed but not added yet.
            selected_terms = tuple(terms[index] for index in listbox.curselection())
            try:
                config.DATA_DIR.mkdir(parents=True, exist_ok=True)
                config.CUSTOM_ROLE_TERMS_FILE.write_text(
                    json.dumps([term for term in terms if term not in DEFAULT_EXCLUDED_ROLE_TERMS],
                               ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                config.AI_EXCLUDED_ROLE_TERMS_FILE.write_text(
                    json.dumps(selected_terms, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError as exc:
                messagebox.showerror(
                    "Não foi possível salvar",
                    f"Não foi possível salvar os cargos excluídos: {exc}",
                    parent=dialog,
                )
                return
            config.AI_EXCLUDED_ROLE_TERMS = selected_terms
            self.excluded_role_terms = selected_terms
            self.excluded_terms_summary_var.set(f"{len(self.excluded_role_terms)} selecionados")
            dialog.destroy()

        tk.Button(actions, text="Aplicar", command=apply_selection).pack(side=tk.RIGHT)

    def check_and_start_chrome_debug(self) -> bool:
        self.update_log_visual("Verificando porta de depuração do Chrome (9222)...")
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1)
        result = sock.connect_ex(('127.0.0.1', 9222))
        sock.close()

        if result == 0:
            self.update_log_visual("Porta 9222 já está em uso. Assumindo que o Chrome já está rodando.")
            return True
        else:
            self.update_log_visual("Porta 9222 livre. Iniciando Chrome em modo de depuração...")
            try:
                subprocess.Popen([
                    config.CHROME_EXECUTABLE_PATH,
                    "--remote-debugging-port=9222",
                    f"--user-data-dir={config.CHROME_DEBUG_PROFILE_PATH}",
                ])
                self.update_log_visual("Aguardando o Chrome abrir a porta de depuração...")
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                        probe.settimeout(0.25)
                        if probe.connect_ex(("127.0.0.1", 9222)) == 0:
                            return True
                    time.sleep(0.2)
                self.update_log_visual("ERRO: O Chrome não abriu a porta de depuração dentro do limite.")
                return False
            except FileNotFoundError:
                error_msg = "ERRO: Não foi possível encontrar o Chrome. Confira CHROME_EXECUTABLE_PATH no .env."
                self.update_log_visual(error_msg)
                logging.error(error_msg)
                messagebox.showerror("Erro de Configuração", error_msg)
                return False
            except Exception as e:
                error_msg = f"ERRO ao iniciar o Chrome: {sanitize_text(e)}"
                self.update_log_visual(error_msg)
                logging.error(error_msg)
                messagebox.showerror("Erro Inesperado", error_msg)
                return False

    def start_bot(self):
        self._save_search_text()
        # Desabilita botões e campos de texto
        self.start_button.config(state=tk.DISABLED)
        self.application_mode_combo.config(state=tk.DISABLED)
        for check in self.work_type_checks:
            check.config(state=tk.DISABLED)
        self.entry_keywords.config(state=tk.DISABLED)
        self.entry_location.config(state=tk.DISABLED)
        self.entry_ignored_sites.config(state=tk.DISABLED)
        self.excluded_terms_button.config(state=tk.DISABLED)
        
        logging.info("Iniciando processo do Bot.")
        logging.info("Filtros de busca configurados; valores omitidos do log.")

        if not self.check_and_start_chrome_debug():
            self.reset_ui()
            return

        self.pause_button.config(state=tk.NORMAL)
        self.stop_button.config(state=tk.NORMAL)
        
        self.pause_event.set()
        self.stop_event.clear()

        application_mode = APPLICATION_MODES[self.application_mode_var.get()]
        keywords = self.keywords_var.get()
        location = self.location_var.get()
        work_type = ", ".join(name for name, chosen in self.work_type_vars.items() if chosen.get()) or "Todas"
        excluded_role_terms = self.excluded_role_terms
        ignored_sites = config.parse_sites(self.ignored_sites_var.get())
        for site in ignored_sites:
            if "." not in site:
                self.update_log_visual(f"AVISO: '{site}' não é um endereço completo de site e não terá efeito. Exemplo: bne.com.br")

        self.bot_thread = threading.Thread(
            target=bot_thread_worker,
            args=(self.status_queue, self.answer_queue, self.pause_event, self.stop_event, application_mode, keywords, location, work_type, excluded_role_terms, ignored_sites),
            daemon=True
        )
        self.bot_thread.start()

    def update_log_visual(self, message):
        """Atualiza apenas o terminal da interface."""
        self.log_text.config(state=tk.NORMAL)
        timestamp = time.strftime("%H:%M:%S")
        tag = "error" if "ERRO" in message or "FAIL" in message else (
            "warning" if "AVISO" in message or "AÇÃO NECESSÁRIA" in message else (
                "success" if "sucesso" in message.lower() or "enviada" in message.lower() else None
            )
        )
        self.log_text.insert(tk.END, f"[{timestamp}] {message}\n", tag or ())
        self.log_text.config(state=tk.DISABLED)
        self.log_text.see(tk.END)

    def _update_activity_visual(self, message):
        """Turn bot status events into a visible phase and job progress indicator."""
        job_match = re.search(r"Verificando vaga\s+(\d+)\s+de\s+(\d+)", message, re.IGNORECASE)
        if job_match:
            current, total = map(int, job_match.groups())
            self.activity_state_var.set("Analisando vagas")
            self.activity_detail_var.set(message)
            self.activity_progress.configure(maximum=max(total, 1), value=current - 1)
            self.progress_text_var.set(f"Vaga {current} de {total}")
            self.activity_state_label.configure(foreground="#1565c0")
            return

        step_match = re.search(r"\[Etapa\s+(\d+)\]\s+Tela:\s+'([^']+)'\s+\(estado:\s*([^)]*)\)", message)
        if step_match:
            step, title, state = step_match.groups()
            self.activity_state_var.set(f"Candidatura • etapa {step}")
            self.activity_detail_var.set(f"Tela: {title} ({state})")
            self.activity_state_label.configure(foreground="#6a1b9a")
            return

        lowered = message.casefold()
        if "thread do bot encerrada" in lowered:
            stopped = self.stop_event.is_set()
            self.activity_state_var.set("Processo parado" if stopped else "Processo concluído")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#c62828" if stopped else "#2e7d32")
            if not stopped:
                self.activity_progress.configure(maximum=100, value=100)
                self.progress_text_var.set("Processamento concluído")
        elif "aplicação pausada" in lowered or "status: pausado" in lowered:
            self.activity_state_var.set("Pausado")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#ef6c00")
        elif "ação necessária" in lowered:
            self.activity_state_var.set("Aguardando sua resposta")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#ef6c00")
        elif "candidatura enviada com sucesso" in lowered:
            self.activity_state_var.set("Candidatura enviada")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#2e7d32")
        elif "pausa entre vagas" in lowered:
            self.activity_state_var.set("Intervalo entre vagas")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#ef6c00")
        elif "retomando" in lowered or "retomada" in lowered:
            self.activity_state_var.set("Em execução")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#1565c0")
        elif "erro" in lowered or "falha" in lowered:
            self.activity_state_var.set("Atenção necessária")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#c62828")
        elif any(token in lowered for token in ("buscando vagas", "iniciando", "processando:", "clicando", "aguardando")):
            self.activity_state_var.set("Em execução")
            self.activity_detail_var.set(message)
            self.activity_state_label.configure(foreground="#1565c0")

    def check_queue(self):
        try:
            message = self.status_queue.get_nowait()
            
            # Se for uma mensagem de erro ou aviso, salva no arquivo de log
            if "ERRO" in message or "FAIL" in message:
                logging.error(sanitize_text(message))
            elif "AVISO" in message:
                logging.warning(sanitize_text(message))
            elif not message.startswith("USER_INPUT_REQUIRED|"):
                logging.info(sanitize_text(message))

            if message.startswith("USER_INPUT_REQUIRED|"):
                question = message.split("|", 1)[1]
                self._update_activity_visual(f"AÇÃO NECESSÁRIA: {question}")
                self.update_log_visual(f"AÇÃO NECESSÁRIA: O robô precisa da sua resposta para a pergunta: '{question}'")
                logging.warning(f"Intervenção manual solicitada: {sanitize_text(question)}")
                
                self.pause_button.config(state=tk.DISABLED)
                self.resume_button.config(state=tk.DISABLED)
                answer = AnswerDialog(
                    self, question, getattr(message, "options", ()), getattr(message, "suggestion", ""),
                    getattr(message, "origin", ""), getattr(message, "notice", ""),
                ).ask()
                
                self.answer_queue.put(answer)
                if answer:
                    msg = "Sua resposta foi enviada ao robô."
                    self.update_log_visual(msg)
                    logging.info(msg)
                else:
                    msg = "Você cancelou a pergunta. O robô irá pular a candidatura."
                    self.update_log_visual(msg)
                    logging.warning(msg)
                    
                if not self.stop_event.is_set():
                    self.pause_button.config(state=tk.NORMAL)
            else:
                self._update_activity_visual(message)
                self.update_log_visual(message)
                if "Aplicação pausada." in message:
                    self.pause_button.config(state=tk.DISABLED)
                    self.resume_button.config(state=tk.NORMAL)
                if "Aba externa fechada. Retomando automaticamente..." in message:
                    self.pause_button.config(state=tk.NORMAL)
                    self.resume_button.config(state=tk.DISABLED)
                if "--- THREAD DO BOT ENCERRADA ---" in message:
                    logging.info("Thread do bot encerrada.")
                    self.reset_ui()
        except queue.Empty:
            pass
        finally:
            self.after(200, self.check_queue)

    def pause_bot(self):
        logging.info("Bot pausado pelo usuário.")
        self.pause_event.clear()
        self.pause_button.config(state=tk.DISABLED)
        self.resume_button.config(state=tk.NORMAL)

    def resume_bot(self):
        logging.info("Bot retomado pelo usuário.")
        self.pause_event.set()
        self.resume_button.config(state=tk.DISABLED)
        self.pause_button.config(state=tk.NORMAL)

    def stop_bot(self):
        logging.warning("Bot parado pelo usuário.")
        self.stop_event.set()
        self.pause_event.set()
        self.stop_button.config(state=tk.DISABLED)
        self.pause_button.config(state=tk.DISABLED)
        self.resume_button.config(state=tk.DISABLED)
        
    def reset_ui(self):
        self.start_button.config(state=tk.NORMAL)
        self.application_mode_combo.config(state="readonly")
        for check in self.work_type_checks:
            check.config(state=tk.NORMAL)
        self.entry_keywords.config(state=tk.NORMAL)
        self.entry_location.config(state=tk.NORMAL)
        self.entry_ignored_sites.config(state=tk.NORMAL)
        self.excluded_terms_button.config(state=tk.NORMAL)
        self.pause_button.config(state=tk.DISABLED)
        self.resume_button.config(state=tk.DISABLED)
        self.stop_button.config(state=tk.DISABLED)

    def on_closing(self):
        if self.bot_thread and self.bot_thread.is_alive():
            if messagebox.askyesno("Sair", "O robô está em execução. Deseja pará-lo e sair?"):
                logging.warning("Aplicação encerrada com o robô em execução.")
                self.stop_event.set()
                self.pause_event.set()
                self._save_search_text()
                self.destroy()
        else:
            logging.info("Aplicação encerrada.")
            self._save_search_text()
            self.destroy()

if __name__ == "__main__":
    app = ControlPanelApp()
    app.mainloop()
