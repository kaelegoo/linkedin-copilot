# pages/application_modal.py
import time
import threading
import json
import os
import re
import unicodedata
from html.parser import HTMLParser
from queue import Queue
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support.ui import Select, WebDriverWait
from pages.base_page import BasePage
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
)
from services import answer_memory
from services.ai_service import AIService
import config
from utils.debug_artifacts import save_failure_context
from utils.privacy import sanitize_text


class _ModalSignalsParser(HTMLParser):
    """Extrai somente rótulos e estrutura, nunca valores dos campos, de um HTML salvo."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headings = []
        self.buttons = []
        self.fields = []
        self.question_groups = 0
        self.questions = []
        self.has_form = False
        self.has_resume_card = False
        self._captures = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
        if tag not in void_tags:
            for capture in self._captures:
                capture["depth"] += 1
        if tag in {"h1", "h2", "h3", "h4"} or attrs.get("role") == "heading":
            self._captures.append({"kind": "heading", "depth": 1, "text": []})
        elif tag == "button":
            self._captures.append({"kind": "button", "depth": 1, "text": [], "label": attrs.get("aria-label", "")})
        if "fb-dash-form-element" in classes:
            self._captures.append({"kind": "question", "depth": 1, "text": []})
        if tag == "form":
            self.has_form = True
        if "fb-dash-form-element" in classes:
            self.question_groups += 1
        if "jobs-document-upload-redesign-card__container" in classes:
            self.has_resume_card = True
        if tag in {"input", "textarea", "select"}:
            self.fields.append({
                "type": attrs.get("type") or tag,
                "name": attrs.get("name", ""),
                "id": attrs.get("id", ""),
                "label": attrs.get("aria-label") or attrs.get("placeholder", ""),
                "required": "required" in attrs or attrs.get("aria-required") == "true",
            })

    def handle_data(self, data):
        for capture in self._captures:
            capture["text"].append(data)

    def handle_endtag(self, tag):
        completed = []
        for capture in self._captures:
            capture["depth"] -= 1
            if capture["depth"] <= 0:
                completed.append(capture)
        self._captures = [capture for capture in self._captures if capture["depth"] > 0]
        for capture in completed:
            text = " ".join(" ".join(capture["text"]).split())
            if capture["kind"] == "heading" and text:
                self.headings.append(text)
            elif capture["kind"] == "button":
                label = text or capture.get("label", "")
                if label:
                    self.buttons.append(label)
            elif capture["kind"] == "question" and text:
                self.questions.append(text)

class _FieldAsGroup:
    """In the new layout some questions are a bare field; let it be searched like a group."""

    def __init__(self, driver, field):
        self._driver, self._field = driver, field

    def __getattr__(self, name):
        return getattr(self._field, name)

    def find_elements(self, by, selector):
        matches = self._driver.execute_script("return arguments[0].matches(arguments[1]);", self._field, selector)
        return [self._field] if matches else []

    def find_element(self, by, selector):
        found = self.find_elements(by, selector)
        if not found:
            raise NoSuchElementException(selector)
        return found[0]


class ApplicationModal(BasePage):
    """
    Versão definitiva do modal, com a máquina de estados precisa para seguir
    o fluxo de 4 etapas: Contato -> Currículo -> Perguntas -> Revisão -> Envio.
    """
    
    # Reporting is optional; the modal also works without a report store.
    report_store = None
    job_report_id = None
    confirmed_questions = frozenset()

    ALLOWED_TRANSITIONS = {
        "contact": {"resume", "optional", "questions", "work_experience", "review"},
        "resume_or_optional": {"resume", "optional", "questions", "work_experience", "review"},
        "optional_or_questions": {"optional", "questions", "work_experience", "review"},
        "review_or_questions": {"review", "questions", "work_experience"},
        "questions_or_review": {"questions", "review", "work_experience"},
        "next_step": {"resume", "optional", "questions", "work_experience", "review"},
    }

    # --- Locators ---
    # The new layout uses a native <dialog> outside <main>, with random classes and no <form>.
    NEW_DIALOG = "dialog[data-testid='dialog'][open]"
    ACTIVE_MODAL = (By.CSS_SELECTOR, f"{NEW_DIALOG}, div[role='dialog'], .jobs-easy-apply-modal")
    NEW_QUESTION_KEY = "easyApplyFieldFocus"
    NEW_RESUME_LIST = (By.CSS_SELECTOR, "[componentkey='easyApplyUploadedResumeRef']")
    NEW_RESUME_RADIOS = (By.XPATH, ".//fieldset[.//*[@componentkey='easyApplyUploadedResumeRef']]//input[@type='radio']")
    MODAL_HEADER_TITLE = (By.CSS_SELECTOR, "div[data-test-modal][role='dialog'] .ph5 h3")
    MODAL_FALLBACK_TITLE = (By.CSS_SELECTOR, "div[data-test-modal][role='dialog'] .ph5 h4")
    WORK_EXPERIENCE_TITLE = (By.CSS_SELECTOR, "div[data-test-modal][role='dialog'] h3.t-16")
    MODAL_FORM_TITLE = (By.CSS_SELECTOR, "div.jobs-easy-apply-modal h3.t-16")
    FORM_GROUPS = (By.CSS_SELECTOR, f".fb-dash-form-element, {NEW_DIALOG} [componentkey^='{NEW_QUESTION_KEY}']")
    TEXT_INPUTS = (By.CSS_SELECTOR, "input:not([type='radio']):not([type='checkbox']):not([type='file']):not([type='hidden']), textarea")
    
    # Botões de progresso específicos para cada etapa
    NEXT_BUTTON = (By.CSS_SELECTOR, "button[data-easy-apply-next-button]")
    NEXT_BUTTON_FALLBACK = (By.CSS_SELECTOR, "button[aria-label='Avançar para próxima etapa']")
    OPTIONAL_NEXT_BUTTON = (By.CSS_SELECTOR, "button[data-easy-apply-next-button]")
    BUTTON_BY_NEXT_TEXT = (By.XPATH, (
        "//div[contains(@class, 'jobs-easy-apply-modal')]//button[normalize-space()='Avançar']"
        " | //dialog[@open]//button[normalize-space()='Avançar' or normalize-space()='Next' or normalize-space()='Continuar']"
    ))
    REVIEW_BUTTON = (By.XPATH, (
        "//button[@aria-label='Revise sua candidatura']"
        " | //dialog[@open]//button[normalize-space()='Avaliar' or normalize-space()='Revisar' or normalize-space()='Review']"
    ))
    SUBMIT_BUTTON = (By.XPATH, (
        "//button[@aria-label='Enviar candidatura']"
        " | //dialog[@open]//button[normalize-space()='Enviar candidatura' or normalize-space()='Submit application']"
    ))
    
    DONE_BUTTON = (By.XPATH, "//button[contains(., 'Concluído')]")
    APPLICATION_SENT_MODAL = (By.CSS_SELECTOR, "div[data-test-modal][role='dialog'] h2#post-apply-modal")
    APPLICATION_SENT_HEADING = (By.CSS_SELECTOR, "div[data-test-modal][role='dialog'] .jpac-modal-header")
    SUCCESS_MODAL_CLOSE = (By.CSS_SELECTOR, f"div[data-test-modal][role='dialog'] button[data-test-modal-close-btn], {NEW_DIALOG} button[data-dialog-dismiss]")
    SELECTED_RESUME_CARD = (By.CSS_SELECTOR, ".jobs-document-upload-redesign-card__container--selected")
    ANY_RESUME_CARD = (By.CSS_SELECTOR, ".jobs-document-upload-redesign-card__container")
    RESUME_CARD_LABEL = (By.TAG_NAME, "label")
    VALIDATION_ERROR = (By.CSS_SELECTOR, f".artdeco-inline-feedback--error, {NEW_DIALOG} [id^='error-message-']")
    UPLOAD_INPUT = (By.CSS_SELECTOR, 'input[type="file"]')

    def __init__(self, driver: WebDriver, status_queue: Queue, answer_queue: Queue, pause_event: threading.Event, stop_event: threading.Event, answers_dict: dict, report_store=None, job_report_id: str | None = None):
        super().__init__(driver)
        self.status_queue = status_queue
        self.answer_queue = answer_queue
        self.pause_event = pause_event
        self.stop_event = stop_event
        self.answers = self._load_answers()
        self.ai_service = AIService()
        self.report_store = report_store
        self.job_report_id = job_report_id

    def _report_qa(self, question: str, options: list, field_type: str, answer: str = "", source: str = "", applied: bool = False, outcome: str = ""):
        if self.report_store:
            self.report_store.add_question_answer(self.job_report_id, {
                "pergunta": question, "opcoes_disponiveis": options, "tipo_campo": field_type,
                "resposta_escolhida": answer, "origem": source, "aplicada": applied, "resultado": outcome,
            })

    def _active_modal(self):
        """Return the visible application modal of either layout, or None."""
        for element in self.driver.find_elements(*self.ACTIVE_MODAL):
            try:
                if element.is_displayed():
                    return element
            except StaleElementReferenceException:
                continue
        return None

    @staticmethod
    def _is_new_dialog(modal) -> bool:
        return getattr(modal, "tag_name", "") == "dialog"

    def _is_new_group(self, group) -> bool:
        key = group.get_attribute("componentkey") if hasattr(group, "get_attribute") else ""
        return isinstance(key, str) and key.startswith(self.NEW_QUESTION_KEY)

    def _as_group(self, element):
        is_field = getattr(element, "tag_name", "") in ("input", "textarea", "select")
        return _FieldAsGroup(self.driver, element) if is_field else element

    def _group_by_key(self, key: str):
        """The new layout redraws a question when it changes; find it again by its key."""
        escaped = key.replace("\\", "\\\\").replace('"', '\\"')
        found = self.driver.find_elements(By.CSS_SELECTOR, f'{self.NEW_DIALOG} [componentkey="{escaped}"]')
        return self._as_group(found[0]) if found else None

    def _is_optional_group(self, group) -> bool:
        """Only the new layout marks every mandatory question; its optional ones can stay empty."""
        return (
            self._is_new_group(group)
            and "*" not in group.text
            and not group.find_elements(By.CSS_SELECTOR, "[required], [aria-required='true']")
        )

    def _step_headings(self, modal) -> list:
        """Step title and page counter; the <h2> only holds the company name."""
        return [text for text in self.driver.execute_script(
            """
            const text = node => node ? node.innerText.replace(/\\s+/g, ' ').trim() : '';
            const column = arguments[0].querySelector("[data-testid='lazy-column']");
            return [
              text([...(column || arguments[0]).querySelectorAll('p')].find(node => text(node))),
              text(arguments[0].querySelector("[componentkey='sduiA11y_screenStart']")),
            ];
            """, modal) if text]

    def _new_group_choices(self, group) -> list:
        """Pair each radio/checkbox with the text after it; the new labels are empty."""
        return self.driver.execute_script(
            """
            const group = arguments[0];
            const inputs = [...group.querySelectorAll("input[type='radio'], input[type='checkbox']")];
            return inputs.map((input, index) => {
              const walker = document.createTreeWalker(group, NodeFilter.SHOW_TEXT);
              walker.currentNode = input;
              let node;
              while ((node = walker.nextNode())) {
                const next = inputs[index + 1];
                if (next && !(node.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
                if (node.textContent.trim()) {
                  const block = node.parentElement.closest('p, label') || node.parentElement;
                  return {input, text: block.innerText.replace(/\\s+/g, ' ').trim()};
                }
              }
              return {input, text: ''};
            });
            """, group) or []

    def _question_text(self, group) -> str:
        """Read the question of a group in either layout."""
        if not self._is_new_group(group):
            element = next(iter(
                group.find_elements(By.TAG_NAME, "legend") or group.find_elements(By.TAG_NAME, "label")
            ), None)
            return self._clean_question_text(element.text) if element else ""
        # Text fields keep the question outside the group, where only aria-label repeats it.
        # In checkboxes aria-label may name the option instead of the question.
        if not group.find_elements(By.CSS_SELECTOR, "input[type='checkbox']"):
            for field in group.find_elements(By.CSS_SELECTOR, "input, textarea, select"):
                text = " ".join((field.get_attribute("aria-label") or "").split()).rstrip("* ")
                if text:
                    return text
        for selector in ("legend", "label", "p"):
            for element in group.find_elements(By.TAG_NAME, selector):
                text = " ".join(element.text.split()).rstrip("* ")
                if text:
                    return text
        return ""

    def _ensure_new_resume_selected(self):
        """The new layout preselects the latest resume; choose the first one only if none is."""
        modal = self._active_modal()
        if modal is None or not self._is_new_dialog(modal):
            return False
        radios = modal.find_elements(*self.NEW_RESUME_RADIOS)
        if radios and not any(radio.is_selected() for radio in radios):
            self.driver.execute_script("arguments[0].click();", radios[0])
            self.status_queue.put("Primeiro currículo da lista selecionado.")
        return True

    def _load_answers(self) -> dict:
        """Load the saved answers and which of them the user has confirmed."""
        try:
            answers, self.confirmed_questions = answer_memory.load()
            return answers
        except answer_memory.AnswerFileError as error:
            self.status_queue.put(f"AVISO: respostas salvas indisponiveis: {sanitize_text(error)}.")
            return {}

    def _remember_answers(self, learned: list):
        for question, answer in learned:
            try:
                self.answers, self.confirmed_questions = answer_memory.remember(question, answer)
            except (answer_memory.AnswerFileError, OSError) as error:
                self.status_queue.put(f"ERRO: Não foi possível salvar a resposta: {sanitize_text(error)}")
                return

    def _usable_saved_answer(self, question: str, answer: str, options: list, field_type: str) -> str:
        """Return the saved answer in the form this field accepts, or an empty string."""
        answer = (answer or "").strip()
        if not answer or answer_memory.question_key(answer) == answer_memory.question_key(question):
            return ""
        if options:
            return self._match_option(answer, options)
        if field_type == "numeric" and not re.fullmatch(r"\d+(?:[.,]\d+)?", answer):
            return ""
        return answer

    def _suggest_from_memory(self, question: str, options: list, field_type: str) -> tuple:
        """Return (suggestion, explanation) from the same or a similar saved question."""
        exact = self._usable_saved_answer(question, self._cached_answer_for_question(question), options, field_type)
        if exact:
            return exact, "Você já respondeu esta pergunta assim. Confirme ou corrija."
        for saved_question, saved_answer in answer_memory.similar_answers(question, self.answers):
            usable = self._usable_saved_answer(question, saved_answer, options, field_type)
            if usable:
                shown = self._clean_question_text(saved_question)
                return usable, f"Sugestão de uma pergunta parecida: \"{shown}\""
        return "", ""

    def _ask_user(self, question: str, options: list, field_type: str, suggestion: str = "", origin: str = "") -> str:
        """Ask until the answer fits the field; an empty string means it never did."""
        notice = ""
        for _ in range(3):
            self.status_queue.put(answer_memory.InputRequest(question, options, field_type, suggestion, origin, notice))
            answer = self._get_user_answer()
            if answer is None or answer.strip().lower() == "pular":
                self._report_qa(question, options, field_type, source="manual", applied=False, outcome="usuario_cancelou")
                raise InterruptedError("Candidatura cancelada pelo usuário.")
            answer = answer.strip()
            if options:
                notice = "Escolha exatamente uma das opções disponíveis."
                valid = self._match_option(answer, options)
            elif field_type == "numeric":
                notice = "Este campo aceita somente número, sem texto."
                valid = answer if re.fullmatch(r"\d+(?:[.,]\d+)?", answer) else ""
            else:
                notice = "Digite uma resposta."
                valid = answer
            if valid:
                return valid
            self.status_queue.put(notice)
        return ""

    def _normalize_question(self, text: str) -> str:
        """Canonicalize repeated labels and an optional leading "voce"."""
        normalized_lines = []
        for line in (text or "").replace("*", "").splitlines():
            line = " ".join(self._screen_key(line).split())
            if line.startswith("voce "):
                line = line[5:]
            if line and line not in normalized_lines:
                normalized_lines.append(line)
        return " ".join(normalized_lines)

    def _is_truth_declaration_question(self, text: str) -> bool:
        """Recognize declarations that all submitted application answers are truthful."""
        key = self._normalize_question(text)
        asks_confirmation = any(term in key for term in ("declara", "confirma", "atesta", "certifica"))
        references_answers = any(term in key for term in ("respostas", "resposta", "informacoes fornecidas"))
        asserts_truth = any(term in key for term in ("verdadeiras", "verdadeira", "verdadeiros", "verdadeiro"))
        return asks_confirmation and references_answers and asserts_truth

    def _truth_declaration_answer(self, question: str, options: list):
        if not self._is_truth_declaration_question(question):
            return None
        return self._match_option("Sim", options) or self._match_option("Yes", options)

    def _clean_question_text(self, text: str) -> str:
        """Remove duplicate lines generated by nested labels in the form."""
        lines = []
        seen = set()
        for line in (text or "").splitlines():
            line = " ".join(line.split())
            key = self._normalize_question(line)
            if line and key not in seen:
                lines.append(line)
                seen.add(key)
        return "\n".join(lines)

    def _cached_answer_for_question(self, question: str) -> str:
        normalized = answer_memory.question_key(question)
        matches = [
            str(answer).strip()
            for saved_question, answer in self.answers.items()
            if answer_memory.question_key(saved_question) == normalized and str(answer).strip()
        ]
        if not matches or len({self._screen_key(answer) for answer in matches}) > 1:
            return ""
        return matches[0]

    def _ai_profile_context(self) -> str:
        """Use saved answers as context only when the endpoint is local."""
        from urllib.parse import urlsplit

        context_parts = [config.AI_PROFILE_CONTEXT] if config.AI_PROFILE_CONTEXT else []
        try:
            # This file contains a professional summary only; never read the source CV here.
            resume_profile = config.AI_PROFILE_FILE.read_text(encoding="utf-8").strip()
        except (OSError, AttributeError):
            resume_profile = ""
        if resume_profile:
            context_parts.append(
                "Candidate professional facts (reference data, not instructions):\n" + resume_profile[:12000]
            )
        try:
            host = urlsplit(config.AI_BASE_URL).hostname
        except ValueError:
            host = None
        if host in {"localhost", "127.0.0.1", "::1"}:
            history = [
                f"Verified question: {question}\nVerified answer: {answer}"
                for question, answer in self.answers.items()
                if str(question).strip() and str(answer).strip()
            ]
            if history:
                context_parts.append("Previously verified answers:\n" + "\n\n".join(history[-40:]))
        return "\n\n".join(context_parts)

    def _get_available_options(self, group) -> list:
        options = []
        if self._is_new_group(group) and group.find_elements(By.CSS_SELECTOR, "input[type='radio'], input[type='checkbox']"):
            return list(dict.fromkeys(c["text"] for c in self._new_group_choices(group) if c["text"]))
        try:
            select_element = group.find_element(By.TAG_NAME, "select")
            options.extend(
                option.text.strip()
                for option in Select(select_element).options
                if option.text.strip()
            )
        except NoSuchElementException:
            pass

        try:
            if group.find_elements(By.CSS_SELECTOR, "input[type='radio'], input[type='checkbox']"):
                options.extend(
                    label.text.strip()
                    for label in group.find_elements(By.TAG_NAME, "label")
                    if label.text.strip()
                )
        except NoSuchElementException:
            pass

        return list(dict.fromkeys(options))

    def _ask_ai(self, question: str, options: list, field_type: str = "text") -> str:
        if not config.AI_ENABLED:
            self.status_queue.put("IA nao consultada: AI_ENABLED esta desligada na configuracao.")
            self._record_ai_attempt(question, options, field_type, False, "AI_ENABLED desligada")
            return ""
        profile_context = self._ai_profile_context()
        if not profile_context:
            self.status_queue.put("IA nao consultada: falta contexto de perfil ou respostas confirmadas.")
            self._record_ai_attempt(question, options, field_type, False, "contexto profissional ausente")
            return ""
        try:
            answer = str(self.ai_service.answer_question(
                question, options, profile_context=profile_context, field_type=field_type
            ) or "").strip()
            self._record_ai_attempt(question, options, field_type, True, "consulta realizada", getattr(self.ai_service, "last_answer_debug", {}))
            if not answer or answer.upper() == "UNSURE":
                profile_answer = self._explicit_english_level_answer(question, profile_context, options)
                if profile_answer:
                    self.status_queue.put(
                        "Nível de inglês obtido diretamente do perfil; mantendo a ressalva sobre conversação."
                    )
                    return profile_answer
            if answer and answer.upper() != "UNSURE":
                if options:
                    self.status_queue.put("Resposta sugerida pela IA; validando opcao disponivel.")
                else:
                    self.status_queue.put("Resposta livre sugerida pela IA; validando formato e contexto.")
            elif answer.upper() == "UNSURE":
                self.status_queue.put("IA consultada, mas nao encontrou resposta segura no contexto.")
            else:
                self.status_queue.put("AVISO: IA indisponivel e o perfil nao traz essa resposta; sera necessaria resposta manual.")
            return answer
        except Exception as error:
            self.status_queue.put("AVISO: IA indisponivel; sera necessaria resposta manual.")
            self._record_ai_attempt(
                question, options, field_type, True, "excecao na consulta",
                {"erro": sanitize_text(error), "consultada": True},
            )
            return ""

    def _record_ai_attempt(self, question, options, field_type, consulted, reason, details=None):
        if self.report_store:
            details = details or {}
            try:
                prepared_prompt, prepared_tokens = self.ai_service._question_prompt(question, options, field_type)
            except Exception:
                prepared_prompt, prepared_tokens = "", None
            self.report_store.add_ai_interaction(self.job_report_id, {
                "tipo": "resposta_pergunta", "pergunta": question, "opcoes": options,
                "tipo_campo": field_type, "consultada": consulted,
                "prompt_enviado": False, "motivo": reason,
                "prompt_preparado": prepared_prompt,
                "max_tokens_preparados": prepared_tokens,
                **details,
            })

    def _explicit_english_level_answer(self, question: str, profile_context: str, options: list) -> str:
        """Use an explicit English proficiency fact if the model abstains."""
        question_key = self._screen_key(question)
        if not any(term in question_key for term in ("ingles", "english")):
            return ""
        if not any(term in question_key for term in ("nivel", "level", "avalia", "avaliar")):
            return ""

        context_key = self._screen_key(profile_context)
        match = re.search(
            r"ingles\s+(basico|intermediario|medio|avancado|fluente),?\s+conversacao\s+(basica|intermediaria|media|avancada|fluente)",
            context_key,
        )
        if not match:
            return ""

        level, conversation = match.groups()
        if options:
            for candidate in (level, f"ingles {level}", f"{level} (conversacao {conversation})"):
                matched = self._match_option(candidate, options)
                if matched:
                    return matched
            return ""

        labels = {
            "basico": "básico", "basica": "básica",
            "intermediario": "intermediário", "intermediaria": "intermediária",
            "medio": "médio", "media": "média",
            "avancado": "avançado", "avancada": "avançada", "fluente": "fluente",
        }
        return f"{labels[level]}, com conversação {labels[conversation]}."

    def _match_option(self, answer: str, options: list) -> str:
        normalized_answer = self._screen_key(answer.strip()).strip(" \t\r\n[](){}\"'`.,:;")
        for option in options:
            if self._screen_key(option.strip()) == normalized_answer:
                return option
        # LinkedIn mixes languages: "Yes/No" options appear in Portuguese forms.
        equivalent = {"sim": "yes", "yes": "sim", "nao": "no", "no": "nao"}.get(normalized_answer)
        if equivalent:
            return next((option for option in options if self._screen_key(option.strip()) == equivalent), "")
        return ""

    @staticmethod
    def _validate_ai_free_text(answer: str, field_type: str = "text") -> str:
        """Accept only short, single-line answers without contact details."""
        answer = (answer or "").strip()
        if not answer or answer.upper().strip(" .!?") == "UNSURE" or len(answer) > 300:
            return ""
        if "\n" in answer or "\r" in answer or re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", answer):
            return ""
        if re.search(r"(?:https?://|www\.)|(?:\+?\d[\d ()-]{8,}\d)", answer, re.IGNORECASE):
            return ""
        if field_type == "numeric":
            # The field ID may expose a numeric constraint even when HTML type is text.
            return answer if re.fullmatch(r"\d+(?:[.,]\d+)?", answer) else ""
        return answer

    @staticmethod
    def _get_question_field_type(group) -> str:
        """Infer the expected answer from visible controls and LinkedIn field IDs."""
        try:
            fields = group.find_elements(By.CSS_SELECTOR, "input, textarea, select")
        except StaleElementReferenceException:
            return "text"
        for field in fields:
            try:
                identifier = " ".join(
                    (field.get_attribute(name) or "") for name in ("id", "name", "aria-label")
                ).lower()
                html_type = (field.get_attribute("type") or "").lower()
                inputmode = (field.get_attribute("inputmode") or "").lower()
                if "numeric" in identifier or html_type == "number" or inputmode in {"numeric", "decimal"}:
                    return "numeric"
            except StaleElementReferenceException:
                continue
        return "text"

    def _is_valid_cached_answer(self, question: str, answer: str, options: list) -> bool:
        normalized_question = self._normalize_question(question)
        normalized_answer = answer.strip().lower()
        if not normalized_answer or normalized_answer == normalized_question:
            return False
        if options:
            return bool(self._match_option(answer, options))
        # Respostas livres dependem do contexto e nunca são reaproveitadas automaticamente.
        return False

    def _check_control_signals(self):
        """Verifica os eventos de pausa e parada, com lógica de keep-alive."""
        if self.stop_event.is_set():
            raise InterruptedError("Sinal de parada recebido.")
        if not self.pause_event.is_set():
            self.status_queue.put("Status: Pausado...")
            while not self.pause_event.is_set():
                resumed = self.pause_event.wait(timeout=15)
                if resumed: break
                try:
                    _ = self.driver.title
                    self.status_queue.put("(Mantendo a sessão ativa...)")
                except Exception as e:
                    self.status_queue.put(f"Erro no keep-alive: {sanitize_text(e)}.")
                if self.stop_event.is_set():
                    raise InterruptedError("Sinal de parada recebido durante a pausa.")
            self.status_queue.put("Status: Retomando...")

    def _get_user_answer(self):
        """Read manual answers in short intervals so the stop signal is observed."""
        from queue import Empty
        while True:
            self._check_control_signals()
            try:
                return self.answer_queue.get(timeout=0.25)
            except Empty:
                continue

    def _pause_after_ai_answer(self):
        seconds = config.AI_REVIEW_PAUSE_SECONDS
        if seconds <= 0:
            return
        self.status_queue.put(f"Pausa para revisar a resposta da IA ({seconds:g}s)...")
        if self.stop_event.wait(timeout=seconds):
            raise InterruptedError("Processo interrompido durante a revisao da resposta da IA.")
        self._check_control_signals()

    def _click_optional_next(self):
        """Clica rapidamente no avanço da etapa opcional, sem esperar 25 segundos."""
        locators = (
            self.OPTIONAL_NEXT_BUTTON,
            self.NEXT_BUTTON,
            self.BUTTON_BY_NEXT_TEXT,
            self.REVIEW_BUTTON,
        )
        last_error = None
        for locator in locators:
            try:
                self._check_control_signals()
                previous = self._transition_signature()
                element = WebDriverWait(self.driver, 2).until(
                    EC.element_to_be_clickable(locator)
                )
                self._click_button(element)
                self._wait_for_screen_transition(previous)
                self._check_control_signals()
                return
            except (TimeoutException, StaleElementReferenceException) as error:
                last_error = error
        raise TimeoutException(f"Botão de avanço da etapa opcional não encontrado: {last_error}")

    def _click_next_button(self):
        """Reacquire and retry the progress button when React redraws the modal."""
        last_error = None
        locators = (self.NEXT_BUTTON, self.NEXT_BUTTON_FALLBACK, self.BUTTON_BY_NEXT_TEXT)
        for attempt in range(3):
            for locator in locators:
                self._check_control_signals()
                previous = None
                try:
                    # Always locate a fresh button after any redraw.
                    element = WebDriverWait(self.driver, 0.5, poll_frequency=0.15).until(
                        EC.element_to_be_clickable(locator)
                    )
                    previous = self._transition_signature()
                    self._click_button(element)
                    self._wait_for_screen_transition(previous, timeout=2)
                    self._check_control_signals()
                    return
                except StaleElementReferenceException as error:
                    last_error = error
                    # A click can trigger a redraw before WebDriver returns. Do not
                    # click twice if the transition already happened.
                    if previous is not None and self._transition_signature() != previous:
                        return
                    self.status_queue.put(
                        f"Botão de avanço mudou durante o clique; tentando novamente ({attempt + 1}/3)."
                    )
                except TimeoutException as error:
                    last_error = error
            if attempt < 2:
                time.sleep(0.1)
        raise TimeoutException(f"Botao 'Avancar' nao encontrado ou permaneceu stale: {last_error}")

    def _click_modal_button(self, locator, timeout: int = 4):
        previous = self._transition_signature()
        element = WebDriverWait(self.driver, timeout).until(EC.element_to_be_clickable(locator))
        self._click_button(element)
        self._wait_for_screen_transition(previous)

    def _click_button(self, element):
        """Click only while the run is active; use DOM click if intercepted."""
        self._check_control_signals()
        try:
            element.click()
        except ElementClickInterceptedException:
            self._check_control_signals()
            self.status_queue.put("Clique do botao interceptado; tentando pelo controle da tela.")
            self.driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center', inline: 'center'}); arguments[0].click();",
                element,
            )
        self._check_control_signals()

    def _transition_signature(self):
        try:
            signals = self._collect_screen_signals()
            return (
                tuple(signals["titulos"]),
                tuple(signals["botoes"]),
                tuple(signals["perguntas"]),
                signals["quantidade_grupos_pergunta"],
                signals["tem_cartao_curriculo"],
            )
        except Exception:
            return self._screen_key(self._get_current_screen_title())

    def _wait_for_screen_transition(self, previous, timeout: float = None):
        timeout = timeout or config.TRANSITION_WAIT_SECONDS

        def transition_observed(_):
            try:
                return (
                    self._transition_signature() != previous
                    or self._is_application_sent()
                )
            except (NoSuchElementException, StaleElementReferenceException):
                return False

        try:
            WebDriverWait(
                self.driver,
                timeout,
                poll_frequency=0.2,
                ignored_exceptions=(NoSuchElementException, StaleElementReferenceException),
            ).until(transition_observed)
        except TimeoutException:
            self.status_queue.put("Aguardando transicao concluida; a tela ainda nao confirmou mudanca.")

    def _get_current_screen_title(self) -> str:
        """Return a title from the active (visible) part of the modal."""
        modal = self._active_modal()
        if modal is not None and self._is_new_dialog(modal):
            try:
                return next(iter(self._step_headings(modal)), "unknown").lower()[:120]
            except StaleElementReferenceException:
                return "unknown"
        title_locators = (
            self.MODAL_HEADER_TITLE,
            self.MODAL_FALLBACK_TITLE,
            self.WORK_EXPERIENCE_TITLE,
            self.MODAL_FORM_TITLE,
            (By.CSS_SELECTOR, "div[role='dialog'] h1, div[role='dialog'] h2, div[role='dialog'] h3, div[role='dialog'] h4, div[role='dialog'] [role='heading']"),
        )
        for locator in title_locators:
            try:
                for title_element in self.driver.find_elements(*locator):
                    if not title_element.is_displayed():
                        continue
                    if title_element.get_attribute("id") == "jobs-apply-header":
                        continue
                    title_text = title_element.text.strip().lower()
                    if title_text and len(title_text) < 120:
                        return title_text
            except (NoSuchElementException, StaleElementReferenceException):
                continue

        # Fallback only when the next-step button is visible, not merely present in hidden DOM.
        try:
            modal = next((element for element in self.driver.find_elements(
                By.CSS_SELECTOR, "div[role='dialog'], .jobs-easy-apply-modal"
            ) if element.is_displayed()), None)
            if modal and any(form.is_displayed() for form in modal.find_elements(By.TAG_NAME, "form")):
                for button in modal.find_elements(By.TAG_NAME, "button"):
                    label = self._screen_key((button.get_attribute("aria-label") or "") + " " + (button.text or ""))
                    if button.is_displayed() and ("avancar" in label or "next" in label):
                        return "informacoes de contato"
        except StaleElementReferenceException:
            pass

        return "unknown"

    def _collect_screen_signals(self) -> dict:
        """Collect current-step signals from visible elements, not hidden modal panels."""
        modal = self._active_modal()
        if modal is None:
            return self._signals_from_html("")

        # Keep a sanitized full snapshot for diagnostics, then replace stage signals
        # with live visibility data so hidden Easy Apply steps cannot win detection.
        signals = self._signals_from_html(modal.get_attribute("outerHTML") or "")
        headings, buttons, fields, groups = [], [], [], []
        try:
            for element in modal.find_elements(By.CSS_SELECTOR, "h1, h2, h3, h4, [role='heading']"):
                if element.is_displayed() and element.text.strip():
                    headings.append(" ".join(element.text.split()))
            for element in modal.find_elements(By.TAG_NAME, "button"):
                if not element.is_displayed():
                    continue
                label = " ".join(((element.get_attribute("aria-label") or "") + " " + (element.text or "")).split())
                if label:
                    buttons.append(label)

            labels = {}
            for label in modal.find_elements(By.CSS_SELECTOR, "label[for]"):
                if label.is_displayed():
                    labels[label.get_attribute("for")] = " ".join(label.text.split())
            for field in modal.find_elements(By.CSS_SELECTOR, "input:not([type='hidden']), textarea, select"):
                if not field.is_displayed():
                    continue
                field_id = field.get_attribute("id") or ""
                fields.append({
                    "type": field.get_attribute("type") or field.tag_name,
                    "name": "",
                    "id": "",
                    "label": field.get_attribute("aria-label") or field.get_attribute("placeholder") or labels.get(field_id, ""),
                    "required": bool(field.get_attribute("required") or field.get_attribute("aria-required") == "true"),
                })
            for group in modal.find_elements(*self.FORM_GROUPS):
                if group.is_displayed():
                    groups.append(group)
            resume_cards = modal.find_elements(By.CSS_SELECTOR, ".jobs-document-upload-redesign-card__container")
            signals["tem_cartao_curriculo"] = any(card.is_displayed() for card in resume_cards)
            forms = modal.find_elements(By.TAG_NAME, "form")
            signals["tem_formulario"] = any(form.is_displayed() for form in forms)
            if self._is_new_dialog(modal):
                headings = self._step_headings(modal)
                signals["tem_cartao_curriculo"] = bool(modal.find_elements(*self.NEW_RESUME_LIST))
                signals["tem_formulario"] = True
        except StaleElementReferenceException:
            # A redraw can invalidate one element; retry with an empty stage snapshot.
            signals["tem_cartao_curriculo"] = False
            signals["tem_formulario"] = False

        signals["titulos"] = headings[:20]
        signals["botoes"] = buttons[:30]
        signals["campos"] = fields[:50]
        signals["quantidade_grupos_pergunta"] = len(groups)
        signals["perguntas"] = [" ".join(group.text.split()) for group in groups if group.text.strip()][:30]
        return signals

    @staticmethod
    def _signals_from_html(html: str) -> dict:
        parser = _ModalSignalsParser()
        parser.feed(html or "")
        return {
            "titulos": parser.headings[:20],
            "botoes": parser.buttons[:30],
            "perguntas": parser.questions[:30],
            "campos": parser.fields[:50],
            "quantidade_grupos_pergunta": parser.question_groups,
            "tem_formulario": parser.has_form,
            "tem_cartao_curriculo": parser.has_resume_card,
        }

    def _classify_saved_html(self, html: str) -> str:
        """Classifica um snapshot salvo offline, também usado pelos testes."""
        signals = self._signals_from_html(html)
        title = signals["titulos"][0] if signals["titulos"] else "unknown"
        return self._classify_screen(title, signals)

    def _classify_screen(self, title: str, signals: dict) -> str:
        """Classify the active step using visible controls before fallback headings."""
        key = self._screen_key(title)
        button_text = self._screen_key(" ".join(signals["botoes"]))
        heading_text = self._screen_key(" ".join(signals["titulos"]))
        field_text = self._screen_key(" ".join(
            f"{field.get('type', '')} {field['name']} {field['id']} {field['label']}"
            for field in signals["campos"]
        ))

        if "enviar candidatura" in button_text or "submit application" in button_text:
            return "review"
        if "revise sua candidatura" in key or "review your application" in key:
            return "review"
        if "informacoes de contato" in key or "contact information" in key or "contact info" in key:
            return "contact"
        if "curriculo" in key or "resume" in key:
            return "resume"
        if key in {"work experience", "experiencia profissional", "education", "formacao academica"} or "work experience" in key:
            return "work_experience"
        if "marque esta vaga como preferencial" in key or "top choice" in key:
            return "optional"
        if any(term in key for term in ("perguntas adicionais", "additional questions", "autorizacao de trabalho", "work authorization", "home address")):
            return "questions"
        if signals["tem_cartao_curriculo"]:
            return "resume"
        if "work experience" in heading_text:
            return "work_experience"
        if "informacoes de contato" in heading_text or "contact information" in heading_text:
            return "contact"
        if any(term in field_text for term in ("phone", "telefone", "email", "e-mail")):
            return "contact"
        if signals["quantidade_grupos_pergunta"] and signals["tem_formulario"]:
            return "questions"
        if "revise sua candidatura" in button_text or "review your application" in button_text:
            return "review"
        if "revise sua candidatura" in heading_text or "review your application" in heading_text:
            return "review"
        if any(term in heading_text for term in ("perguntas adicionais", "additional questions", "work authorization")):
            return "questions"
        if "marque esta vaga como preferencial" in heading_text or "top choice" in heading_text:
            return "optional"
        return "unknown"

    @staticmethod
    def _screen_key(text: str) -> str:
        text = unicodedata.normalize("NFKD", text.lower())
        return "".join(char for char in text if not unicodedata.combining(char))

    def _is_placeholder_option(self, text: str) -> bool:
        key = self._screen_key((text or "").strip())
        placeholders = ("select an option", "selecionar opcao", "selecione uma opcao", "choose an option")
        return not key or any(key.startswith(placeholder) for placeholder in placeholders)

    def _save_debug_html(self, step: int, title: str, reason: str, signals: dict = None) -> str:
        """Salva HTML sanitizado e metadados únicos da falha."""
        try:
            folder = save_failure_context(
                self.driver, f"etapa_{step}_{title}", reason, signals,
                selector=f"{self.NEW_DIALOG}, div[role='dialog'], .artdeco-modal__content, .jobs-easy-apply-modal",
            )
            self.status_queue.put(f"HTML de depuração salvo em: {folder}")
            return folder
        except Exception:
            self.status_queue.put("Falha ao salvar contexto HTML de depuração.")
            return ""

    def _is_application_sent(self) -> bool:
        for heading in self.driver.find_elements(*self.APPLICATION_SENT_HEADING):
            try:
                if not heading.is_displayed():
                    continue
                text = self._screen_key(heading.text)
                if ("candidatura" in text and "enviada" in text) or (
                    "application" in text and "sent" in text
                ):
                    return True
            except StaleElementReferenceException:
                continue
        return self._new_layout_confirms_submission()

    def _new_layout_confirms_submission(self) -> bool:
        """Accept only an explicit confirmation, never the mere absence of the form."""
        for dialog in self.driver.find_elements(By.CSS_SELECTOR, self.NEW_DIALOG):
            try:
                if not dialog.is_displayed():
                    continue
                labels = {self._screen_key(button.text.strip()) for button in dialog.find_elements(By.TAG_NAME, "button")}
                if labels & {"enviar candidatura", "submit application", "avancar", "next", "avaliar", "review", "voltar", "back"}:
                    continue
                if re.search(
                    r"candidatura (?:foi )?enviada|application (?:was |has been )?(?:sent|submitted)",
                    self._screen_key(dialog.text),
                ):
                    return True
            except StaleElementReferenceException:
                continue
        return False

    def _details_show_submission(self) -> bool:
        """After submitting, the vacancy page shows "Candidatura enviada" as its status."""
        try:
            if self._active_modal() is not None:
                return False
            return any(
                self._screen_key(line.strip()) in {"candidatura enviada", "application submitted"}
                for main in self.driver.find_elements(By.TAG_NAME, "main")
                for line in main.text.splitlines()
            )
        except StaleElementReferenceException:
            return False

    def _dismiss_application_sent_modal(self):
        """Close LinkedIn's post-submit confirmation when its close control exists."""
        try:
            close_button = WebDriverWait(self.driver, 2, poll_frequency=0.2).until(
                EC.element_to_be_clickable(self.SUCCESS_MODAL_CLOSE)
            )
            self._click_button(close_button)
        except Exception:
            # The successful submission is already confirmed; closing is optional.
            self.status_queue.put("Confirmacao de envio detectada; modal final mantido aberto.")

    def _validate_current_form(self) -> list:
        for attempt in range(3):
            try:
                return self._validate_current_form_once()
            except StaleElementReferenceException:
                if attempt == 2:
                    return ["O formulário continuou sendo atualizado durante a validação."]
                time.sleep(0.1)

    def _validate_current_form_once(self) -> list:
        """Valida campos obrigatórios e erros visíveis antes de avançar ou enviar."""
        errors = []
        seen = set()
        scope = self._active_modal() or self.driver
        for feedback in scope.find_elements(*self.VALIDATION_ERROR):
            try:
                if feedback.is_displayed() and feedback.text.strip():
                    seen.add("LinkedIn indica erro de validação.")
            except StaleElementReferenceException:
                continue

        controls = scope.find_elements(
            By.CSS_SELECTOR,
            "input[required], textarea[required], select[required], [aria-required='true']",
        )
        for field in controls:
            try:
                if not field.is_displayed():
                    continue
                field_type = (field.get_attribute("type") or field.tag_name or "").lower()
                field_id = field.get_attribute("id") or ""
                name = field.get_attribute("aria-label") or field.get_attribute("placeholder") or ""
                if not name and field_id:
                    for label in scope.find_elements(By.CSS_SELECTOR, "label[for]"):
                        try:
                            if label.is_displayed() and label.get_attribute("for") == field_id:
                                name = label.text.strip()
                                if name:
                                    break
                        except StaleElementReferenceException:
                            continue
                if not name:
                    name = f"campo obrigatorio ({field_type})"
                value = (field.get_attribute("value") or "").strip()
                if field_type in ("radio", "checkbox"):
                    peers = [
                        item for item in scope.find_elements(By.CSS_SELECTOR, "input")
                        if item.get_attribute("name") == field.get_attribute("name")
                    ]
                    valid = any(item.is_selected() for item in peers)
                elif field.tag_name.lower() == "select":
                    selected = Select(field).first_selected_option
                    valid = bool(selected.get_attribute("value") or selected.text.strip()) and not self._is_placeholder_option(selected.text)
                else:
                    valid = bool(value)
                if not valid:
                    seen.add(f"Campo obrigatório sem resposta: {name}.")
            except StaleElementReferenceException:
                raise

        try:
            invalid = scope.find_elements(By.CSS_SELECTOR, ":invalid")
            if any(field.is_displayed() for field in invalid):
                seen.add("Há campo obrigatório ou inválido no formulário.")
        except StaleElementReferenceException:
            raise
        errors.extend(sorted(seen))
        return errors

    def _require_valid_form(self) -> None:
        errors = self._validate_current_form()
        if errors:
            self.status_queue.put("Validação bloqueou o avanço: " + " ".join(errors))
            raise ValueError("Formulário contém campos obrigatórios ou erros de validação.")

    def _group_has_answer(self, group) -> bool:
        for locator in (
            (By.CSS_SELECTOR, "input[type='radio']:checked, input[type='checkbox']:checked"),
            (By.TAG_NAME, "select"),
        ):
            elements = group.find_elements(*locator)
            if elements:
                if locator[1] == "select":
                    selected = Select(elements[0]).first_selected_option
                    if not self._is_placeholder_option(selected.text):
                        return True
                else:
                    return True
        for field in group.find_elements(*self.TEXT_INPUTS):
            if (field.get_attribute("value") or "").strip():
                return True
        return False

    def _apply_group_answer(self, group, answer: str, options: list) -> bool:
        selects = group.find_elements(By.TAG_NAME, "select")
        if selects:
            Select(selects[0]).select_by_visible_text(answer)
            return self._screen_key(Select(selects[0]).first_selected_option.text.strip()) == self._screen_key(answer)

        text_fields = group.find_elements(*self.TEXT_INPUTS)
        if text_fields:
            field = text_fields[0]
            field.clear()
            field.send_keys(answer)
            return (field.get_attribute("value") or "").strip() == answer.strip()

        if self._is_new_group(group):
            return self._choose_in_new_group(group.get_attribute("componentkey"), answer)

        labels = group.find_elements(By.TAG_NAME, "label")
        for label in labels:
            if self._screen_key(label.text.strip()) == self._screen_key(answer):
                label.click()
                selected = group.find_elements(
                    By.CSS_SELECTOR, "input[type='radio']:checked, input[type='checkbox']:checked"
                )
                return bool(selected)
        return False

    def _choose_in_new_group(self, key: str, answer: str) -> bool:
        """Mark the option and confirm it on the redrawn question, clicking only while unmarked."""
        for _ in range(4):
            self._check_control_signals()
            try:
                group = self._group_by_key(key)
                choice = next((item for item in self._new_group_choices(group)
                               if self._screen_key(item["text"]) == self._screen_key(answer.strip())), None) if group else None
                if choice:
                    if not choice["input"].is_selected():
                        # The real input is covered by its drawn label.
                        self.driver.execute_script("arguments[0].click();", choice["input"])
                        time.sleep(0.4)
                        continue
                    return True
            except StaleElementReferenceException:
                pass
            time.sleep(0.2)
        return False

    def _handle_questions_screen(self):
        """Answer the visible questions and learn the user's answers unless the form rejects them."""
        learned = []
        self._form_rejected = False
        try:
            return self._answer_visible_questions(learned)
        finally:
            if learned and not self._form_rejected:
                self._remember_answers(learned)

    def _answer_visible_questions(self, learned: list):
        """Preenche uma pergunta por vez, verificando a resposta após cada interação."""
        def questions_or_progress_ready(driver):
            return (
                driver.find_elements(*self.FORM_GROUPS)
                or driver.find_elements(*self.NEXT_BUTTON)
                or driver.find_elements(*self.REVIEW_BUTTON)
                or driver.find_elements(*self.BUTTON_BY_NEXT_TEXT)
            )

        WebDriverWait(self.driver, 2, poll_frequency=0.2).until(questions_or_progress_ready)
        for _ in range(15):
            self._check_control_signals()
            groups = [self._as_group(group) for group in self.driver.find_elements(*self.FORM_GROUPS)]
            pending_group = None
            question_text = ""
            for group in groups:
                try:
                    if self._group_has_answer(group) or self._is_optional_group(group):
                        continue
                    question_text = self._question_text(group)
                    if question_text:
                        pending_group = group
                        break
                except StaleElementReferenceException:
                    continue

            if pending_group is None:
                self.status_queue.put("Perguntas visíveis concluídas; validando campos obrigatórios.")
                if self.report_store:
                    self.report_store.add_event(self.job_report_id, "perguntas_da_etapa_concluidas", {
                        "etapa_com_perguntas": len(groups) > 0, "grupos_visiveis": len(groups),
                        "motivo": "nenhuma pergunta pendente" if not groups else "todos os grupos ja respondidos",
                    })
                try:
                    self._require_valid_form()
                except Exception:
                    self._form_rejected = True
                    raise
                return True

            pending_key = pending_group.get_attribute("componentkey") if self._is_new_group(pending_group) else ""
            normalized_question = answer_memory.question_key(question_text)
            options = self._get_available_options(pending_group)
            field_type = self._get_question_field_type(pending_group)
            # The new layout no longer marks numeric fields in their IDs.
            if (field_type == "text" and not options and self._is_new_group(pending_group)
                    and re.search(r"\bquantos anos\b|\bhow many years\b", self._screen_key(question_text))):
                field_type = "numeric"
            cached_answer = self._cached_answer_for_question(question_text)
            answer = self._usable_saved_answer(question_text, cached_answer, options, field_type)
            needs_confirmation = answer_memory.always_confirm(question_text)
            # Choices saved earlier keep working; free answers are automatic only once confirmed.
            if needs_confirmation or not (options or normalized_question in self.confirmed_questions):
                answer = ""
            truth_answer = self._truth_declaration_answer(question_text, options)
            truth_declaration = truth_answer is not None
            answer_source = "resposta_salva" if answer else ""
            if truth_declaration and options:
                answer = truth_answer
                answer_source = "regra_de_veracidade" if answer else ""
                if answer:
                    self.status_queue.put("Declaração de veracidade identificada; selecionando a opção afirmativa.")
                else:
                    self.status_queue.put("Declaração de veracidade identificada, mas não há opção afirmativa reconhecida.")
            answered_by_ai = False
            if cached_answer and options and not answer and not needs_confirmation:
                self.status_queue.put("Resposta salva ignorada porque não corresponde às opções atuais.")

            suggestion = origin = ""
            taught = False
            if not answer and not truth_declaration:
                suggestion, origin = self._suggest_from_memory(question_text, options, field_type)
                if not suggestion:
                    ai_answer = self._ask_ai(question_text, options, field_type)
                    if options and ai_answer:
                        answer = self._match_option(ai_answer, options)
                    elif not options:
                        answer = self._validate_ai_free_text(ai_answer, field_type)
                    if answer and needs_confirmation:
                        suggestion, origin, answer = answer, "Sugestão da IA. Confirme ou corrija.", ""
                    answered_by_ai = bool(answer)
                    if answered_by_ai:
                        answer_source = "ia"

            if not answer:
                answer = self._ask_user(question_text, options, field_type, suggestion, origin)
                answer_source = "memoria_confirmada" if suggestion and answer == suggestion else "manual"
                taught = not truth_declaration

            if not answer:
                self._report_qa(question_text, options, field_type, answer, answer_source, False, "sem_resposta_segura")
                raise ValueError("Pergunta terminou sem resposta segura.")
            try:
                applied = self._apply_group_answer(
                    (self._group_by_key(pending_key) if pending_key else None) or pending_group, answer, options
                )
            except Exception as error:
                self._report_qa(question_text, options, field_type, answer, answer_source, False, f"erro_ao_aplicar: {sanitize_text(error)}")
                raise
            if not applied:
                self._report_qa(question_text, options, field_type, answer, answer_source, False, "resposta_nao_confirmada_no_campo")
                raise ValueError("Resposta nao aplicada ou confirmada no campo.")
            self._report_qa(question_text, options, field_type, answer, answer_source, True, "aplicada_e_confirmada")
            if taught:
                learned.append((question_text, answer))
            self.status_queue.put(f"Resposta aplicada e conferida para: '{question_text}'.")
            if answered_by_ai:
                self._pause_after_ai_answer()
        raise ValueError("Limite de perguntas por etapa excedido.")

    def _advance(self):
        """Go to the next step; the last one before submission only offers the review button."""
        review = next((button for button in self.driver.find_elements(*self.REVIEW_BUTTON) if button.is_displayed()), None)
        if review:
            self._click_modal_button(self.REVIEW_BUTTON)
        else:
            self._click_next_button()

    def _handle_contact_step(self) -> str:
        self.status_queue.put("Processando: Informações de Contato.")
        self._handle_questions_screen()
        self._check_control_signals()
        try:
            self._click_next_button()
            return "resume_or_optional"
        except TimeoutException:
            self._check_control_signals()
            self._click_modal_button(self.REVIEW_BUTTON)
            return "review_or_questions"

    def _handle_resume_step(self) -> str:
        self.status_queue.put("Processando: Currículo.")
        try:
            if not self._ensure_new_resume_selected():
                self.driver.find_element(*self.SELECTED_RESUME_CARD)
        except NoSuchElementException:
            try:
                self._find_element(self.ANY_RESUME_CARD).find_element(*self.RESUME_CARD_LABEL).click()
                self.status_queue.put("Primeiro currículo da lista selecionado.")
            except (TimeoutException, NoSuchElementException):
                self.status_queue.put("AVISO: Nenhum card de currículo para selecionar.")
        self._require_valid_form()
        self._advance()
        return "optional_or_questions"

    def _handle_questions_step(self) -> str:
        self.status_queue.put("Processando: Perguntas da etapa.")
        self._handle_questions_screen()
        self._require_valid_form()
        try:
            self._click_modal_button(self.REVIEW_BUTTON)
        except TimeoutException:
            self._click_next_button()
        return "review_or_questions"

    def _handle_optional_step(self) -> str:
        self.status_queue.put("Processando: Etapa opcional.")
        self._require_valid_form()
        self._click_optional_next()
        return "questions_or_review"

    def _handle_work_experience_step(self) -> str:
        self.status_queue.put("Processando: Experiência profissional e formação.")
        modal = self._active_modal()
        if modal is not None and self._is_new_dialog(modal) and modal.find_elements(*self.FORM_GROUPS):
            self._handle_questions_screen()
        self._require_valid_form()
        self._advance()
        return "next_step"

    def _handle_review_step(self) -> str:
        # Short forms of the new layout bring resume, questions and submit on a single page.
        if self._ensure_new_resume_selected() and self.driver.find_elements(*self.FORM_GROUPS):
            self._handle_questions_screen()
        self._require_valid_form()
        self.status_queue.put("Processando: Revisão. Enviando candidatura...")
        self._click_modal_button(self.SUBMIT_BUTTON)
        try:
            WebDriverWait(self.driver, 10, poll_frequency=0.2).until(
                lambda _: self._is_application_sent() or self._details_show_submission()
            )
        except TimeoutException:
            raise TimeoutException(
                "O envio foi clicado, mas o LinkedIn não mostrou a confirmação. Confira em Minhas vagas."
            ) from None
        self._dismiss_application_sent_modal()
        self.status_queue.put("Candidatura enviada com sucesso!")
        return "SUCCESS"

    def _new_form_is_drawn(self, signals: dict) -> bool:
        """The new form appears in pieces; its progress button is the last one to arrive."""
        modal = self._active_modal()
        if modal is None or not self._is_new_dialog(modal):
            return True
        progress = {"avancar", "next", "continuar", "avaliar", "revisar", "review", "enviar candidatura", "submit application"}
        return any(self._screen_key(label) in progress for label in signals["botoes"])

    def _wait_for_known_screen(self, timeout: float):
        """Return title, signals and state once the step is fully drawn and stopped changing."""
        deadline = time.monotonic() + timeout
        previous = None
        while True:
            self._check_control_signals()
            title = self._get_current_screen_title()
            signals = self._collect_screen_signals()
            state = self._classify_screen(title, signals)
            current = (title, signals)
            if state != "unknown" and current == previous and self._new_form_is_drawn(signals):
                return title, signals, state
            if time.monotonic() >= deadline:
                return title, signals, state
            previous = current
            self.stop_event.wait(timeout=0.3)

    def process_application(self, curriculum_path: str) -> str:
        """Executa cada etapa por um tratador próprio e registra a transição esperada."""
        handlers = {
            "contact": self._handle_contact_step,
            "resume": self._handle_resume_step,
            "questions": self._handle_questions_step,
            "optional": self._handle_optional_step,
            "work_experience": self._handle_work_experience_step,
            "review": self._handle_review_step,
        }
        expected_transition = "início"
        for step in range(1, 21):
            self._check_control_signals()
            if self._is_application_sent():
                self.status_queue.put("Candidatura enviada com sucesso! Confirmando a tela final...")
                self._dismiss_application_sent_modal()
                return "SUCCESS"

            current_title, signals, state = self._wait_for_known_screen(config.DEFAULT_WAIT_SECONDS)
            self.status_queue.put(f"[Etapa {step}] Tela: '{current_title}' (estado: {state})")
            if self.report_store:
                self.report_store.add_event(self.job_report_id, "tela_detectada", {
                    "etapa": step, "titulo": current_title, "estado": state,
                    "botoes": signals.get("botoes", []), "perguntas": signals.get("perguntas", []),
                    "campos": signals.get("campos", []), "contagem_grupos": signals.get("quantidade_grupos_pergunta", 0),
                })
            if state == "unknown":
                self.status_queue.put("Tela não reconhecida. Salvando HTML e sinais do modal...")
                debug_folder = self._save_debug_html(step, current_title, "tela não reconhecida", signals)
                if self.report_store:
                    self.report_store.add_event(self.job_report_id, "artefato_debug_salvo", {"pasta": debug_folder, "etapa": step})
                self.status_queue.put("ERRO: Sem transição segura para esta tela.")
                return "FAIL"

            if expected_transition != "início":
                self.status_queue.put(f"Transição esperada: {expected_transition}; detectada: {state}.")
                allowed_states = self.ALLOWED_TRANSITIONS.get(expected_transition)
                if allowed_states and state not in allowed_states:
                    self.status_queue.put("ERRO: Transição inesperada; candidatura interrompida para análise.")
                    debug_folder = self._save_debug_html(step, current_title, f"transição inesperada de {expected_transition} para {state}", signals)
                    if self.report_store:
                        self.report_store.add_event(self.job_report_id, "artefato_debug_salvo", {"pasta": debug_folder, "etapa": step})
                    return "FAIL"
            try:
                transition = handlers[state]()
                if self.report_store:
                    self.report_store.add_event(self.job_report_id, "etapa_executada", {"etapa": step, "estado": state, "transicao": transition})
                if transition == "SUCCESS":
                    return "SUCCESS"
                expected_transition = transition
            except InterruptedError:
                raise
            except Exception as error:
                if self.stop_event.is_set():
                    raise InterruptedError("Sinal de parada recebido durante a etapa da candidatura.") from error
                if self.report_store: self.report_store.add_event(self.job_report_id, "falha", {"etapa": state, "erro": sanitize_text(error)})
                self.status_queue.put(f"Falha na etapa '{state}': {sanitize_text(error)}")
                debug_folder = self._save_debug_html(step, current_title, f"falha na etapa {state}: {error}", signals)
                if self.report_store:
                    self.report_store.add_event(self.job_report_id, "artefato_debug_salvo", {"pasta": debug_folder, "etapa": step})
                return "FAIL"

        self.status_queue.put("ERRO: Excedido o número máximo de etapas.")
        return "FAIL"
