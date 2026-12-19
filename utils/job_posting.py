"""Normalize job data: schema.org JobPosting blocks, salaries, contract types and closed notices.

Pure functions only (no browser access), so everything here is unit-testable.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from datetime import datetime, time as clock_time, timezone


_CURRENCIES = {"R$": "BRL", "US$": "USD", "$": "USD", "€": "EUR", "£": "GBP"}
_UNIT_WORDS = {
    "hora": ("hora", "hour", "hr", "h"),
    "dia": ("dia", "day"),
    "semana": ("semana", "week", "wk"),
    "mes": ("mes", "month", "mo"),
    "ano": ("ano", "year", "yr"),
}
_UNITS = {word: unit for unit, words in _UNIT_WORDS.items() for word in words}

_AMOUNT = r"\d[\d.,]*(?:\s?(?:k|mil)\b)?"
_CURRENCY = r"(?:R\$|US\$|\$|€|£)"
_UNIT = r"(?:\s*(?:/|por\b|per\b|an?\b)\s*(?:hora|hour|hr|h|dia|day|semana|week|wk|m[eê]s|month|mo|ano|year|yr)\b)"
_SALARY_RE = re.compile(
    rf"(?P<currency>{_CURRENCY})\s?(?P<low>{_AMOUNT})(?P<unit1>{_UNIT})?"
    rf"(?:\s?(?:[-–—]|a\b|to\b)\s?{_CURRENCY}?\s?(?P<high>{_AMOUNT})(?P<unit2>{_UNIT})?)?",
    re.IGNORECASE,
)

_CONTRACT_PATTERNS = (
    ("Estagio", r"\bestagio\b|\bestagiari[oa]\b|\bintern(?:ship)?\b"),
    ("Meio periodo", r"\bmeio periodo\b|\bpart[ _-]?time\b"),
    ("Temporario", r"\btemporari[oa]\b|\btemporary\b"),
    ("Contrato", r"\bcontrato\b|\bcontract(?:or)?\b"),
    ("Voluntario", r"\bvoluntari[oa]\b|\bvolunteer\b"),
    ("Tempo integral", r"\btempo integral\b|\bfull[ _-]?time\b"),
)

# Matched against a whole line, never a fragment, so a description that merely
# mentions closed vacancies does not close the current one.
_CLOSED_RE = re.compile(
    r"(?:nao (?:esta )?(?:mais )?aceita(?:ndo)?(?: mais)? (?:novas )?candidaturas"
    r"|(?:esta )?vaga (?:foi )?(?:encerrada|expirada|preenchida)"
    r"|candidaturas encerradas"
    r"|no longer accepting applications"
    r"|this job (?:is no longer available|has expired))"
)


def _plain(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return " ".join(text.casefold().split())


def find_closed_notice(text: str) -> str:
    """Return the notice saying that applications are closed, or an empty string."""
    for line in re.split(r"[\r\n·•]+", str(text or "")):
        if _CLOSED_RE.fullmatch(_plain(line).rstrip(" .!")):
            return " ".join(line.split())
    return ""


def normalize_contract_type(value: object) -> str:
    """Map a Portuguese/English label or schema.org value to one fixed category."""
    values = value if isinstance(value, list) else [value]
    for item in values:
        text = _plain(item)
        for category, pattern in _CONTRACT_PATTERNS:
            if re.search(pattern, text):
                return category
    return ""


def _to_number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(_AMOUNT, str(value), re.IGNORECASE)
    if not match:
        return None
    raw = match.group(0).casefold()
    multiplier = 1000 if re.search(r"k|mil", raw) else 1
    digits = re.sub(r"[^\d.,]", "", raw).rstrip(".,")
    # The last separator is decimal unless it is followed by exactly three digits.
    decimal = re.search(r"[.,](\d{1,2}|\d{4,})$", digits)
    if decimal:
        whole = re.sub(r"[.,]", "", digits[:decimal.start()])
        digits = f"{whole}.{decimal.group(1)}"
    else:
        digits = re.sub(r"[.,]", "", digits)
    return float(digits) * multiplier


def _salary(low, high, currency: str, unit: str) -> dict:
    if low is None and high is None:
        return {}
    return {"minimo": low, "maximo": high if high is not None else low, "moeda": currency, "unidade": unit}


def parse_salary(text: str) -> tuple[str, dict]:
    """Find the first salary in free text; return (displayed text, structured salary)."""
    match = _SALARY_RE.search(str(text or ""))
    if not match:
        return "", {}
    low_text, high_text = match.group("low"), match.group("high")
    low, high = _to_number(low_text), _to_number(high_text)
    # "R$ 5 a 7 mil" means 5,000 to 7,000.
    if low is not None and high is not None and low < 1000 <= high and re.search(r"k|mil", high_text, re.I):
        if not re.search(r"k|mil", low_text, re.I):
            low *= 1000
    unit_text = match.group("unit2") or match.group("unit1") or ""
    unit_word = re.search(r"[a-z]+$", _plain(unit_text))
    return match.group(0).strip(" .,"), _salary(
        low, high,
        _CURRENCIES[match.group("currency").upper()],
        _UNITS.get(unit_word.group(0), "") if unit_word else "",
    )


def format_salary(salary: object) -> str:
    """Short human-readable form of a structured salary."""
    if not isinstance(salary, dict):
        return ""
    values = [salary.get("minimo"), salary.get("maximo")]
    values = list(dict.fromkeys(value for value in values if isinstance(value, (int, float))))
    if not values:
        return ""
    amounts = " - ".join(f"{value:,.2f}".translate(str.maketrans(",.", ".,")) for value in values)
    unit = salary.get("unidade")
    return f"{salary.get('moeda') or ''} {amounts}".strip() + (f" / {unit}" if unit else "")


def _iter_postings(node):
    if isinstance(node, list):
        for item in node:
            yield from _iter_postings(item)
    elif isinstance(node, dict):
        types = node.get("@type")
        types = types if isinstance(types, list) else [types]
        if any(str(item).rsplit("/", 1)[-1] == "JobPosting" for item in types):
            yield node
        else:
            for key in ("@graph", "mainEntity", "itemListElement", "item"):
                yield from _iter_postings(node.get(key))


def _first(value):
    return (value[0] if value else None) if isinstance(value, list) else value


def _text(value: object) -> str:
    """Text of a scalar or of a named schema.org node."""
    value = _first(value)
    if isinstance(value, dict):
        value = value.get("name")
    if not isinstance(value, (str, int, float)):
        return ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(value)))
    return " ".join(html.unescape(text).split())


def _base_salary(value: object) -> dict:
    value = _first(value)
    if isinstance(value, str) and re.search(_CURRENCY, value):
        return parse_salary(value)[1]
    if not isinstance(value, dict):
        number = _to_number(value)
        return _salary(number, None, "", "")
    amount = _first(value.get("value"))
    details = amount if isinstance(amount, dict) else value
    low = _to_number(details.get("minValue"))
    high = _to_number(details.get("maxValue"))
    if low is None and high is None:
        low = _to_number(_first(details.get("value")))
    unit = _plain(details.get("unitText") or value.get("unitText"))
    return _salary(low, high, _text(value.get("currency")), _UNITS.get(unit, ""))


def parse_job_postings(scripts, expected_title: str = "") -> dict:
    """Extract one JobPosting from the contents of JSON-LD scripts.

    Pages listing several vacancies only match by title; a wrong vacancy is
    worse than no data.
    """
    postings = []
    for script in scripts or []:
        try:
            postings.extend(_iter_postings(json.loads(str(script).strip(), strict=False)))
        except (ValueError, RecursionError):
            continue
    if len(postings) > 1:
        expected = _plain(expected_title)
        postings = [item for item in postings if expected and _plain(_text(item.get("title"))) == expected]
    if not postings:
        return {}

    posting = postings[0]
    place = _first(posting.get("jobLocation"))
    address = _first(place.get("address")) if isinstance(place, dict) else place
    if isinstance(address, dict):
        location = {
            "cidade": _text(address.get("addressLocality")),
            "regiao": _text(address.get("addressRegion")),
            "pais": _text(address.get("addressCountry")),
        }
    else:
        location = {"cidade": _text(address), "regiao": "", "pais": ""}
    result = {
        "cargo": _text(posting.get("title")),
        "empresa": _text(posting.get("hiringOrganization")),
        **location,
        "modalidade": "Remota" if "TELECOMMUTE" in str(posting.get("jobLocationType")).upper() else "",
        "vinculo_categoria": normalize_contract_type(posting.get("employmentType")),
        "salario": _base_salary(posting.get("baseSalary")),
        "publicada_em": _text(posting.get("datePosted")),
        "valida_ate": _text(posting.get("validThrough")),
        "descricao": _text(posting.get("description")),
    }
    return {key: value for key, value in result.items() if value}


def is_expired(valid_through: object, now: datetime | None = None) -> bool:
    """True only when a readable validity date has passed; dates last until the end of the day."""
    text = str(valid_through or "").strip()
    text = re.sub(r"[zZ]$", "+00:00", text)
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text) if "T" in text else text
    try:
        limit = datetime.fromisoformat(text)
    except ValueError:
        return False
    if limit.time() == clock_time.min:
        limit = datetime.combine(limit.date(), clock_time.max, tzinfo=limit.tzinfo)
    now = now or datetime.now(timezone.utc)
    return limit.astimezone(timezone.utc) < now.astimezone(timezone.utc)
