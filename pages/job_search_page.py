# pages/job_search_page.py
import time
import threading
import json
import os
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from queue import Queue
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support.ui import Select, WebDriverWait
from pages.base_page import BasePage
from pages.application_modal import ApplicationModal
from services.ai_service import AIService
from selenium.common.exceptions import ElementClickInterceptedException, TimeoutException, NoSuchElementException, StaleElementReferenceException, WebDriverException
from utils.browser_errors import BrowserClosedError, is_browser_closed
from utils.debug_artifacts import save_failure_context
from utils.job_posting import find_closed_notice, is_expired, normalize_contract_type, parse_job_postings, parse_salary
from utils.job_reports import JobReportStore
from utils.privacy import sanitize_text, sanitize_url
import config

class JobSearchPage(BasePage):
    """
    Versão final e completa. Gerencia a busca, filtragem (incluindo histórico de vagas),
    paginação e delega a candidatura para a classe ApplicationModal.
    """
    
    # --- Locators ---
    # LinkedIn serves two layouts: the classic /jobs/search/ list and the newer
    # /jobs/search-results/ page, whose class names are random. There we rely only
    # on componentkey, data-* attributes, links and accessible labels.
    JOB_LIST_ITEM = (By.CSS_SELECTOR, "li[data-occludable-job-id], div[role='button'][componentkey^='job-card-component-ref-']")
    NEW_DETAILS_PANEL = (By.CSS_SELECTOR, "div[data-sdui-screen$='SemanticJobDetails']")
    JOB_TITLE_LINK = (By.CSS_SELECTOR, "a.job-card-container__link")
    JOB_LOCATION_TEXT = (By.CSS_SELECTOR, "div.artdeco-entity-lockup__caption span[dir='ltr']")
    APPLIED_INDICATOR = (By.CSS_SELECTOR, ".job-card-container__footer-job-state")
    APPLY_BUTTON = (By.CSS_SELECTOR, "button.jobs-apply-button")
    EXTERNAL_APPLY_BUTTON_ID = (By.CSS_SELECTOR, "button#jobs-apply-button-id[data-live-test-job-apply-button]")
    JOB_DETAILS_APPLY_BUTTON = (By.CSS_SELECTOR, ".jobs-search__job-details--wrapper button#jobs-apply-button-id[data-live-test-job-apply-button]")
    EXTERNAL_APPLY_BUTTON = (By.CSS_SELECTOR, "button[data-live-test-job-apply-button][role='link']")
    EXTERNAL_APPLY_BUTTON_FALLBACK = (By.CSS_SELECTOR, "button.jobs-apply-button[aria-label^='Candidatar-se']")
    EXTERNAL_APPLY_BUTTON_GENERIC = (By.CSS_SELECTOR, "button.jobs-apply-button[data-live-test-job-apply-button]")
    EXTERNAL_APPLY_BUTTON_TEXT = (By.XPATH, "//button[contains(@aria-label, 'Candidatar-se') or .//span[contains(normalize-space(), 'Candidatar-se')]]")
    EXTERNAL_CONTINUE_BUTTON = (By.CSS_SELECTOR, "div[data-test-modal][aria-labelledby='jobs-apply-starter'] button[data-live-test-job-apply-button]")
    EXTERNAL_CONTINUE_BUTTON_FALLBACK = (By.XPATH, "//div[@aria-labelledby='jobs-apply-starter']//button[contains(normalize-space(.), 'Continuar')]")
    OFFSITE_APPLY_CONFIRMATION_YES = (By.CSS_SELECTOR, "button[data-view-name='offsite-apply-confirmation-banner-reply-yes']")
    OFFSITE_APPLY_CONFIRMATION_YES_FALLBACK = (By.XPATH, "//div[@data-view-name='offsite-apply-confirmation-banner']//button[contains(@aria-label, 'Sim') or .//span[normalize-space()='Sim']]")
    # New layout: a link (not a button) labelled "Concluiu sua candidatura? Sim".
    NEW_OFFSITE_YES = (By.CSS_SELECTOR, "a[aria-label$='? Sim'], button[aria-label$='? Sim'], a[aria-label$='? Yes'], button[aria-label$='? Yes']")
    OFFSITE_APPLY_CONFIRMATION_BANNER = (By.CSS_SELECTOR, "div[data-view-name='offsite-apply-confirmation-banner']")
    EASY_APPLY_TAG = (By.XPATH, ".//*[contains(., 'Candidatura simplificada')]")
    APPLICATION_DIALOGS = (By.CSS_SELECTOR, "dialog[data-testid='dialog'][open], div[role='dialog'], .jobs-easy-apply-modal")
    NEXT_PAGE_BUTTON = (By.CSS_SELECTOR, "button[aria-label='Ver próxima página'], button[data-testid='pagination-controls-next-button-visible']")
    JOB_DETAILS_PANEL = (By.CSS_SELECTOR, ".jobs-search__job-details--wrapper, div[data-sdui-screen$='SemanticJobDetails']")
    JOB_DETAILS_TITLE = (By.CSS_SELECTOR, "h1, h2, .job-details-jobs-unified-top-card__job-title, a[href*='/jobs/view/']")

    def __init__(self, driver: WebDriver, status_queue: Queue, answer_queue: Queue, pause_event: threading.Event, stop_event: threading.Event):
        super().__init__(driver)
        self.status_queue = status_queue
        self.answer_queue = answer_queue
        self.pause_event = pause_event
        self.stop_event = stop_event
        self.answers = self._load_answers()
        self.applied_job_ids = self._load_applied_jobs()
        self.location_keywords = config.LOCATIONS_KEYWORDS
        self.work_type = "Todas"
        self.ai_service = AIService()
        self._last_job_started_at = None
        self._easy_handled_ids = set()
        self.report_store = JobReportStore()

    @staticmethod
    def _first_visible_text(root, selectors):
        for selector in selectors:
            try:
                for element in root.find_elements(By.CSS_SELECTOR, selector):
                    if element.is_displayed() and element.text.strip():
                        return " ".join(element.text.split())
            except (NoSuchElementException, StaleElementReferenceException):
                continue
        return ""

    @staticmethod
    def _card_job_id(job) -> str:
        """Return the vacancy ID in either results layout."""
        job_id = job.get_attribute("data-occludable-job-id")
        if job_id:
            return job_id
        match = re.search(r"job-card-component-ref-(\d+)", job.get_attribute("componentkey") or "")
        return match.group(1) if match else ""

    @staticmethod
    def _new_card_fields(job) -> dict:
        """Read title, company and location: the first three paragraphs of a new-layout card."""
        if not (job.get_attribute("componentkey") or "").startswith("job-card-component-ref-"):
            return {}
        paragraphs = job.find_elements(By.CSS_SELECTOR, "p")[:3]
        if len(paragraphs) < 3:
            return {}
        # The screen-reader copy of the title has extra words such as "Selecionada".
        visible_title = paragraphs[0].find_elements(By.CSS_SELECTOR, "span[aria-hidden='true']")
        texts = [(visible_title or paragraphs)[0].text, paragraphs[1].text, paragraphs[2].text]
        return dict(zip(("title", "company", "location"), (" ".join(text.split()) for text in texts)))

    def _card_location(self, job) -> str:
        return self._new_card_fields(job).get("location") or job.find_element(*self.JOB_LOCATION_TEXT).text

    def _card_is_applied(self, job) -> bool:
        if self._new_card_fields(job):
            lines = {line.strip().casefold() for line in (job.text or "").splitlines()}
            return bool(lines & {"candidatou-se", "applied"})
        try:
            return "candidatou-se" in job.find_element(*self.APPLIED_INDICATOR).text.lower()
        except NoSuchElementException:
            return False

    def _new_details_control(self, job_id: str, easy_apply: bool):
        """Find the visible apply control in the new details panel of exactly this vacancy.

        Returns (panel, control); either may be None while the panel loads.
        """
        if not job_id:
            return None, None
        for panel in self.driver.find_elements(*self.NEW_DETAILS_PANEL):
            try:
                if not panel.find_elements(By.CSS_SELECTOR, f"a[href*='/jobs/view/{job_id}']"):
                    continue
                for control in panel.find_elements(By.CSS_SELECTOR, "a[aria-label], button[aria-label]"):
                    label = (control.get_attribute("aria-label") or "").casefold()
                    is_easy = "candidatura simplificada" in label or "easy apply" in label
                    is_external = label.startswith(("candidatar-se", "apply")) and not is_easy
                    if (is_easy if easy_apply else is_external) and control.is_displayed() and control.is_enabled():
                        return panel, control
                return panel, None
            except StaleElementReferenceException:
                continue
        return None, None

    @staticmethod
    def _split_job_location(location: str):
        text = " ".join((location or "").split())
        mode = "Indeterminada"
        normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
        for marker, label in (("remot", "Remota"), ("hibrid", "Hibrida"), ("hybrid", "Hibrida"), ("presencial", "Presencial"), ("on-site", "Presencial"), ("onsite", "Presencial")):
            if marker in normalized:
                mode = label
                break
        place = text.split("(", 1)[0].strip().rstrip(",")
        parts = [part.strip() for part in place.split(",") if part.strip()]
        if len(parts) >= 3:
            city, region, country = parts[0], parts[1], ", ".join(parts[2:])
        elif len(parts) == 2 and parts[0].casefold() not in {"brasil", "brazil"}:
            city, region, country = parts[0], parts[1], ""
        elif parts and parts[0].casefold() in {"brasil", "brazil"}:
            city, region, country = "", "", parts[0]
        else:
            city, region, country = (parts[0] if parts else ""), "", ""
        return {"cidade": city, "regiao": region, "pais": country, "modalidade": mode}

    def _job_report_details(self, job) -> dict:
        job_id = self._card_job_id(job)
        title = self._job_title(job)
        new_fields = self._new_card_fields(job)
        location = new_fields.get("location") or self._first_visible_text(job, (
            "div.artdeco-entity-lockup__caption span[dir='ltr']",
            ".job-card-container__metadata-item",
        ))
        company = new_fields.get("company") or self._first_visible_text(job, (
            ".artdeco-entity-lockup__subtitle span",
            ".job-card-container__primary-description",
            "[data-test-job-card-company-name]",
        ))
        title_link = self._first_visible_text(job, ("a.job-card-container__link",))
        try:
            href = job.find_element(*self.JOB_TITLE_LINK).get_attribute("href") or ""
        except (NoSuchElementException, StaleElementReferenceException):
            href = f"https://www.linkedin.com/jobs/view/{job_id}/" if job_id else ""
        card_text = "\n".join(line.strip() for line in (job.text or "").splitlines() if line.strip())
        labels = []
        for selector in (".job-card-container__footer-item", ".job-card-container__metadata-item"):
            try:
                labels.extend(
                    " ".join(element.text.split())
                    for element in job.find_elements(By.CSS_SELECTOR, selector)
                    if element.is_displayed() and element.text.strip()
                )
            except (NoSuchElementException, StaleElementReferenceException):
                continue
        is_easy_apply = any("candidatura simplificada" in label.casefold() or "easy apply" in label.casefold() for label in labels + [card_text])
        location_parts = self._split_job_location(location)
        employment_type = next((label for label in labels if normalize_contract_type(label)), "")
        salary_text, salary = parse_salary(card_text)
        return {
            "job_id": job_id,
            "title": title or title_link,
            "company": company,
            "url": self._canonical_job_url(href) if href else "",
            "location_original": location,
            **location_parts,
            "type_candidatura": "Simplificada" if is_easy_apply else "Externa/link (inferida)",
            "tipo_vinculo": employment_type,
            "vinculo_categoria": normalize_contract_type(employment_type),
            "salario_exibido": salary_text,
            "salario": salary,
            "badges": list(dict.fromkeys(labels)),
            "texto_cartao": card_text,
            "descricao": "",
        }

    def _report_skip(self, report_id: str | None, reason: str):
        self._report_outcome(report_id, "ignorada", reason)
        if hasattr(self, "status_queue"):
            self.status_queue.put(f"Motivo do descarte registrado: {sanitize_text(reason)}")
        record = self.report_store.records.get(report_id or "")
        if not record:
            return
        relevance = record.get("avaliacao_relevancia", {})
        if relevance.get("resultado") == "pendente":
            self.report_store.update_job(
                report_id,
                avaliacao_relevancia={
                    "resultado": "nao_avaliada",
                    "motivo": reason,
                    "origem": "filtro_previo",
                },
            )
            already_logged = any(
                item.get("tipo") == "avaliacao_relevancia"
                for item in record.get("interacoes_ia", [])
            )
            if not already_logged:
                job = record.get("vaga", {})
                self.report_store.add_ai_interaction(report_id, {
                    "tipo": "avaliacao_relevancia",
                    "consultada": False,
                    "prompt_enviado": False,
                    "pergunta_enviada": "",
                    "resposta_ia": None,
                    "cargo": job.get("title", ""),
                    "alvo": config.PALAVRAS_CHAVE,
                    "resultado": "nao_avaliada",
                    "origem": "filtro_previo",
                    "motivo": f"IA nao consultada: vaga descartada antes do filtro de relevancia ({reason}).",
                })

    def _report_outcome(self, report_id: str | None, status: str, reason: str, error: str = ""):
        if not report_id:
            return
        fields = {
            "status": status,
            "motivo": reason or f"Status final: {status}.",
            "finalizada_em": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if error:
            fields["erro"] = sanitize_text(error)
        self.report_store.update_job(report_id, **fields)
        self.report_store.add_event(report_id, "resultado_vaga", {"status": status, "motivo": reason, "erro": sanitize_text(error) if error else ""})

    def _capture_job_description(self, report_id: str | None, root=None):
        root = root or self.driver
        description = self._first_visible_text(root, (
            ".jobs-description__content",
            ".jobs-box__html-content",
            ".jobs-description-content__text",
            "#job-details",
            "[data-testid='expandable-text-box']",
        ))
        if description:
            self.report_store.update_job(report_id, vaga={"descricao": description})

    def _skip_closed_job(self, report_id: str | None, notice: str):
        self.status_queue.put(f"Vaga encerrada: '{sanitize_text(notice)}'. Pulando...")
        self._report_skip(report_id, f"vaga encerrada: {notice}")
        self.report_store.update_job(report_id, status="vaga_encerrada")

    @staticmethod
    def _clean_job_title(title: str) -> str:
        title = " ".join((title or "").casefold().split())
        return re.split(r" (?:with verification|com verificação)", title)[0].strip()

    def _closed_notice_in_details(self, expected_title: str) -> str:
        """Read a closed notice only from the details panel of the expected vacancy."""
        expected_title = self._clean_job_title(expected_title)
        if not expected_title:
            return ""
        for panel in self.driver.find_elements(*self.JOB_DETAILS_PANEL):
            try:
                titles = [self._clean_job_title(item.text) for item in panel.find_elements(*self.JOB_DETAILS_TITLE)]
                notice = find_closed_notice(panel.text) if expected_title in titles else ""
            except StaleElementReferenceException:
                continue  # LinkedIn redrew the panel; callers poll again.
            if notice:
                return notice
        return ""

    def _wait_for_easy_apply(self, expected_title: str, job_id: str = ""):
        """Wait for either the apply button or a closed notice; return (button, notice)."""
        def ready(driver):
            self._check_control_signals()
            notice = self._closed_notice_in_details(expected_title)
            if notice:
                return None, notice
            panel, control = self._new_details_control(job_id, easy_apply=True)
            if control is not None:
                return control, ""
            if panel is not None:
                return False
            button = EC.element_to_be_clickable(self.APPLY_BUTTON)(driver)
            return (button, "") if button else False

        return self.wait.until(ready)

    def _read_external_posting(self, window: str, report_id: str | None, timeout: float = 5):
        """Record the employer page's JobPosting data. Never blocks the application flow.

        The tab has just been opened in the foreground, so selecting it here does not
        steal focus. It stays selected until the tab closes for the same reason.
        """
        previous_timeout = None
        try:
            previous_timeout = self.driver.timeouts.page_load
            self.driver.set_page_load_timeout(timeout)
            if self.driver.current_window_handle != window:
                self.driver.switch_to.window(window)
            record = self.report_store.records.get(report_id or "", {})
            title = record.get("vaga", {}).get("title", "")
            posting = {}
            deadline = time.monotonic() + timeout
            while not posting and time.monotonic() < deadline:
                scripts = self.driver.execute_script(
                    "return Array.from(document.querySelectorAll("
                    "'script[type=\"application/ld+json\"]')).map(s => s.textContent);"
                )
                posting = parse_job_postings(scripts, title)
                if not posting and self.stop_event.wait(0.25):
                    return
            if not posting:
                return
            expired = is_expired(posting.get("valida_ate"))
            self.report_store.update_job(report_id, vaga={"dados_site_empresa": {**posting, "expirada": expired}})
            self.report_store.add_event(report_id, "dados_estruturados_lidos", "JobPosting lido no site da empresa.")
            self.status_queue.put("Dados estruturados da vaga lidos no site da empresa.")
            if expired:
                self.status_queue.put(
                    f"AVISO: o site da empresa informa que a vaga expirou em {sanitize_text(posting['valida_ate'])}. "
                    "Confira antes de preencher; feche a guia para seguir para a proxima vaga."
                )
        except Exception as error:
            # Optional enrichment: a page that cannot be read must not cancel the application.
            self.status_queue.put(f"Dados estruturados indisponiveis no site da empresa: {sanitize_text(error, 160)}")
        finally:
            if previous_timeout is not None:
                try:
                    self.driver.set_page_load_timeout(previous_timeout)
                except WebDriverException:
                    pass

    def _start_vacancy_report(self, job) -> str:
        details = self._job_report_details(job)
        report_id = self.report_store.start_job(details)
        self.report_store.add_event(report_id, "vaga_lida", "Cartao de vaga encontrado nos resultados da busca.")
        return report_id

    def _wait_between_jobs(self):
        """Keep a small, configurable gap between consecutive job operations."""
        self._check_control_signals()
        interval = config.JOB_INTERVAL_SECONDS
        if self._last_job_started_at is not None and interval > 0:
            remaining = interval - (time.monotonic() - self._last_job_started_at)
            if remaining > 0:
                self.status_queue.put(
                    f"Pausa entre vagas ({remaining:.1f}s) para evitar sequencias de acoes muito proximas."
                )
                deadline = time.monotonic() + remaining
                while time.monotonic() < deadline:
                    self._check_control_signals()
                    if self.stop_event.wait(min(0.2, max(0.0, deadline - time.monotonic()))):
                        self._check_control_signals()
        self._check_control_signals()
        self._last_job_started_at = time.monotonic()

    def _job_title(self, job) -> str:
        try:
            new_title = self._new_card_fields(job).get("title")
            if new_title:
                return new_title
            title = job.find_element(*self.JOB_TITLE_LINK)
            return " ".join((title.get_attribute("aria-label") or title.text or "").split())
        except (NoSuchElementException, StaleElementReferenceException):
            return ""

    def _refresh_job_card(self, job_id: str, index: int):
        """Reacquire a card after slow work (such as an AI request) redraws results."""
        cards = self.driver.find_elements(*self.JOB_LIST_ITEM)
        if job_id:
            for card in cards:
                try:
                    if self._card_job_id(card) == job_id:
                        return card
                except StaleElementReferenceException:
                    continue
        return cards[index] if index < len(cards) else None

    def _keep_page_active(self):
        """Let LinkedIn update while its tab is covered or minimized, without taking focus.

        The new layout may ignore card clicks while the page considers itself hidden.
        """
        try:
            self.driver.execute_cdp_cmd("Emulation.setFocusEmulationEnabled", {"enabled": True})
        except WebDriverException:
            pass

    def _click_job_card(self, job_id: str, index: int):
        """Click a freshly located card, retrying if LinkedIn redraws during the click."""
        self._keep_page_active()
        last_error = None
        for _ in range(3):
            card = self._refresh_job_card(job_id, index)
            if card is None:
                break
            try:
                try:
                    target = card.find_element(By.CSS_SELECTOR, "div.job-card-container")
                except NoSuchElementException:
                    target = card
                # Fixed bars (messages, header) can cover cards near the edges.
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block: 'center', behavior: 'instant'});", target
                )
                try:
                    target.click()
                except ElementClickInterceptedException:
                    self.driver.execute_script("arguments[0].click();", target)
                return
            except StaleElementReferenceException as error:
                last_error = error
        raise StaleElementReferenceException(f"Job card kept changing before click: {last_error}")

    def _open_job(self, job_id: str, index: int, wait_for_details):
        """Open a card and wait for its details, clicking once more if the panel does not load."""
        self._click_job_card(job_id, index)
        try:
            return wait_for_details()
        except TimeoutException:
            self._check_control_signals()
            self.status_queue.put("Os detalhes da vaga não abriram; tentando mais uma vez...")
            self._click_job_card(job_id, index)
            return wait_for_details()

    def _is_job_relevant(self, job, report_id: str | None = None) -> bool:
        title = self._job_title(job)
        if not title:
            self.status_queue.put("Pulando vaga: nao foi possivel ler o titulo para avaliar relevancia.")
            self.report_store.update_job(
                report_id,
                avaliacao_relevancia={"resultado": "incerto", "motivo": "titulo da vaga ausente"},
            )
            self._report_skip(report_id, "titulo da vaga ausente; nao foi possivel avaliar relevancia")
            return False
        try:
            relevant = self.ai_service.assess_job_relevance(title, config.PALAVRAS_CHAVE)
        except InterruptedError:
            raise
        except Exception as error:
            relevant = None
            self.ai_service.last_relevance_debug = {
                "cargo": title,
                "alvo": config.PALAVRAS_CHAVE,
                "resultado": "incerto",
                "motivo": "excecao inesperada ao avaliar relevancia",
                "erro": sanitize_text(error),
                "origem": "aplicacao",
            }
        ai_debug = getattr(self.ai_service, "last_relevance_debug", {})
        self.report_store.add_ai_interaction(report_id, {"tipo": "avaliacao_relevancia", **ai_debug})
        self.report_store.update_job(
            report_id,
            avaliacao_relevancia={
                "resultado": "sim" if relevant is True else "nao" if relevant is False else "incerto",
                "motivo": ai_debug.get("motivo", "resultado indisponivel"),
                "origem": ai_debug.get("origem", "IA"),
            },
        )
        # Persist the prompt and result before honoring a stop request so the last AI
        # interaction is not lost when the user stops immediately after the call.
        self._check_control_signals()
        if relevant is True:
            if self.ai_service.is_adjacent_it_security_role(title, config.PALAVRAS_CHAVE):
                self.status_queue.put(
                    f"Relevancia confirmada por proximidade com a area de TI: '{sanitize_text(title)}'."
                )
            else:
                source = "pela analise local (IA indisponivel)" if ai_debug.get("origem") == "analise local" else "pela IA"
                self.status_queue.put(f"Relevancia confirmada {source}: '{sanitize_text(title)}'.")
            self.report_store.update_job(report_id, status="aprovada_para_processamento")
            return True
        if relevant is False:
            reason = ai_debug.get("motivo", "IA rejeitou a compatibilidade")
            self.status_queue.put(f"Vaga ignorada: '{sanitize_text(title)}' nao corresponde ao alvo configurado. Motivo: {sanitize_text(reason)}")
            self._report_skip(report_id, reason)
        else:
            reason = ai_debug.get("motivo", "IA nao conseguiu avaliar a relevancia")
            self.status_queue.put(f"Relevancia indeterminada para '{sanitize_text(title)}'. Motivo: {sanitize_text(reason)}")
            self._report_outcome(report_id, "relevancia_indeterminada", reason)
        return False

    WORK_TYPE_PARAMS = {"Presencial": "1", "Remota": "2", "Híbrida": "3"}

    @classmethod
    def _parse_work_types(cls, value) -> list:
        """Read "Presencial, Híbrida"; an empty list means every work type."""
        names = {name.strip() for name in value.split(",")} if isinstance(value, str) else set()
        chosen = [name for name in cls.WORK_TYPE_PARAMS if name in names]
        return [] if "Todas" in names or len(chosen) == len(cls.WORK_TYPE_PARAMS) else chosen

    def _matches_work_type(self, location_text: str) -> bool:
        """Confere a modalidade exibida no card da vaga."""
        chosen = self._parse_work_types(self.work_type)
        if not chosen:
            return True

        normalized_text = unicodedata.normalize("NFKD", location_text).encode("ascii", "ignore").decode().lower()
        markers = {
            "Presencial": ("presencial", "on-site", "onsite", "on site"),
            "Híbrida": ("hibrid", "hybrid"),
            "Remota": ("remot", "remote"),
        }
        return any(marker in normalized_text for name in chosen for marker in markers[name])

    @staticmethod
    def _states_work_type(text: str) -> bool:
        normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
        return any(marker in normalized for marker in ("presencial", "on-site", "onsite", "on site", "hibrid", "hybrid", "remot"))

    def _work_type_problem_in_details(self, card_location: str) -> str:
        """Check the work type in the open details when the card does not state it.

        Returns the reason to skip the vacancy, or an empty string when it fits the filter.
        """
        if self.work_type == "Todas" or self._states_work_type(card_location):
            return ""

        def stated(driver):
            for panel in driver.find_elements(*self.JOB_DETAILS_PANEL):
                # Only a line that is just the label counts; the description may mention others.
                for line in (panel.text or "").splitlines():
                    if len(line.split()) <= 2 and self._states_work_type(line):
                        return line.strip()
            return False

        try:
            found = WebDriverWait(
                self.driver, 3, poll_frequency=0.2, ignored_exceptions=(StaleElementReferenceException,)
            ).until(stated)
        except TimeoutException:
            return "modalidade nao informada no cartao nem nos detalhes"
        return "" if self._matches_work_type(found) else f"modalidade fora do filtro: {found}"

    def _load_answers(self) -> dict:
        """Carrega o arquivo de respostas conhecidas."""
        if os.path.exists(config.ANSWERS_FILE):
            try:
                with open(config.ANSWERS_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                self.status_queue.put("AVISO: Não foi possível carregar o arquivo de respostas.")
                return {}
        return {}

    def _load_applied_jobs(self) -> list:
        """Carrega a lista de IDs de vagas já aplicadas do arquivo JSON."""
        self.status_queue.put("Carregando histórico de vagas aplicadas...")
        if os.path.exists(config.APPLIED_JOBS_FILE):
            try:
                with open(config.APPLIED_JOBS_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except (json.JSONDecodeError, IOError):
                self.status_queue.put(f"AVISO: Não foi possível carregar o histórico: {config.APPLIED_JOBS_FILE}")
                return []
        return []

    def _save_applied_job(self, job_id: str):
        """Adiciona um novo ID à lista e salva no arquivo JSON."""
        if job_id and job_id not in self.applied_job_ids:
            self.applied_job_ids.append(job_id)
            try:
                config.ensure_runtime_dirs()
                with open(config.APPLIED_JOBS_FILE, 'w', encoding='utf-8') as f:
                    json.dump(self.applied_job_ids, f, indent=4)
                if os.name != "nt":
                    os.chmod(config.APPLIED_JOBS_FILE, 0o600)
                self.status_queue.put(f"Vaga {job_id} salva no histórico.")
            except IOError as e:
                self.status_queue.put(f"ERRO: Não foi possível salvar o histórico: {sanitize_text(e)}")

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

    def _wait_for_external_tab_close(self, external_window: str, main_window: str):
        """Monitora o fechamento sem alternar o foco do navegador."""
        self.status_queue.put("Candidatura externa aberta. Você pode usar outras janelas; feche a guia da candidatura para continuar automaticamente...")
        while external_window in self.driver.window_handles:
            if self.stop_event.is_set():
                raise InterruptedError("Sinal de parada recebido durante a candidatura externa.")
            time.sleep(0.25)

        self.pause_event.set()
        self.status_queue.put("Aba externa fechada. Retomando automaticamente...")

    def _new_offsite_yes(self, job_id: str):
        """Find "Sim" in the new layout's notice, only in the details of this same vacancy."""
        if not job_id:
            return None
        for panel in self.driver.find_elements(*self.NEW_DETAILS_PANEL):
            try:
                if not panel.find_elements(By.CSS_SELECTOR, f"a[href*='/jobs/view/{job_id}']"):
                    continue
                for control in panel.find_elements(*self.NEW_OFFSITE_YES):
                    label = (control.get_attribute("aria-label") or "").casefold()
                    if ("candidat" in label or "appl" in label) and control.is_displayed():
                        return control
            except StaleElementReferenceException:
                continue
        return None

    def _find_offsite_yes(self, job_id: str, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
                raise InterruptedError("Sinal de parada recebido.")
            button = self._new_offsite_yes(job_id)
            for locator in (self.OFFSITE_APPLY_CONFIRMATION_YES, self.OFFSITE_APPLY_CONFIRMATION_YES_FALLBACK):
                button = button or self._find_clickable_element(locator, 0)
            if button is not None or time.monotonic() >= deadline:
                return button
            time.sleep(0.2)

    def _confirm_offsite_application(self, job_id: str = ""):
        """Confirma a candidatura externa no aviso do LinkedIn, se ele aparecer."""
        for _ in range(2):
            button = self._find_offsite_yes(job_id, 12)
            if button is None:
                self.status_queue.put("AVISO: O aviso 'Concluiu sua candidatura?' não apareceu; não foi possível confirmar com 'Sim'.")
                return False
            try:
                self._click_external_apply_button(button)
                break
            except StaleElementReferenceException:
                continue  # O LinkedIn redesenhou o aviso entre a busca e o clique.
        else:
            self.status_queue.put("AVISO: O aviso foi atualizado antes do clique em 'Sim'.")
            return False
        deadline = time.monotonic() + 4
        while self._find_offsite_yes(job_id, 0) is not None:
            if time.monotonic() >= deadline:
                self.status_queue.put("AVISO: Clique em 'Sim' enviado, mas o aviso continuou visível.")
                return False
            time.sleep(0.2)
        self.status_queue.put("Confirmação externa: 'Sim' clicado e aviso fechado.")
        return True

    def _find_clickable_element(self, locator, timeout: int):
        """Encontra um botão visível sem avaliar um elemento nulo durante atualizações do DOM."""
        def find_clickable(driver):
            if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
                raise InterruptedError("Sinal de parada recebido.")
            try:
                elements = driver.find_elements(*locator)
                for element in elements:
                    if element.is_displayed() and element.is_enabled():
                        return element
            except (StaleElementReferenceException, WebDriverException):
                return False
            return False
        try:
            return WebDriverWait(
                self.driver, timeout, poll_frequency=0.2,
                ignored_exceptions=(StaleElementReferenceException,),
            ).until(find_clickable)
        except TimeoutException:
            return None

    def _canonical_job_url(self, job_url: str) -> str:
        """Remove parâmetros temporários do LinkedIn e mantém apenas a URL da vaga."""
        absolute_url = urljoin(self.driver.current_url, job_url)
        parts = urlsplit(absolute_url)
        if parts.path.startswith("/jobs/view/"):
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        return absolute_url

    def _click_external_apply_button(self, element):
        """Clica no botão externo e usa JavaScript se o layout bloquear o clique nativo."""
        if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
            raise InterruptedError("Sinal de parada recebido.")
        try:
            element.click()
        except WebDriverException:
            if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
                raise InterruptedError("Sinal de parada recebido.")
            self.driver.execute_script("arguments[0].click();", element)
        if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
            raise InterruptedError("Sinal de parada recebido.")

    @staticmethod
    def _ignored_site(url) -> str:
        """Return the ignored site a link leads to, looking inside LinkedIn's redirect."""
        if not isinstance(url, str):
            return ""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            host = (urlsplit(dict(parse_qsl(parts.query)).get("url", "")).hostname or "").lower()
        return next((site for site in config.EXTERNAL_IGNORED_SITES if host == site or host.endswith("." + site)), "")

    def _find_external_destination(self, main_window: str, job_window: str, timeout: int = 8, tabs_before=()):
        """Encontra a aba do empregador aberta pelo botão externo do LinkedIn."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if getattr(self, "stop_event", None) is not None and self.stop_event.is_set():
                raise InterruptedError("Sinal de parada recebido.")
            handles = self.driver.window_handles
            destination_tabs = [handle for handle in handles if handle not in (main_window, job_window, *tabs_before)]
            if destination_tabs:
                return destination_tabs[-1]
            if job_window in handles:
                try:
                    if "linkedin.com/jobs/" not in self.driver.current_url:
                        return job_window
                except WebDriverException:
                    pass
            time.sleep(0.25)
        return None

    def _wait_for_job_details(self, job, timeout: int = 10, job_id: str = "", expected_title: str = ""):
        """Espera o painel atualizar para a mesma vaga selecionada no cartão."""
        expected_title = self._clean_job_title(expected_title or self._job_title(job))

        def matching_details(driver):
            # A closed vacancy never shows the apply button; do not wait for it.
            if self._closed_notice_in_details(expected_title):
                return driver.find_elements(*self.JOB_DETAILS_PANEL)[0]
            new_panel, control = self._new_details_control(job_id, easy_apply=False)
            if control is not None:
                return new_panel
            for panel in driver.find_elements(By.CSS_SELECTOR, ".jobs-search__job-details--wrapper"):
                title_candidates = [panel.get_attribute("aria-label") or ""]
                title_candidates.extend(
                    element.get_attribute("aria-label") or ""
                    for element in panel.find_elements(By.CSS_SELECTOR, "[aria-label]")
                )
                panel_titles = [" ".join(title.lower().split()) for title in title_candidates if title]
                title_matches = (
                    not expected_title
                    or not panel_titles
                    or any(expected_title in title or title in expected_title for title in panel_titles)
                )
                if title_matches:
                    buttons = panel.find_elements(*self.EXTERNAL_APPLY_BUTTON_ID)
                    if any(button.is_displayed() for button in buttons):
                        return panel
            return False

        try:
            return WebDriverWait(self.driver, timeout, poll_frequency=0.2,
                                 ignored_exceptions=(StaleElementReferenceException,)).until(matching_details)
        except TimeoutException as exc:
            raise TimeoutException(
                f"Job details panel '{expected_title or 'selected job'}' did not load with a visible apply button within {timeout}s"
            ) from exc

    def _restore_main_window(self, main_window: str):
        """Retorna para a janela principal ou para a primeira janela ainda válida."""
        handles = self.driver.window_handles
        if main_window in handles:
            self.driver.switch_to.window(main_window)
        elif handles:
            self.driver.switch_to.window(handles[0])
        self.pause_event.set()

    def search_jobs(self, keywords: str, location: str, base_url: str, easy_apply_mode: bool = True, work_type: str = "Todas", application_mode: str = ""):
        """Navega para a URL de busca; o tipo de candidatura é conferido depois, em cada cartão."""
        mode_text = "Simplificada" if easy_apply_mode else "Normal"
        work_types = self._parse_work_types(work_type)
        self.work_type = ", ".join(work_types) or "Todas"
        self.location_keywords = [
            term.strip().lower()
            for term in location.split(",")
            if term.strip()
        ]
        self.status_queue.put(f"Buscando vagas para '{keywords}' em modo de Candidatura {mode_text}.")
        self.report_store.configure_search(
            palavras_chave=keywords,
            localizacao=location,
            modalidade=self.work_type,
            modo_candidatura=application_mode,
            filtro_candidatura_simplificada=easy_apply_mode,
            url_busca_base=sanitize_url(base_url),
        )
        self.status_queue.put(f"Relatorios detalhados desta execucao: {self.report_store.run_dir}")
        query_params = {
            "keywords": keywords,
            "location": location,
        }
        # No f_AL here: LinkedIn turns it into words added to the search box, changing the
        # search. Simplified vacancies are recognised by their card instead.
        if work_types:
            query_params["f_WT"] = ",".join(self.WORK_TYPE_PARAMS[name] for name in work_types)
        base_url_parts = urlsplit(base_url)
        base_query = [
            (key, value)
            for key, value in parse_qsl(base_url_parts.query, keep_blank_values=True)
            if key.lower() not in ("f_wt", "f_al")
        ]
        base_query.extend(query_params.items())
        url = urlunsplit((
            base_url_parts.scheme,
            base_url_parts.netloc,
            base_url_parts.path,
            urlencode(base_query),
            base_url_parts.fragment,
        ))
        self.status_queue.put(f"URL da busca: {sanitize_url(url)}")
        self.open_url(url)
    
    def _get_job_count(self) -> int:
        """Espera a lista carregar e rola a página exaustivamente para carregar todas as vagas."""
        try:
            self.status_queue.put(f"Aguardando a lista de vagas por até {config.DEFAULT_WAIT_SECONDS:g}s...")
            self.wait.until(EC.visibility_of_element_located(self.JOB_LIST_ITEM))
            
            self.status_queue.put("Iniciando rolagem para carregar todas as vagas da página...")
            last_count = 0
            attempts = 0
            while attempts < 5:
                self._check_control_signals()
                self.driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
                try:
                    WebDriverWait(self.driver, 1.5, poll_frequency=0.2).until(
                        lambda driver: len(driver.find_elements(*self.JOB_LIST_ITEM)) > last_count
                    )
                    current_count = len(self.driver.find_elements(*self.JOB_LIST_ITEM))
                except TimeoutException:
                    current_count = len(self.driver.find_elements(*self.JOB_LIST_ITEM))
                if current_count <= last_count:
                    attempts += 1
                else:
                    last_count = current_count
                    attempts = 0
                self.status_queue.put(f"Carregadas {last_count} vagas até o momento...")

            self.status_queue.put(f"Rolagem finalizada. Encontradas {last_count} vagas REAIS na página.")
            return last_count
        except TimeoutException:
            self.status_queue.put("ERRO: A lista de vagas não carregou dentro do limite configurado.")
            folder = save_failure_context(
                self.driver, "lista_de_vagas", "lista de vagas não carregou",
                selector=".jobs-search-results-list",
            )
            self.status_queue.put(f"HTML sanitizado salvo em: {folder}")
            return 0
            
    def _skip_in_easy_pass(self, index: int, defer_normal_jobs: bool) -> bool:
        """Skip, without delay or report, cards already handled or left for the link pass.

        The list is read again after every submitted application, so handled cards must
        not be retried nor have their recorded outcome overwritten.
        """
        try:
            cards = self.driver.find_elements(*self.JOB_LIST_ITEM)
            if index >= len(cards):
                return False
            card = cards[index]
            if self._card_job_id(card) in self._easy_handled_ids:
                return True
            if not defer_normal_jobs:
                return False
            # The classic layout only renders a card's content when it is on screen.
            self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'});", card)
            try:
                WebDriverWait(self.driver, 2, poll_frequency=0.1).until(lambda _: (card.text or "").strip())
            except TimeoutException:
                return False
            return not card.find_elements(*self.EASY_APPLY_TAG)
        except StaleElementReferenceException:
            return False

    def _click_easy_apply(self, button, job_title: str, job_id: str):
        try:
            button.click()
        except StaleElementReferenceException:
            # The panel was redrawn after the button was found.
            button, notice = self._wait_for_easy_apply(job_title, job_id)
            if button is None:
                raise NoSuchElementException(f"Vaga encerrada: {notice}")
            button.click()

    def _close_application_form(self, results_url: str, timeout: float = 8):
        """Close and discard the form; left open, it hides the list and blocks the next vacancies."""
        self.status_queue.put("Fechando modal de candidatura...")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                dialogs = [item for item in self.driver.find_elements(*self.APPLICATION_DIALOGS) if item.is_displayed()]
                cards = self.driver.find_elements(*self.JOB_LIST_ITEM)
                if not dialogs and any(card.is_displayed() for card in cards[:3]):
                    return
                buttons = [button for dialog in dialogs for button in dialog.find_elements(By.TAG_NAME, "button")
                           if button.is_displayed()]
                discard = next((button for button in buttons
                                if button.get_attribute("data-control-name") == "discard_application_confirm_btn"
                                or button.text.strip().lower() in {"descartar", "discard"}), None)
                # Newest dialog first: it covers the others.
                close = next((button for button in reversed(buttons)
                              if button.get_attribute("aria-label") in {"Fechar", "Dismiss", "Close"}), None)
                if discard or close:
                    self.driver.execute_script("arguments[0].click();", discard or close)
                    if discard:
                        self.status_queue.put("Candidatura incompleta descartada.")
            except WebDriverException as error:
                if is_browser_closed(error):
                    return
                # Otherwise the page is being redrawn; look again.
            time.sleep(0.5)
        self.status_queue.put("O formulário não fechou; reabrindo a lista de vagas...")
        try:
            self.driver.get(results_url)
            self.wait.until(EC.visibility_of_element_located(self.JOB_LIST_ITEM))
        except WebDriverException as error:
            self.status_queue.put(f"AVISO: a lista de vagas não voltou: {sanitize_text(error)}")

    def _stop_if_browser_closed(self, error: Exception, report_id: str | None):
        """Without the browser every other vacancy would fail too, so end the search here."""
        if not is_browser_closed(error):
            return
        if isinstance(error, BrowserClosedError):
            raise error
        record = self.report_store.records.get(report_id, {})
        if record.get("status") == "em_candidatura_externa":
            title = sanitize_text(record.get("vaga", {}).get("title", ""))
            self.status_queue.put(f"AVISO: a candidatura externa de '{title}' ficou sem confirmação. Confira no rastreador de vagas do LinkedIn.")
        self._report_outcome(report_id, "interrompida", "O navegador foi fechado durante esta vaga.")
        raise BrowserClosedError() from error

    def process_easy_apply_jobs(self, curriculum_path: str, defer_normal_jobs: bool = False) -> str:
        """Processa as simplificadas da página; as vagas por link podem ficar para a etapa seguinte."""
        job_count = self._get_job_count()
        if job_count == 0: return "FAIL"
            
        for i in range(job_count):
            self._check_control_signals()
            if self._skip_in_easy_pass(i, defer_normal_jobs):
                continue
            self._wait_between_jobs()
            self.status_queue.put(f"--- Verificando vaga {i + 1} de {job_count} ---")
            
            original_style = None
            job = None
            report_id = None
            try:
                all_jobs = self.driver.find_elements(*self.JOB_LIST_ITEM)
                if i >= len(all_jobs): break
                job = all_jobs[i]
                report_id = self._start_vacancy_report(job)

                self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'smooth'});", job)
                original_style = self._highlight_element(job)

                job_id = self._card_job_id(job)
                if job_id:
                    self._easy_handled_ids.add(job_id)
                if job_id in self.applied_job_ids:
                    self.status_queue.put(f"Vaga {job_id} já está no histórico. Pulando...")
                    self._report_skip(report_id, "vaga ja consta no historico local")
                    continue
                
                if self._card_is_applied(job):
                    self.status_queue.put("Vaga já marcada como candidatada na página. Pulando...")
                    self._report_skip(report_id, "LinkedIn indica candidatura ja realizada")
                    continue

                closed_notice = find_closed_notice(job.text)
                if closed_notice:
                    self._skip_closed_job(report_id, closed_notice)
                    continue

                try:
                    job.find_element(*self.EASY_APPLY_TAG)
                except NoSuchElementException:
                    self.status_queue.put("Vaga normal reservada para a etapa de candidatura por link.")
                    self._report_skip(report_id, "vaga externa reservada para o fluxo correspondente")
                    continue

                location_text = self._card_location(job).lower()
                if self.location_keywords and not any(keyword in location_text for keyword in self.location_keywords):
                    self.status_queue.put(f"Pulando vaga. Localização '{location_text}' não corresponde ao filtro.")
                    self._report_skip(report_id, f"localizacao fora do filtro: {location_text}")
                    continue
                if self._states_work_type(location_text) and not self._matches_work_type(location_text):
                    self.status_queue.put(f"Pulando vaga. Modalidade '{location_text}' não corresponde ao filtro '{self.work_type}'.")
                    self._report_skip(report_id, f"modalidade fora do filtro: {location_text}")
                    continue
                
                if not self._is_job_relevant(job, report_id):
                    continue
                job = self._refresh_job_card(job_id, i)
                if job is None:
                    self.status_queue.put("O cartão da vaga mudou durante a análise; pulando este item.")
                    self._report_skip(report_id, "cartao mudou durante a avaliacao de relevancia")
                    continue
                location_text = self._card_location(job)

                self.status_queue.put(f"Localização OK: '{location_text}'. Processando candidatura...")

                modal_is_open = False
                try:
                    self.report_store.update_job(report_id, status="em_candidatura")
                    self.report_store.add_event(report_id, "inicio_candidatura_simplificada")
                    self._check_control_signals()
                    job_title = self._job_title(job)
                    apply_button, closed_notice = self._open_job(
                        job_id, i, lambda: self._wait_for_easy_apply(job_title, job_id)
                    )
                    self._capture_job_description(report_id)
                    self._check_control_signals()
                    if closed_notice:
                        self._skip_closed_job(report_id, closed_notice)
                        continue
                    work_type_problem = self._work_type_problem_in_details(location_text)
                    if work_type_problem:
                        self._report_skip(report_id, work_type_problem)
                        continue
                    results_url = self.driver.current_url
                    modal_is_open = True
                    self._click_easy_apply(apply_button, job_title, job_id)
                    self._check_control_signals()
                    
                    application_modal = ApplicationModal(
                        self.driver, self.status_queue, self.answer_queue, self.pause_event,
                        self.stop_event, self.answers,
                        report_store=self.report_store, job_report_id=report_id,
                    )
                    status = application_modal.process_application(curriculum_path)
                    self._check_control_signals()
                    
                    if status == "SUCCESS":
                        self._save_applied_job(job_id)
                        self._report_outcome(report_id, "candidatura_enviada", "Candidatura simplificada enviada e confirmada pelo LinkedIn.")
                        self.report_store.add_event(report_id, "candidatura_enviada_com_sucesso")
                        return "PAGE_RELOADED"
                    if status == "LIMIT_REACHED":
                        self._report_outcome(report_id, "limite_de_candidaturas", "LinkedIn indicou que o limite de candidaturas foi atingido.")
                        return "LIMIT_REACHED"
                    self._report_outcome(report_id, "candidatura_falhou_ou_interrompida", "O fluxo de candidatura retornou falha; consulte os eventos e o pacote HTML de depuracao.")
                    self.status_queue.put("Candidatura falhou ou foi pulada.")
                
                except InterruptedError as e:
                    self._report_outcome(report_id, "interrompida", "Processamento interrompido pelo usuario.", str(e))
                    self.status_queue.put(str(e))
                    break 
                except Exception as e:
                    self._stop_if_browser_closed(e, report_id)
                    self._report_outcome(report_id, "interrompida" if self.stop_event.is_set() else "erro", "Parada solicitada durante a vaga." if self.stop_event.is_set() else "Erro ao processar a candidatura simplificada.", str(e))
                    if self.stop_event.is_set():
                        self.status_queue.put("Parada solicitada; interrompendo o processamento de vagas.")
                        break
                    self.status_queue.put(f"ERRO ao processar vaga: {sanitize_text(e)}.")
                    try:
                        folder = save_failure_context(self.driver, f"vaga_simplificada_{job_id}", e)
                        self.status_queue.put(f"HTML sanitizado salvo em: {folder}")
                    except Exception:
                        pass
                
                finally:
                    if modal_is_open and not self.stop_event.is_set():
                        self._close_application_form(results_url)
            
            except (NoSuchElementException, StaleElementReferenceException) as e:
                self._report_outcome(report_id, "erro_ao_ler_cartao", "Cartao ausente ou atualizado durante a leitura.", str(e))
                self.status_queue.put(f"Item {i+1} não é uma vaga padrão ou está 'stale' ({e.__class__.__name__}). Pulando.")
            
            except Exception as e:
                self._stop_if_browser_closed(e, report_id)
                self._report_outcome(report_id, "erro_ao_processar_vaga", "Falha inesperada ao ler ou filtrar esta vaga.", str(e))
                self.status_queue.put(f"Falha ao processar o cartao da vaga: {sanitize_text(e)}")

            finally:
                if job and original_style is not None and not self.stop_event.is_set():
                    try: self._unhighlight_element(job, original_style)
                    except StaleElementReferenceException: pass

        return "PROCESSED"

    def process_normal_jobs(self):
        job_count = self._get_job_count()
        if job_count == 0: return

        main_window = self.driver.current_window_handle
        for i in range(job_count):
            self._check_control_signals()
            if self._skip_in_easy_pass(i, defer_normal_jobs=False):
                continue
            self._wait_between_jobs()
            self.status_queue.put(f"--- Verificando vaga {i + 1} de {job_count} ---")

            original_style = None
            job = None
            report_id = None
            external_window = main_window
            tabs_before = []
            try:
                all_jobs = self.driver.find_elements(*self.JOB_LIST_ITEM)
                if i >= len(all_jobs): break
                job = all_jobs[i]
                report_id = self._start_vacancy_report(job)

                self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'auto'});", job)
                original_style = self._highlight_element(job)

                job_id = self._card_job_id(job)
                if job_id in self.applied_job_ids:
                    self.status_queue.put(f"Vaga {job_id} já está no histórico. Pulando...")
                    self._report_skip(report_id, "vaga ja consta no historico local")
                    continue
                
                if self._card_is_applied(job):
                    self.status_queue.put("Vaga já candidatada na página. Pulando...")
                    self._report_skip(report_id, "LinkedIn indica candidatura ja realizada")
                    continue

                closed_notice = find_closed_notice(job.text)
                if closed_notice:
                    self._skip_closed_job(report_id, closed_notice)
                    continue

                location_text = self._card_location(job).lower()
                if self.location_keywords and not any(keyword in location_text for keyword in self.location_keywords):
                    self.status_queue.put(f"Pulando vaga. Localização '{location_text}' não corresponde ao filtro.")
                    self._report_skip(report_id, f"localizacao fora do filtro: {location_text}")
                    continue
                if self._states_work_type(location_text) and not self._matches_work_type(location_text):
                    self.status_queue.put(f"Pulando vaga. Modalidade '{location_text}' não corresponde ao filtro '{self.work_type}'.")
                    self._report_skip(report_id, f"modalidade fora do filtro: {location_text}")
                    continue
                
                if not self._is_job_relevant(job, report_id):
                    continue
                job = self._refresh_job_card(job_id, i)
                if job is None:
                    self.status_queue.put("O cartão da vaga mudou durante a análise; pulando este item.")
                    self._report_skip(report_id, "cartao mudou durante a avaliacao de relevancia")
                    continue
                location_text = self._card_location(job)

                self.status_queue.put(f"Localização OK: '{location_text}'.")

                try:
                    job.find_element(*self.EASY_APPLY_TAG)
                    self.status_queue.put("Vaga simplificada encontrada. Pulando no modo de busca normal.")
                    self._report_skip(report_id, "vaga simplificada nao processada no fluxo externo")
                    continue
                except NoSuchElementException:
                    try:
                        results_url = self.driver.current_url
                        self.status_queue.put("VAGA NORMAL: Clicando no cartão para abrir os detalhes da vaga...")
                        job_title = self._job_title(job)
                        details_panel = self._open_job(
                            job_id, i,
                            lambda: self._wait_for_job_details(job, job_id=job_id, expected_title=job_title),
                        )
                        closed_notice = self._closed_notice_in_details(job_title)
                        if closed_notice:
                            self._skip_closed_job(report_id, closed_notice)
                            continue
                        work_type_problem = self._work_type_problem_in_details(location_text)
                        if work_type_problem:
                            self._report_skip(report_id, work_type_problem)
                            continue
                        self._capture_job_description(report_id, details_panel)
                        self.report_store.update_job(report_id, status="em_candidatura_externa")
                        self.report_store.add_event(report_id, "detalhes_da_vaga_abertos")
                        self._check_control_signals()
                        details_button = WebDriverWait(self.driver, 5, poll_frequency=0.2).until(
                            lambda _: self._new_details_control(job_id, easy_apply=False)[1]
                            or next((button for button in details_panel.find_elements(*self.EXTERNAL_APPLY_BUTTON_ID)
                                            if button.is_displayed() and button.is_enabled()), False)
                        )

                        ignored_site = self._ignored_site(details_button.get_attribute("href"))
                        if ignored_site:
                            self.status_queue.put(f"Candidatura no site {ignored_site}, que está na lista de ignorados. Pulando...")
                            self._report_skip(report_id, f"site externo ignorado: {ignored_site}")
                            continue

                        self._check_control_signals()
                        self.status_queue.put("Painel da vaga aberto. Clicando em 'Candidatar-se'...")
                        tabs_before = self.driver.window_handles
                        self._click_external_apply_button(details_button)
                        self.report_store.add_event(report_id, "botao_candidatar_se_externo_clicado")
                        self._check_control_signals()
                        self.status_queue.put("Botão externo 'Candidatar-se' clicado.")
                        for locator in (self.EXTERNAL_CONTINUE_BUTTON, self.EXTERNAL_CONTINUE_BUTTON_FALLBACK):
                            continue_button = self._find_clickable_element(locator, 2)
                            self._check_control_signals()
                            if continue_button is not None:
                                continue_button.click()
                                self._check_control_signals()
                                self.status_queue.put("Modal de compartilhamento de perfil encontrado. Botão 'Continuar' clicado.")
                                break
                        destination_window = self._find_external_destination(
                            main_window, external_window, tabs_before=tabs_before)
                        if destination_window:
                            self.status_queue.put("Link de candidatura aberto em outra guia. Você pode continuar usando o navegador.")
                            self._read_external_posting(destination_window, report_id)
                            self._check_control_signals()
                            # The link may hide the final site behind another redirect.
                            ignored_site = self._ignored_site(self.driver.current_url)
                            if ignored_site:
                                self.status_queue.put(f"O link levou ao site {ignored_site}, que está na lista de ignorados. Fechando...")
                                if destination_window == main_window:
                                    self.open_url(results_url)
                                else:
                                    self.driver.close()
                                    self._restore_main_window(main_window)
                                self._report_skip(report_id, f"site externo ignorado: {ignored_site}")
                                continue
                            if destination_window == main_window:
                                # Se o site abriu na mesma aba, recria a busca em outra aba
                                # para permitir que a pessoa conclua a candidatura externa.
                                self.driver.switch_to.new_window("tab")
                                main_window = self.driver.current_window_handle
                                self.open_url(results_url)
                                self._wait_for_external_tab_close(destination_window, main_window)
                            else:
                                self._wait_for_external_tab_close(destination_window, main_window)
                        else:
                            self.status_queue.put("AVISO: O clique não abriu um site externo; os detalhes da vaga continuam disponíveis para conferência.")
                            self._restore_main_window(main_window)
                        self._check_control_signals()
                        # Restore LinkedIn after the external tab closes; the driver may still target a closed handle.
                        self._restore_main_window(main_window)
                        # Without an external site there was no application to confirm.
                        confirmed = bool(destination_window) and self._confirm_offsite_application(job_id)
                        self._report_outcome(
                            report_id,
                            "candidatura_externa_confirmada" if confirmed else "link_externo_aberto_manual",
                            "Candidatura externa confirmada pelo bot ao clicar em Sim." if confirmed else "Link externo aberto; conclusao da candidatura depende de acao manual e nao foi confirmada pelo LinkedIn.",
                        )
                        self.report_store.add_event(report_id, "confirmacao_externa_sim" if confirmed else "aguardando_candidatura_externa_manual")
                    except Exception as e:
                        self._stop_if_browser_closed(e, report_id)
                        self._report_outcome(
                            report_id,
                            "interrompida" if self.stop_event.is_set() else "erro_candidatura_externa",
                            "Parada solicitada durante o fluxo externo." if self.stop_event.is_set() else "Falha ao abrir ou acompanhar a candidatura externa.",
                            str(e),
                        )
                        if self.stop_event.is_set():
                            self.status_queue.put("Parada solicitada; nenhuma outra vaga sera processada.")
                            break
                        self.status_queue.put(f"Não foi possível abrir a candidatura por link: {sanitize_text(e)}")
                        try:
                            folder = save_failure_context(
                                self.driver, f"vaga_externa_{job_id}", e,
                                selector=".jobs-search__job-details--wrapper, .jobs-search-results-list",
                            )
                            self.status_queue.put(f"HTML sanitizado salvo em: {folder}")
                        except Exception:
                            self.status_queue.put("AVISO: Contexto HTML desta falha não pôde ser salvo.")
                        try:
                            handles = self.driver.window_handles
                            other_open_windows = [handle for handle in handles if handle != main_window and handle not in tabs_before]
                            if other_open_windows:
                                self.pause_event.set()
                                self.status_queue.put("Outras janelas continuam abertas; mantendo o foco atual do navegador.")
                            else:
                                self._restore_main_window(main_window)
                        except Exception as restore_error:
                            self.status_queue.put(f"ERRO: Não foi possível recuperar a aba principal: {sanitize_text(restore_error)}")
                
            except (NoSuchElementException, StaleElementReferenceException) as e:
                self._report_outcome(report_id, "erro_ao_ler_cartao", "Falha ao ler o cartao; consulte o erro e o HTML de depuracao.", str(e))
                self.status_queue.put(f"Item {i+1} mudou durante a leitura ({e.__class__.__name__}); pulando.")
                try:
                    folder = save_failure_context(self.driver, f"vaga_{i+1}", e, selector=".jobs-search-results-list")
                    self.status_queue.put(f"HTML sanitizado salvo em: {folder}")
                except Exception:
                    pass
            
            except Exception as e:
                self._stop_if_browser_closed(e, report_id)
                self._report_outcome(report_id, "erro_ao_processar_vaga", "Falha inesperada ao ler ou filtrar esta vaga.", str(e))
                self.status_queue.put(f"Falha ao processar o cartao da vaga: {sanitize_text(e)}")

            finally:
                if job and original_style is not None and not self.stop_event.is_set():
                    try: self._unhighlight_element(job, original_style)
                    except StaleElementReferenceException: pass

    def go_to_next_page(self) -> bool:
        try:
            self._check_control_signals()
            self.driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            next_button = self._find_element(self.NEXT_PAGE_BUTTON)
            if next_button.get_attribute("disabled"):
                self.status_queue.put("Botão 'Avançar' desabilitado. Fim da paginação.")
                return False
            first_job_id = self._card_job_id(self._find_element(self.JOB_LIST_ITEM))
            self.status_queue.put("Clicando em 'Avançar'...")
            self.driver.execute_script("arguments[0].click();", next_button)
            self.status_queue.put("Aguardando nova página carregar...")

            def page_changed(driver):
                # The new layout may reuse elements, so compare IDs instead of staleness.
                try:
                    cards = driver.find_elements(*self.JOB_LIST_ITEM)
                    return bool(cards) and self._card_job_id(cards[0]) not in ("", first_job_id)
                except StaleElementReferenceException:
                    return False

            self.wait.until(page_changed)
            self.status_queue.put("Nova página carregada.")
            return True
        except (TimeoutException, NoSuchElementException):
            self.status_queue.put("Botão 'Avançar' não encontrado. Fim dos resultados.")
            return False
        except Exception as e:
            self._stop_if_browser_closed(e, None)
            self.status_queue.put(f"Erro ao mudar de página: {sanitize_text(e)}")
            return False
