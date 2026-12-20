"""Private, structured per-run and per-vacancy diagnostic reports."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections import Counter
from pathlib import Path

import config
from utils.privacy import sanitize_text, sanitize_url


class JobReportStore:
    """Write one JSON report per vacancy and update it as the bot processes it."""

    def __init__(self, search: dict | None = None):
        config.ensure_runtime_dirs()
        self.run_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self.run_dir = config.JOB_REPORTS_DIR / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir = self.run_dir / "vagas"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            self.run_dir.chmod(0o700)
            self.jobs_dir.chmod(0o700)
        self.records: dict[str, dict] = {}
        self.paths: dict[str, Path] = {}
        self.report_ids_by_job_id: dict[str, str] = {}
        self.search = self._sanitize(search or {})
        self._write_run()

    def _sanitize(self, value, key: str = ""):
        if isinstance(value, dict):
            return {str(k): self._sanitize(v, str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._sanitize(item, key) for item in value]
        if value is None or isinstance(value, (int, float, bool)):
            return value
        if key == "job_id":
            return str(value)
        if key in {"url", "job_url", "endpoint"}:
            return sanitize_url(str(value))
        return sanitize_text(value, 6000)

    def _write_json(self, path: Path, value: dict):
        """Antivirus and indexers lock files briefly on Windows; a report must never drop a vacancy."""
        temporary = path.with_suffix(path.suffix + ".tmp")
        content = json.dumps(value, ensure_ascii=False, indent=2)
        for attempt in range(6):
            try:
                temporary.write_text(content, encoding="utf-8")
                temporary.replace(path)
                break
            except PermissionError as error:
                if attempt == 5:
                    # The record stays in memory and is written again on its next update.
                    logging.warning("Relatório %s não gravado agora: %s", path.name, sanitize_text(error))
                    return
                time.sleep(0.05 * 2 ** attempt)
        if os.name != "nt":
            path.chmod(0o600)

    def _write_run(self):
        self._write_json(
            self.run_dir / "relatorio_execucao.json",
            {
                "id_execucao": self.run_id,
                "iniciada_em": self.started_at,
                "busca": self.search,
                "relatorios_vagas": "vagas/",
            },
        )

    def finish_run(self, status: str = "concluida"):
        unfinished_statuses = {
            "pendente", "aprovada_para_processamento", "em_candidatura", "em_candidatura_externa",
        }
        for report_id, record in list(self.records.items()):
            current_status = record.get("status", "pendente")
            if current_status in unfinished_statuses:
                reason = (
                    "Execucao interrompida antes da conclusao desta vaga."
                    if status == "interrompida"
                    else "Execucao terminou antes de registrar o resultado desta vaga."
                )
                self.update_job(
                    report_id,
                    status="interrompida" if status == "interrompida" else "nao_concluida",
                    motivo=reason,
                    finalizada_em=time.strftime("%Y-%m-%d %H:%M:%S"),
                )
        self._write_json(
            self.run_dir / "relatorio_execucao.json",
            {
                "id_execucao": self.run_id,
                "iniciada_em": self.started_at,
                "finalizada_em": time.strftime("%Y-%m-%d %H:%M:%S"),
                "status": status,
                "busca": self.search,
                "total_vagas_lidas": len(self.records),
                "contagem_por_status": dict(Counter(record.get("status", "pendente") for record in self.records.values())),
                "relatorios_vagas": "vagas/",
            },
        )

    def configure_search(self, **search):
        self.search.update(self._sanitize(search))
        self._write_run()

    def start_job(self, details: dict) -> str:
        job_id = str(details.get("job_id") or "sem_id")
        if job_id != "sem_id" and job_id in self.report_ids_by_job_id:
            existing_id = self.report_ids_by_job_id[job_id]
            self.add_event(existing_id, "vaga_revista", "A vaga apareceu novamente em outro fluxo da mesma busca.")
            return existing_id
        sequence = len(self.records) + 1
        safe_title = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(details.get("title") or "vaga"))[:48].strip("_")
        report_id = f"{sequence:04d}_{job_id}_{safe_title or 'vaga'}"
        record = {
            "id_relatorio": report_id,
            "lida_em": time.strftime("%Y-%m-%d %H:%M:%S"),
            "vaga": self._sanitize(details),
            "avaliacao_relevancia": {"resultado": "pendente", "motivo": ""},
            "perguntas_respostas": [],
            "interacoes_ia": [],
            "eventos": [],
        }
        self.records[report_id] = record
        if job_id != "sem_id":
            self.report_ids_by_job_id[job_id] = report_id
        path = self.jobs_dir / f"{report_id}.json"
        self.paths[report_id] = path
        self._flush(report_id)
        return report_id

    def update_job(self, report_id: str | None, **fields):
        if not report_id or report_id not in self.records:
            return
        safe_fields = self._sanitize(fields)
        record = self.records[report_id]
        for key, value in safe_fields.items():
            if isinstance(value, dict) and isinstance(record.get(key), dict):
                record[key].update(value)
            else:
                record[key] = value
        self._flush(report_id)

    def add_event(self, report_id: str | None, event: str, detail: str = ""):
        if not report_id or report_id not in self.records:
            return
        self.records[report_id]["eventos"].append(
            self._sanitize({"em": time.strftime("%Y-%m-%d %H:%M:%S"), "evento": event, "detalhe": detail})
        )
        self._flush(report_id)

    def add_ai_interaction(self, report_id: str | None, interaction: dict):
        if not report_id or report_id not in self.records:
            return
        self.records[report_id]["interacoes_ia"].append(self._sanitize(interaction))
        self._flush(report_id)

    def add_question_answer(self, report_id: str | None, item: dict):
        if not report_id or report_id not in self.records:
            return
        self.records[report_id]["perguntas_respostas"].append(self._sanitize(item))
        self._flush(report_id)

    def _flush(self, report_id: str):
        self._write_json(self.paths[report_id], self.records[report_id])

