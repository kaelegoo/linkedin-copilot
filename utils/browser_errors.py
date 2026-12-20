"""Recognizes the errors raised when the browser itself is gone, not just an element."""

from selenium.common.exceptions import InvalidSessionIdException, WebDriverException
from urllib3.exceptions import HTTPError

_CLOSED_MARKERS = ("invalid session id", "not connected to devtools", "chrome not reachable", "disconnected:")


class BrowserClosedError(Exception):
    """The browser was closed or lost its connection; no other vacancy can be processed."""

    def __init__(self):
        super().__init__("O Chrome usado pelo robô foi fechado ou perdeu a conexão.")


def is_browser_closed(error: BaseException) -> bool:
    if isinstance(error, (BrowserClosedError, InvalidSessionIdException, HTTPError)):
        return True
    return isinstance(error, WebDriverException) and any(
        marker in str(error).lower() for marker in _CLOSED_MARKERS
    )
