"""Trusted local CLI discovery only. No public routes or authorization shortcuts."""
import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from uuid import uuid4

from app.modules.knowledge.reranker import model_designations
from .models import Dataset, DocumentBinding, load_bindings
from .runner import file_sha256

OILON_KEY = "oilon-kp-250-280-t-manual"

class DiscoveryError(ValueError):
    """Only deliberate, non-secret operator guidance may be printed verbatim."""


def choose_one(items: list, label: str, describe, choose: bool, hint: str = "--workspace-name / --owner-email"):
    if len(items) == 1:
        return items[0]
    options = "\n".join(f"  {index}. {describe(item)}" for index, item in enumerate(items, 1))
    if not choose:
        raise DiscoveryError(f"Неоднозначный выбор: {label}.\n{options}\nУточните {hint} или повторите с --choose для выбора по номеру.")
    print(f"Выберите {label}:\n{options}")
    try:
        index = int(input("Номер (0 — отмена): "))
    except (ValueError, EOFError):
        raise DiscoveryError("Выбор отменён; нужен номер из показанного списка.") from None
    if index < 1 or index > len(items):
        raise DiscoveryError("Выбор отменён; номер вне списка.")
    return items[index - 1]


async def discover_base(db, service, args) -> tuple[dict, str, str]:
    workspaces_query = {}
    if args.workspace_name:
        workspaces_query["name"] = args.workspace_name
    if args.owner_email:
        user = await db.users.find_one({"email": args.owner_email.strip().lower()}, {"_id": 1})
        if user is None:
            raise DiscoveryError("Владелец с указанным --owner-email не найден.")
        workspaces_query["owner_id"] = user["_id"]
    query = {"name": args.knowledge_name, "state": "active"}
    if workspaces_query:
        workspaces = await db.workspaces.find(workspaces_query, {"_id": 1}).limit(1000).to_list()
        if len(workspaces) == 1000:
            raise DiscoveryError("Слишком много workspace; уточните --workspace-name и --owner-email.")
        query["workspace_id"] = {"$in": [item["_id"] for item in workspaces]}
    bases = await db.knowledge_bases.find(query, {"_id": 1, "workspace_id": 1, "name": 1}).limit(51).to_list()
    if not bases:
        raise DiscoveryError("База знаний не найдена. Проверьте точное название --knowledge-name и фильтры workspace/владельца.")
    if len(bases) > 50:
        raise DiscoveryError("Слишком много одноимённых баз; уточните --workspace-name и --owner-email.")
    candidates = []
    for base in bases:
        workspace = await db.workspaces.find_one({"_id": base["workspace_id"]}, {"_id": 1, "owner_id": 1, "name": 1})
        if workspace is None or await db.users.find_one({"_id": workspace["owner_id"]}, {"_id": 1}) is None:
            raise DiscoveryError("База ссылается на отсутствующий workspace или пользователя; проверьте целостность данных.")
        candidates.append((base, workspace))
    candidates.sort(key=lambda item: (item[1]["name"], item[0]["_id"]))
    base, workspace = choose_one(candidates, "базу знаний", lambda item: f'{item[0]["name"]} / workspace: {item[1]["name"]}', args.choose)
    owner = workspace["owner_id"]
    await service.require_base(workspace["_id"], owner, base["_id"])
    return base, workspace["_id"], owner


def is_oilon_manual(path: Path, max_bytes: int) -> bool:
    # Conservative content identity, not fuzzy filename matching or gold answer matching.
    from pypdf import PdfReader
    if path.stat().st_size > max_bytes:
        return False
    with path.open("rb") as stream:
        reader = PdfReader(stream)
        if reader.is_encrypted:
            return False
        pages = []
        for page in reader.pages[:8]:
            text = page.extract_text() or ""
            if len(text) > 200000:
                return False
            pages.append(text)
    title = "\n".join(pages[:2])
    return (bool(re.search(r"\boilon\b", "\n".join(pages), re.I))
        and {"KP-250T", "KP-280T"}.issubset(model_designations(title))
        and bool(re.search(r"инструкц|manual|instructions?|käyttö", title, re.I)))


