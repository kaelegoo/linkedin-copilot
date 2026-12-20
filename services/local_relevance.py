"""Job relevance rules used when the AI cannot answer.

The verdict is deliberately conservative: a title that fits more than one area, or none,
stays undecided, because an approval leads to an automatic application.
"""

from __future__ import annotations

import re
import unicodedata


# Patterns are matched on accent-free, lower-case text.
AREAS = {
    "infraestrutura e suporte de TI": (
        r"infraestrutura", r"infra", r"redes?(?! socia)", r"network", r"cloud", r"nuvem", r"devops", r"sre",
        r"site reliability", r"confiabilidade", r"sysadmin", r"system administrator",
        r"administrador(?:a|\(a\))? de (?:sistemas|redes|servidores)", r"servidores", r"linux", r"windows server",
        r"data ?center", r"datacenter", r"middleware", r"virtualizacao", r"telecom\w*",
        r"dba", r"banco de dados", r"database", r"noc", r"help ?desk", r"service ?desk",
        r"(?:analista|tecnic[oa]|especialista|assistente|auxiliar|encarregad[oa]|coordenador[a]?|supervisor[a]?) (?:de |em )?suporte",
        r"suporte (?:tecnico|de ti|em ti|ao usuario|n[123])", r"(?:micro)?informatica", r"ti", r"t\.i",
        r"tecnologia da informacao", r"operacoes de ti",
        r"siem", r"soc", r"c[iy]berseguranca", r"cybersecurity", r"seguranca da informacao",
    ),
    "desenvolvimento de software": (
        r"desenvolvedor[a]?", r"developer", r"programador[a]?", r"software", r"full ?stack", r"front ?end",
        r"back ?end", r"mobile", r"analista de sistemas", r"java", r"python", r"php", r"\.net", r"react",
        r"qa", r"testes", r"requisitos",
    ),
    "dados": (
        r"(?:analista|engenheir[oa]|cientista|arquitet[oa]|analise|engenharia|ciencia) de dados",
        r"data (?:analyst|engineer|scientist)", r"analytics", r"power bi", r"business intelligence", r"bi", r"machine learning",
    ),
    "sistemas ERP": (r"erp", r"sap", r"protheus", r"totvs", r"salesforce"),
    "comercial": (
        r"comercial", r"vendas?", r"vendedor[a]?", r"negocios", r"sales", r"account", r"pre-?vendas", r"investimentos",
    ),
    "marketing": (r"marketing", r"redes sociais", r"social media", r"conteudo", r"design(?:er)?", r"seo"),
    "recursos humanos": (r"recursos humanos", r"rh", r"departamento pessoal", r"recrutament\w+", r"recrutador[a]?"),
    "financeiro": (r"financeir[oa]", r"contabil\w*", r"contador[a]?", r"fiscal", r"faturamento", r"controladoria", r"tesouraria"),
    "juridico": (r"juridic[oa]", r"advogad[oa]"),
    "administrativo e logistica": (
        r"administrativ[oa]", r"facilities", r"logistica", r"almoxarif\w+", r"compras", r"estoque", r"estacionamentos?",
        r"recepcionista", r"secretari[oa]",
    ),
    "saude": (r"enfermeir[oa]", r"enfermagem", r"medic[oa]", r"farmaceutic[oa]", r"hospitalar", r"fisioterapeuta"),
    "engenharia, obras e manutencao": (
        r"civil", r"predial", r"obras?", r"eletric[ao]", r"eletricista", r"mecanic[ao]", r"rodoviari[ao]", r"saneamento",
        r"hidraulic[ao]", r"manutencao", r"pcm", r"construcao", r"engenharia eletrica", r"seguranca do trabalho",
        r"seg\.? ?trabalho", r"edificacoes", r"ferroviari[ao]", r"urban[ao]",
    ),
}

IT_AREAS = frozenset((
    "infraestrutura e suporte de TI", "desenvolvimento de software", "dados", "sistemas ERP",
))
# Targets such as "Analista de TI" cover every IT area, not only infrastructure.
_GENERIC_IT = re.compile(r"(?<!\w)(?:ti|t\.i|tecnologia da informacao|informatica|tecnologia)(?!\w)")

# Words describing level, place or contract; they never define the professional area.
_GENERIC = frozenset(
    "a ao as o os de da do das dos e em com para por the of and in analista assistente auxiliar tecnico tecnica "
    "especialista coordenador coordenadora gerente supervisor supervisora consultor consultora engenheiro engenheira "
    "encarregado encarregada gestor gestora lider estagiario estagio trainee junior jr pleno pl senior sr i ii iii iv "
    "n1 n2 n3 remoto remota hibrido presencial home office vaga analyst engineer specialist manager lead".split()
)


def _plain(text: object) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"\bwith verification\b", " ", value.lower()).split())


def _areas(text: str) -> set[str]:
    return {
        area for area, patterns in AREAS.items()
        if any(re.search(rf"(?<!\w){pattern}(?!\w)", text) for pattern in patterns)
    }


def _target_areas(target: str) -> set[str]:
    return _areas(target) | (IT_AREAS if _GENERIC_IT.search(target) else set())


def _core_words(text: str) -> set[str]:
    return {word for word in re.findall(r"\w+", text) if word not in _GENERIC}


def assess(job_title: str, target_keywords: str) -> tuple[bool | None, str]:
    """Return (verdict, reason); None means the title alone does not settle the question."""
    title = _plain(job_title)
    targets = [_plain(part) for part in re.split(r"[,;|\n]", target_keywords or "") if part.strip()]
    if not title or not targets:
        return None, "cargo ou alvo ausente"

    # "Suporte ERP | Modulo RH" is an IT job: the module only names what the system handles.
    title_areas = _areas(re.sub(r"\bmodulos?\b.*", " ", title))
    target_areas = set().union(*(_target_areas(target) for target in targets))
    shared = title_areas & target_areas
    other_areas = title_areas - target_areas
    if shared & IT_AREAS:
        other_areas -= IT_AREAS  # Support plus ERP, or cloud plus data, is still IT.

    if shared and not other_areas:
        return True, f"cargo e alvo sao da mesma area ({', '.join(sorted(shared))})"
    if shared:
        return None, f"cargo mistura a area do alvo com outra ({', '.join(sorted(other_areas))})"
    if title_areas and target_areas:
        return False, f"cargo e de outra area ({', '.join(sorted(title_areas))})"

    # Areas not listed above: require every meaningful word of one target in the title.
    title_words = set(re.findall(r"\w+", title))
    if not title_areas and any(core and core <= title_words for core in map(_core_words, targets)):
        return True, "cargo contem todos os termos principais do alvo"
    return None, "titulo insuficiente para definir a area"
