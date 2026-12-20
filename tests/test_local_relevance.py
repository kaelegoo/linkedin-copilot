import unittest
from unittest.mock import Mock, patch

import requests

import config
from pages.application_modal import ApplicationModal
from services.ai_service import AIService
from services.local_relevance import assess

TARGET = "Analista de infraestrutura"


class LocalRelevanceTests(unittest.TestCase):
    def check(self, expected, titles, target=TARGET):
        for title in titles:
            with self.subTest(title=title):
                self.assertIs(assess(title, target)[0], expected)

    def test_same_area(self):
        self.check(True, (
            "ADMINISTRADOR DE SISTEMAS INFRAESTRUTURA DE CLOUD PLENO", "Analista de Infraestrutura Pl | Goiânia/GO",
            "Especialista de Redes e Cybersegurança", "Analista de Infraestrutura Middleware Pleno",
            "DevOps Engineer (Data Services & Linux) - Remote - Latin America", "Coordenador de TI",
            "Engenheiro de confiabilidade Database", "Técnico de Informática", "Técnico Microinformática II",
            "Técnico de Suporte N1 with verification", "Encarregado de Suporte Técnico", "SUPERVISOR DE INFRAESTRUTURA",
        ))

    def test_other_area(self):
        self.check(False, (
            "Analista Administrativo Pleno - Facilities", "Gestor Comercial", "Executivo (a) de Negócios",
            "Desenvolvedor Java Pleno", "Analista de PCM", "Supervisor de Segurança do Trabalho",
            "Analista de Redes Sociais", "Gestor de Estacionamentos", "Analista de sistemas sênior",
            "Analista de Distribuição Sênior - Analise de Dados da Operação",
        ))

    def test_ambiguous_titles_stay_undecided(self):
        self.check(None, (
            "Analista de Infraestrutura Predial", "Vendedor de soluções cloud", "Assistente técnico",
            "Especialista de Processos", "Técnico de manutenção e suporte técnico - Relógio de ponto", "",
        ))

    def test_generic_it_target_covers_all_it_areas(self):
        self.check(True, (
            "ANALISTA DE SUPORTE – ERP PROTHEUS | MÓDULO RH", "Analista de Business Intelligence (BI) Goiânia (Go)",
            "Consultor SAP PP QM", "ANALISTA PROJETOS T.I. PLENO I GOIÂNIA/GO", "ANALISTA DE DADOS & ANALYTICS",
            "Analista de testes (QA) - Júnior/Pleno", "Desenvolvedor Java",
        ), "Analista de TI")
        self.check(False, ("Analista de PCM", "Gestor Comercial"), "Analista de TI")
        self.check(None, ("Vendedor de software ERP", "Analista de RH - sistemas SAP"), "Analista de TI")
        self.check(True, ("ANALISTA DE SUPORTE – ERP PROTHEUS | MÓDULO RH",))

    def test_other_targets(self):
        self.check(True, ("Pessoa Desenvolvedora Python",), "Desenvolvedor, Programador Python")
        self.check(True, ("Professor de Matemática - Ensino Médio",), "Professor de matemática")
        self.check(None, ("Professor de História",), "Professor de matemática")
        self.check(False, ("Analista de Infraestrutura",), "Analista financeiro")


class OfflineAITests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(AIService._offline_until, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service = AIService(enabled=True, base_url="http://127.0.0.1:1/v1", excluded_role_terms=[])

    @patch("services.ai_service.requests.post", side_effect=requests.ConnectTimeout("timed out"))
    def test_connection_failure_uses_local_rules_and_stops_insisting(self, post):
        self.assertIs(self.service.assess_job_relevance("Analista de Infraestrutura", TARGET), True)
        self.assertIs(self.service.assess_job_relevance("Gestor Comercial", TARGET), False)
        self.assertIsNone(AIService(enabled=True, base_url="http://127.0.0.1:1/v1").assess_job_relevance("Assistente técnico", TARGET))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.service.last_relevance_debug["origem"], "analise local")

    @patch("services.ai_service.requests.post", side_effect=requests.ConnectTimeout("timed out"))
    def test_ai_is_tried_again_after_the_wait(self, post):
        self.service.assess_job_relevance("Analista de Infraestrutura", TARGET)
        AIService._offline_until[self.service.base_url] = 0
        self.service.assess_job_relevance("Analista de Infraestrutura", TARGET)
        self.assertEqual(post.call_count, 2)

    @patch("services.ai_service.requests.post")
    def test_explicit_uncertain_verdict_is_respected(self, post):
        post.return_value.json.return_value = {"choices": [{"message": {"content": "INCERTO"}}]}
        self.assertIsNone(self.service.assess_job_relevance("Analista de Infraestrutura", TARGET))
        post.return_value.json.return_value = {"choices": [{"message": {"content": "<think> Vou"}}]}
        self.assertIs(self.service.assess_job_relevance("Analista de Infraestrutura", TARGET), True)

    def test_form_uses_profile_fact_but_never_invents_when_offline(self):
        modal = ApplicationModal.__new__(ApplicationModal)
        modal.answers, modal.status_queue = {}, Mock()
        modal.ai_service = Mock()
        modal.ai_service.answer_question.return_value = ""
        with patch.object(config, "AI_ENABLED", True), patch.object(
            config, "AI_PROFILE_CONTEXT", "ingles avancado, conversacao basica"
        ):
            self.assertEqual(modal._ask_ai("Qual seu nível de inglês?", []), "avançado, com conversação básica.")
            self.assertEqual(modal._ask_ai("Qual sua pretensão salarial?", []), "")


if __name__ == "__main__":
    unittest.main()
