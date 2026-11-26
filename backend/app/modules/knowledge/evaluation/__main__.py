"""python -m app.modules.knowledge.evaluation --help"""
import argparse
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
import sys

from pymongo import AsyncMongoClient
from app.config import Settings
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.service import KnowledgeService
from app.modules.knowledge.storage import KnowledgeStorage
from app.modules.workspaces.repository import WorkspaceRepository
from .models import DEFAULT_DATASET, load_bindings, load_dataset
from .runner import evaluate, resolve_documents
from .auto import DiscoveryError, discover_base, auto_bindings, save_bindings


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Read-only RAG evals; local trusted operator, existing owner scoping.")
    result.add_argument("--mode", choices=["retrieval-only", "rag"], default="retrieval-only",
        help="rag explicitly enables local Ollama generation; never cloud APIs")
    result.add_argument("--auto", action="store_true", help="Discover workspace/owner and Oilon PDF; trusted local CLI only")
    result.add_argument("--knowledge-name")
    result.add_argument("--workspace-name")
    result.add_argument("--owner-email")
    result.add_argument("--choose", action="store_true", help="Interactively select ambiguous base/PDF; persist PDF SHA-256")
    result.add_argument("--document-name", help="Exact PDF filename for one-time selection")
    result.add_argument("--document-sha256", help="Exact PDF SHA-256 for one-time selection")
    result.add_argument("--reports-dir", type=Path, default=Path("evaluation_reports"))
    result.add_argument("--workspace-id")
    result.add_argument("--knowledge-id")
    result.add_argument("--owner-id", help="Existing owner ID; not an HTTP authorization bypass")
    result.add_argument("--document-map", type=Path)
    result.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    result.add_argument("--output", type=Path, default=None)
    return result


async def run(args) -> dict:
    settings = Settings()
    dataset = load_dataset(args.dataset)
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value(), tz_aware=True,
                                serverSelectionTimeoutMS=settings.mongodb_timeout_ms) as client:
        db = client[settings.mongodb_database]
        service = KnowledgeService(KnowledgeRepository(db), WorkspaceRepository(db),
            KnowledgeStorage(settings.knowledge_storage_root), settings)
        cache = None
        if args.auto:
            base, workspace, owner = await discover_base(db, service, args)
            knowledge = base["_id"]
        else:
            workspace, owner, knowledge = args.workspace_id, args.owner_id, args.knowledge_id
            base = await service.require_base(workspace, owner, knowledge)
        if args.document_map:
            bindings = load_bindings(args.document_map)
        else:
            bindings, cache = await auto_bindings(service, workspace, owner, knowledge, dataset, args)
        try:
            identities, documents = await resolve_documents(service, workspace, owner, knowledge, bindings, dataset)
        except ValueError:
            if args.auto:
                raise DiscoveryError("Привязка PDF не соответствует единственному индексированному оригиналу. Проверьте индексацию и повторите с --choose или точными --document-name / --document-sha256. SHA-256 не подменён автоматически.") from None
            raise
        if cache is not None:
            save_bindings(cache, bindings)
        report = await evaluate(service, settings, dataset, workspace, owner, knowledge, identities, mode=args.mode)
        report["knowledge_base"] = base["name"]
        report["documents"] = documents
        report["dataset_sha256"] = hashlib.sha256(args.dataset.read_bytes()).hexdigest()
        return report



def print_summary(report: dict, output: Path) -> None:
    metrics = report["metrics"]
    mode = report.get("mode", "retrieval-only")
    def number(value):
        return "N/A" if value is None else f"{value:.4f}"
    print("RAG Evaluation")
    print(f"Knowledge Base: {report.get('knowledge_base', '(explicit selection)')}")
    print(f"Mode: {mode}")
    print(f"Questions: {metrics['questions']}")
    print(f"Reviewed retrieval questions: {metrics.get('retrieval_labeled_questions', 0)}")
    print(f"Hit@5: {number(metrics.get('hit_at_5'))}")
    print(f"MRR@5: {number(metrics.get('mrr_at_5'))}")
    print(f"Errors: {metrics['errors']}")
    print(f"Report: {output}")
    for row in report.get("results", []):
        if row.get("error"):
            status = "ERROR"
        elif mode == "retrieval-only":
            status = ("PASS" if row["retrieval"]["hit_at_5"] else "FAIL") if row["retrieval"]["eligible"] else "NOT_REVIEWED"
        else:
            score = row.get("answer_evaluation") or {}
            status = ("PASS" if score.get("passed") else "FAIL") if score.get("reviewed") else "NOT_REVIEWED"
        label = "retrieval only; LLM answer not evaluated" if mode == "retrieval-only" else "RAG deterministic checks; not factual verification"
        print(f"{row['id']}: {status} [{label}]")


def main(argv=None) -> int:
    command = parser()
    args = command.parse_args(argv)
    if args.auto:
        if not args.knowledge_name or not args.knowledge_name.strip():
            command.error("--auto требует --knowledge-name")
        if args.workspace_id or args.knowledge_id or args.owner_id:
            command.error("Для --auto используйте --workspace-name / --owner-email / --choose вместо ID")
    elif not all((args.workspace_id, args.knowledge_id, args.owner_id, args.document_map)):
        command.error("Укажите --auto --knowledge-name или все --workspace-id --knowledge-id --owner-id --document-map")
    if not args.auto and any((args.choose, args.document_name, args.document_sha256, args.workspace_name, args.owner_email)):
        command.error("Параметры автоматического выбора требуют --auto")
    if args.document_sha256:
        import re
        if not re.fullmatch(r"[0-9a-f]{64}", args.document_sha256):
            command.error("--document-sha256: требуется SHA-256 из 64 строчных hex-символов")
    # Quiet third party logs; reports contain only explicitly allowlisted fields.
    logging.basicConfig(level=logging.ERROR)
    try:
        output = args.output or args.reports_dir / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
        if output.exists():
            raise DiscoveryError("Отчёт уже существует; выберите другой --output. Файл не перезаписан, evaluation не запускался.")
        report = asyncio.run(run(args))
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        print_summary(report, output)
        return 1 if report["metrics"]["errors"] else 0
    except DiscoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception:
        print("Evaluation failed: check document mapping, owner scope, configuration and local services. No automatic retries.", file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
