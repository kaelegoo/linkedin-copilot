"""Remember the candidate's own answers and recognize differently worded questions.

Nothing here is inferred by a model: a similar question only yields a suggestion that the
user confirms. Once confirmed, that exact wording is answered automatically.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import unicodedata
from pathlib import Path

import config


_LOCK = threading.Lock()
SIMILARITY = 0.6

# First match wins; questions are only comparable when they ask for the same kind of thing.
_INTENTS = (
    ("salario atual", r"(?:salario|remuneracao) (?:mensal )?atual\b|ultimo salario|current salary"),
    ("salario", r"salari|remuneracao|salary|compensation"),
    ("tempo", r"quantos anos|quanto tempo|tempo de experiencia|how many years|how long"),
    ("nivel", r"\bnivel\b|proficiencia|fluencia|\blevel\b|proficiency"),
    ("aceite", r"\baceit|disponibilidade|disponivel|disposto|disposta|confortavel|willing|comfortable|available|relocate"),
    ("posse", r"\bpossui|\btem\b|\btens\b|conhecimento|experiencia|dominio|\bja (?:atuou|trabalhou|usou|utilizou)|do you have|have you|experience"),
)
_FILLER = frozenset(
    "a ao aos as o os um uma de da do das dos e ou em no na nos nas com para pra por pelo pela que se seu sua seus suas "
    "voce vc tu te ja ha qual quais quanto quantos quantas tempo ano anos experiencia experiencias profissional trabalho trabalha "
    "trabalhou trabalhar trabalhando usa usou utiliza utilizou utilizar usar atua atuou atuando atuar possui tem tens ter "
    "conhecimento conhecimentos dominio vivencia esta este desta deste vaga atualmente informe favor gentileza seria "
    "pretensao salarial salario expectativa remuneracao nivel proficiencia fluencia avalia como considera aceita aceitaria "
    "aceito disponibilidade disponivel disposto disposta confortavel sente "
    "what which the of an and or in on with for to is are do does you your yours how many much long years year work working worked "
    "experience have has had what currently current this position role job use used using salary expectation expectations "
    "expected desired level proficiency would be willing comfortable available knowledge".split()
)
# Values are written as they look after the plural "s" is removed (ingles -> ingle).
_SYNONYMS = {"english": "ingle", "spanish": "espanhol", "portuguese": "portugue", "network": "rede", "networking": "rede"}
_NEGATIONS = frozenset(("nao", "sem", "not", "without", "exceto", "except"))
_EXCLUSIVE = (frozenset(("clt", "pj")), frozenset(("remoto", "presencial", "hibrido")))

# Answers that depend on the vacancy are always shown before being used.
_ALWAYS_CONFIRM = re.compile(
    r"salari|remuneracao|salary|compensation|por que\b|porque\b|\bwhy\b|motiv|carta de apresentacao|cover letter"
    r"|quando (?:pode|voce pode|poderia)|data de inicio|start date|when can you"
)
# Identity documents and secrets are never stored.
_NEVER_STORE = re.compile(
    r"\bcpf\b|\brg\b|numero da (?:sua )?cnh|\bpis\b|\bssn\b|social security|senha|password|passaporte|passport|cartao de credito|credit card"
    r"|conta bancaria|bank account|chave pix|data de nascimento|date of birth|birth ?date"
)


class AnswerFileError(Exception):
    """The answers file exists but cannot be read; it must not be overwritten."""


def _fold(text: object) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().casefold()


def question_key(question: str) -> str:
    """Canonical wording: no accents, case, punctuation, repeated lines or leading "voce"."""
    lines = []
    for line in str(question or "").splitlines():
        # Keep the signs that tell technologies apart: c++, c#, .net, node.js, ci/cd.
        line = " ".join(re.findall(r"\.?\w+(?:[./]\w+)*[+#]*", _fold(line)))
        line = re.sub(r"^voce ", "", line)
        if line and line not in lines:
            lines.append(line)
    return " ".join(lines)


def always_confirm(question: str) -> bool:
    return bool(_ALWAYS_CONFIRM.search(question_key(question)))


def may_store(question: str) -> bool:
    return bool(question_key(question)) and not _NEVER_STORE.search(question_key(question))


def _signature(key: str) -> tuple[str, frozenset[str]]:
    intent = next((name for name, pattern in _INTENTS if re.search(pattern, key)), "outro")
    words = set()
    for word in key.split():
        if word in _FILLER:
            continue
        word = re.sub(r"(?<=\w{4})s$", "", word)
        words.add(_SYNONYMS.get(word, word))
    return intent, frozenset(words)


def _similarity(first: tuple, second: tuple) -> float:
    (intent, words), (other_intent, other_words) = first, second
    if intent != other_intent:
        return 0.0
    difference = words ^ other_words
    if difference & _NEGATIONS or any(word[0].isdigit() for word in difference):
        return 0.0
    for group in _EXCLUSIVE:
        if words & group and other_words & group and words & group != other_words & group:
            return 0.0
    if not words and not other_words:
        return 1.0 if intent in {"salario", "salario atual", "tempo"} else 0.0
    score = len(words & other_words) / len(words | other_words)
    # Salary questions mostly differ in courtesy words, and are always confirmed anyway.
    return max(score, SIMILARITY) if intent in {"salario", "salario atual"} else score


def similar_answers(question: str, answers: dict) -> list[tuple[str, str]]:
    """Saved (question, answer) pairs that probably ask the same thing, best match first."""
    key = question_key(question)
    signature = _signature(key)
    found = []
    for position, (saved, answer) in enumerate(answers.items()):
        saved_key = question_key(saved)
        answer = str(answer or "").strip()
        if not answer or saved_key == question_key(answer) or saved_key == key:
            continue
        score = _similarity(signature, _signature(saved_key))
        if score >= SIMILARITY:
            found.append((score, position, saved, answer))
    # Prefer the closest wording, then the most recently saved.
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [(saved, answer) for _, _, saved, answer in found]


def _read(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AnswerFileError(f"nao foi possivel ler {Path(path).name}") from error
    if not isinstance(value, type(default)):
        raise AnswerFileError(f"formato inesperado em {Path(path).name}")
    return value


def _write(path: str, value) -> None:
    config.ensure_runtime_dirs()
    temporary = f"{path}.tmp"
    Path(temporary).write_text(json.dumps(value, ensure_ascii=False, indent=4), encoding="utf-8")
    if os.name != "nt":
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def load() -> tuple[dict, set[str]]:
    """Return (answers, keys of the questions confirmed by the user)."""
    with _LOCK:
        return _read(config.ANSWERS_FILE, {}), set(_read(config.CONFIRMED_ANSWERS_FILE, []))


def _update(question: str, answer: str | None) -> tuple[dict, set[str]]:
    """Change one question on disk, keeping edits made elsewhere in the meantime."""
    key = question_key(question)
    with _LOCK:
        answers = _read(config.ANSWERS_FILE, {})
        confirmed = set(_read(config.CONFIRMED_ANSWERS_FILE, []))
        backup = f"{config.ANSWERS_FILE}.bak"
        if answers and not os.path.exists(backup):
            shutil.copy2(config.ANSWERS_FILE, backup)
        # Older files may hold the same question under several spellings.
        answers = {saved: value for saved, value in answers.items() if question_key(saved) != key}
        confirmed.discard(key)
        if answer is not None:
            lines = {question_key(line): line.strip() for line in reversed(question.splitlines()) if question_key(line)}
            answers["\n".join(reversed(lines.values()))] = answer
            confirmed.add(key)
        _write(config.ANSWERS_FILE, answers)
        _write(config.CONFIRMED_ANSWERS_FILE, sorted(confirmed))
        return answers, confirmed


def remember(question: str, answer: str) -> tuple[dict, set[str]]:
    if not may_store(question) or not str(answer).strip():
        return load()
    return _update(question, str(answer).strip())


def forget(question: str) -> tuple[dict, set[str]]:
    return _update(question, None)


class InputRequest(str):
    """Status message asking the user for an answer, with the details the dialog needs."""

    PREFIX = "USER_INPUT_REQUIRED|"

    def __new__(cls, question, options=(), field_type="text", suggestion="", origin="", notice=""):
        request = super().__new__(cls, cls.PREFIX + question)
        request.question, request.options, request.field_type = question, list(options), field_type
        request.suggestion, request.origin, request.notice = suggestion, origin, notice
        return request