async def auto_bindings(service, workspace: str, owner: str, knowledge: str, dataset: Dataset, args) -> tuple[dict, Path]:
    expected = {case.expected_document_id for case in dataset.cases if case.expected_document_id}
    if expected != {OILON_KEY}:
        raise DiscoveryError("Автосопоставление поддерживает только текущий Oilon dataset. Для другого набора передайте --document-map.")
    await service.require_base(workspace, owner, knowledge)
    dataset_key = hashlib.sha256(dataset.model_dump_json().encode()).hexdigest()[:16]
    cache = args.reports_dir / ".document-bindings" / f"{hashlib.sha256(knowledge.encode()).hexdigest()[:32]}-{dataset_key}.json"
    if cache.exists() and not (args.choose or args.document_name or args.document_sha256):
        try:
            return load_bindings(cache), cache
        except (ValueError, OSError):
            raise DiscoveryError("Сохранённая привязка PDF повреждена; повторите с --choose для нового явного выбора.") from None
    indexed = await service.repository.searchable_documents(workspace, knowledge)
    candidates = []
    for row in indexed:
        document = await service.repository.get_document(workspace, knowledge, row["_id"])
        if document is None or document.get("extension") != ".pdf" or document.get("status") != "indexed":
            continue
        if args.document_name and document["filename"] != args.document_name:
            continue
        path = service.storage.path(workspace, knowledge, document["_id"], ".pdf")
        try:
            digest = await asyncio.to_thread(file_sha256, path)
            if args.document_sha256 and digest != args.document_sha256:
                continue
        except (OSError, ValueError):
            raise DiscoveryError("Не удалось прочитать исходный PDF. Проверьте storage mount; автоматического fallback нет.") from None
        explicit = bool(args.document_name or args.document_sha256)
        try:
            matched = explicit or await asyncio.to_thread(is_oilon_manual, path, service.settings.max_upload_bytes)
        except Exception:
            print(f"Не удалось распознать PDF: {document['filename']}; доступен явный выбор через --document-name.", file=sys.stderr)
            matched = False  # Unparseable PDF is never an automatic match; manual selection stays explicit.
        candidates.append((document, digest, matched))
    if not candidates:
        raise DiscoveryError("Нет подходящих индексированных PDF. Проверьте завершение индексации и точные --document-name / --document-sha256.")
    matches = [item for item in candidates if item[2]]
    if not matches and not args.choose:
        names = "\n".join(f'  {doc["filename"]} (SHA-256: {digest})' for doc, digest, _ in candidates)
        raise DiscoveryError("Инструкция Oilon KP-250 T / KP-280 T не определена по содержимому.\n" + names +
            "\nПовторите с --choose для однократного выбора или укажите точный --document-name и при необходимости --document-sha256.")
    available = sorted(matches or candidates, key=lambda item: (item[0]["filename"], item[1], item[0]["_id"]))
    signatures = [(item[0]["filename"], item[1]) for item in available]
    if len(set(signatures)) != len(signatures):
        raise DiscoveryError("Найдены дубликаты PDF с одинаковыми именами и SHA-256. Удалите лишний дубликат через UI или загрузите нужный файл с другим именем; случайный выбор запрещён.")
    chosen = choose_one(available, "PDF инструкцию (при совпадении имён уточните --document-sha256)",
        lambda item: f'{item[0]["filename"]} (SHA-256: {item[1]})', args.choose, hint="--document-name / --document-sha256")
    return {OILON_KEY: DocumentBinding(filename=chosen[0]["filename"], sha256=chosen[1])}, cache


def save_bindings(path: Path, bindings: dict[str, DocumentBinding]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    value = json.dumps({key: binding.model_dump() for key, binding in bindings.items()}, ensure_ascii=False, indent=2) + "\n"
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            stream.write(value)
        os.replace(temporary, path)  # Only the explicit local selection cache; never evaluation reports.
    finally:
        temporary.unlink(missing_ok=True)
