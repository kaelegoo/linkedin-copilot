# browser/driver_factory.py
import json
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.common.exceptions import NoSuchWindowException, WebDriverException


DEBUGGER_ADDRESS = "127.0.0.1:9222"
BLANK_PAGES = ("", "about:blank", "chrome://newtab", "chrome://new-tab-page")


def _debug_page_targets():
    try:
        with urlopen(f"http://{DEBUGGER_ADDRESS}/json/list", timeout=1) as response:
            targets = json.loads(response.read().decode("utf-8"))
        return [
            target for target in targets
            if target.get("type") == "page" and target.get("webSocketDebuggerUrl")
        ]
    except (OSError, URLError, json.JSONDecodeError, TypeError):
        return []


def _wait_for_debug_page(timeout: float = 20.0, stop_event=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Conexão com o Chrome interrompida pelo usuário.")
        targets = _debug_page_targets()
        if targets:
            return targets
        wait_for = min(0.25, max(0.0, deadline - time.monotonic()))
        if stop_event is None:
            time.sleep(wait_for)
        elif stop_event.wait(wait_for):
            raise InterruptedError("Conexão com o Chrome interrompida pelo usuário.")
    raise RuntimeError(
        "O Chrome abriu a porta 9222, mas não disponibilizou nenhuma guia ativa. "
        "Mantenha uma guia do Chrome aberta e tente novamente."
    )


def _usable_handles(targets, handles) -> list:
    """Handles of LinkedIn tabs, most recent first, then of blank tabs.

    window_handles also lists browser panels, which are not "page" targets. Depending
    on the version, a handle is the target id with or without the CDwindow- prefix.
    """
    by_target = {handle.removeprefix("CDwindow-"): handle for handle in handles}
    linkedin, blank = [], []
    for target in targets:
        handle = by_target.get(target.get("id"))
        url = target.get("url") or ""
        host = urlsplit(url).hostname or ""
        if handle is None:
            continue
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            linkedin.append(handle)
        elif url.rstrip("/") in BLANK_PAGES:
            blank.append(handle)
    return linkedin + blank


def create_driver(stop_event=None) -> webdriver.Chrome:
    """Attach Selenium to a ready Chrome debugging target and select a live tab."""
    targets = _wait_for_debug_page(stop_event=stop_event)
    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", DEBUGGER_ADDRESS)

    driver = webdriver.Chrome(options=chrome_options)
    try:
        handles = driver.window_handles
        for handle in _usable_handles(targets, handles):
            try:
                driver.switch_to.window(handle)
                _ = driver.current_url
                return driver
            except (NoSuchWindowException, WebDriverException):
                continue

        # Never take over another site's tab or a browser panel, such as Gemini's.
        for handle in handles:
            try:
                driver.switch_to.window(handle)
                driver.switch_to.new_window("tab")
                return driver
            except (NoSuchWindowException, WebDriverException):
                continue

        raise RuntimeError(
            "O Chrome respondeu, mas todas as guias foram fechadas antes da conexão do robô. "
            "Abra uma guia e tente novamente."
        )
    except Exception:
        # Stop only the temporary driver service; keep the user's Chrome session open.
        try:
            driver.service.stop()
        except Exception:
            pass
        raise
