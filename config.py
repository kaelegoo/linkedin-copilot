"""Application settings. Personal values are loaded from the local .env file."""

import os
import re
import sys
import json
from pathlib import Path

from dotenv import load_dotenv

# The packaged .exe unpacks its code to a temporary folder, so user files
# (.env, data, candidate profile) are read from the folder holding the .exe.
ROOT_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
load_dotenv(ROOT_DIR / ".env")


def _default_data_dir() -> Path:
    if os.name == "nt":
        return Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "LinkedInCopilot"
    return Path.home() / ".local" / "share" / "linkedin-copilot"


def _path_from_env(name: str, default: Path) -> Path:
    value = os.getenv(name)
    path = Path(value).expanduser() if value else default
    return path if path.is_absolute() else ROOT_DIR / path


DATA_DIR = _path_from_env("APP_DATA_DIR", _default_data_dir())
DEBUG_DIR = _path_from_env("APP_DEBUG_DIR", DATA_DIR / "debug")
LOG_DIR = _path_from_env("APP_LOG_DIR", DATA_DIR / "logs")
JOB_REPORTS_DIR = DATA_DIR / "relatorios_vagas"
AI_PROFILE_FILE = _path_from_env("AI_PROFILE_FILE", DATA_DIR / "candidate_profile.txt")

LINKEDIN_EMAIL = os.getenv("LINKEDIN_EMAIL", "").strip()
LINKEDIN_SENHA = os.getenv("LINKEDIN_SENHA", "")
CAMINHO_CURRICULO = os.getenv("CAMINHO_CURRICULO", "").strip()
AI_ENABLED = os.getenv("AI_ENABLED", "false").strip().lower() in {"1", "true", "yes", "sim"}
AI_PROFILE_CONTEXT = os.getenv("AI_PROFILE_CONTEXT", "").strip()
AI_BASE_URL = os.getenv("AI_BASE_URL", "http://127.0.0.1:8080/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "/zip/Qwen3.5-2B-Q8_0.gguf").strip()
AI_ALLOW_REMOTE = os.getenv("AI_ALLOW_REMOTE", "false").strip().lower() in {"1", "true", "yes", "sim"}
AI_TIMEOUT_SECONDS = float(os.getenv("AI_TIMEOUT_SECONDS", "15"))
AI_REVIEW_PAUSE_SECONDS = max(0.0, float(os.getenv("AI_REVIEW_PAUSE_SECONDS", "2")))
AI_RESPONSE_LANGUAGE = os.getenv("AI_RESPONSE_LANGUAGE", "Portuguese").strip() or "Portuguese"
_AI_EXCLUDED_ROLE_TERMS_ENV = tuple(
    term.strip()
    for term in os.getenv("AI_EXCLUDED_ROLE_TERMS", "").split(",")
    if term.strip()
)
AI_EXCLUDED_ROLE_TERMS_FILE = DATA_DIR / "excluded_role_terms.json"
# Terms added by the user, marked or not; the file above holds only the marked ones.
CUSTOM_ROLE_TERMS_FILE = DATA_DIR / "custom_role_terms.json"
if AI_EXCLUDED_ROLE_TERMS_FILE.is_file():
    try:
        _saved_excluded_terms = json.loads(AI_EXCLUDED_ROLE_TERMS_FILE.read_text(encoding="utf-8"))
        AI_EXCLUDED_ROLE_TERMS = tuple(
            term.strip() for term in _saved_excluded_terms
            if isinstance(term, str) and term.strip()
        ) if isinstance(_saved_excluded_terms, list) else None
    except (OSError, json.JSONDecodeError):
        AI_EXCLUDED_ROLE_TERMS = None
else:
    AI_EXCLUDED_ROLE_TERMS = _AI_EXCLUDED_ROLE_TERMS_ENV or None

PALAVRAS_CHAVE = os.getenv("PALAVRAS_CHAVE", "Analista de infraestrutura")
LOCALIZACAO = os.getenv("LOCALIZACAO", "Brasil")
TIPO_VAGA = os.getenv("TIPO_VAGA", "Todas")
WORK_TYPES_FILE = DATA_DIR / "work_types.json"
SEARCH_TEXT_FILE = DATA_DIR / "search_text.json"
LOCATIONS_KEYWORDS = [
    term.strip().lower()
    for term in os.getenv("LOCATIONS_KEYWORDS", "remoto,goiânia").split(",")
    if term.strip()
]


def parse_sites(text: str) -> tuple:
    """Read site addresses, pasted as links or not, separated by commas or spaces."""
    sites = []
    for item in re.split(r"[,;\s]+", text.lower()):
        site = re.sub(r"^https?://", "", item).split("/")[0].split(":")[0].removeprefix("www.").strip(".")
        if site and site not in sites:
            sites.append(site)
    return tuple(sites)


# External applications on these sites (and their subdomains) are skipped.
EXTERNAL_IGNORED_SITES = parse_sites(os.getenv("EXTERNAL_IGNORED_SITES", "bne.com.br"))

CHROME_EXECUTABLE_PATH = os.getenv(
    "CHROME_EXECUTABLE_PATH",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)
CHROME_DEBUG_PROFILE_PATH = os.getenv("CHROME_DEBUG_PROFILE_PATH", r"C:\ChromeDebugProfile")

URL_LOGIN = "https://www.linkedin.com/login"
URL_BASE_VAGAS = "https://www.linkedin.com/jobs/search/"
URL_FEED = "https://www.linkedin.com/feed/"

ANSWERS_FILE = str(DATA_DIR / "answers.json")
CONFIRMED_ANSWERS_FILE = str(DATA_DIR / "answers_confirmed.json")
SESSION_FILE = str(DATA_DIR / "linkedin_session.json")
APPLIED_JOBS_FILE = str(DATA_DIR / "applied_jobs.json")
LOG_FILE = str(LOG_DIR / "bot_execution.log")
PAUSE_FLAG_FILE = str(DATA_DIR / "pause.flag")
STOP_FLAG_FILE = str(DATA_DIR / "stop.flag")

DEFAULT_WAIT_SECONDS = float(os.getenv("SELENIUM_WAIT_SECONDS", "10"))
TRANSITION_WAIT_SECONDS = float(os.getenv("TRANSITION_WAIT_SECONDS", "5"))
JOB_INTERVAL_SECONDS = max(0.0, float(os.getenv("JOB_INTERVAL_SECONDS", "4")))


def validate_runtime_config() -> None:
    missing = [
        name
        for name, value in (
            ("LINKEDIN_EMAIL", LINKEDIN_EMAIL),
            ("LINKEDIN_SENHA", LINKEDIN_SENHA),
            ("CAMINHO_CURRICULO", CAMINHO_CURRICULO),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            "Configuração obrigatória ausente no .env: " + ", ".join(missing)
        )


def ensure_runtime_dirs() -> None:
    for directory in (DATA_DIR, DEBUG_DIR, LOG_DIR, JOB_REPORTS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            directory.chmod(0o700)
