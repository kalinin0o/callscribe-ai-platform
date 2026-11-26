"""Idempotent bounded reconciliation; no inference and no automatic requeue."""
from datetime import timedelta
import logging
from app.infrastructure.storage import FileStorage
from app.infrastructure.io import run_io
from app.modules.workspaces.service import utc_now
from app.modules.workspaces.repository import WorkspaceRepository

async def reconcile(database, settings):
    from app.modules.analyses.repository import AnalysisRepository
    repository = AnalysisRepository(database)
    async for job in database.analyses.find({"pending_result": {"$exists": True}}).limit(100):
        await repository.persist_pending(job)
    cutoff = utc_now() - timedelta(seconds=settings.analysis_recovery_grace_seconds)
    # The stale-age predicate is part of the atomic transition; ready files are never purged.
    await database.files.update_many({"status": "importing", "created_at": {"$lt": cutoff}},
        {"$set": {"status": "failed_import", "recovery_at": utc_now()}})
    storage = FileStorage(settings.storage_root)
    async for file in database.files.find({"status": "failed_import"}).sort("recovery_at", 1).limit(100):
        await database.utterances.delete_many({"file_id": file["_id"]})
        await database.dialogues.delete_many({"file_id": file["_id"]})
        try:
            await run_io(storage.remove, file["workspace_id"], file["_id"])
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Import recovery filesystem failure (%s)", type(exc).__name__)
            continue
        await database.workspaces.update_one({"_id": file["workspace_id"]},
            {"$pull": {"file_ids": file["_id"]}, "$unset": {f"file_reservations.{file['_id']}": ""}})
        await database.files.update_one({"_id": file["_id"], "status": "failed_import"}, {"$set": {"recovery_at": utc_now()}})
        # Retain a tombstone to clean any delayed writes by a fenced importer next pass.
    async for file in database.files.find({"active_analysis_ids.0": {"$exists": True}}).sort("recovery_checked_at", 1).limit(100):
        await database.files.update_one({"_id": file["_id"]}, {"$set": {"recovery_checked_at": utc_now()}})
        for identifier in file["active_analysis_ids"]:
            job = await database.analyses.find_one({"_id": identifier})
            if job is None:
                # A fresh reserve-before-insert window must not be mistaken for a crash.
                observation = f"orphan_seen.{identifier}"
                seen = file.get("orphan_seen", {}).get(identifier)
                if seen is None:
                    await database.files.update_one({"_id": file["_id"]}, {"$set": {observation: utc_now()}})
                    continue
                if seen >= cutoff:
                    continue
                if await database.analyses.find_one({"_id": identifier}) is not None:
                    continue
            else:
                # Terminal jobs are released exclusively by the fenced cleanup protocol.
                continue
            await database.files.update_one({"_id": file["_id"]},
                {"$pull": {"active_analysis_ids": identifier}, "$unset": {f"orphan_seen.{identifier}": ""}})
    async for workspace in database.workspaces.find({"file_ids.0": {"$exists": True}}).sort("file_recovery_checked_at", 1).limit(100):
        await database.workspaces.update_one({"_id": workspace["_id"]}, {"$set": {"file_recovery_checked_at": utc_now()}})
        for identifier in workspace.get("file_ids", []):
            if await database.files.find_one({"_id": identifier}) is not None:
                continue
            since = workspace.get("file_reservations", {}).get(identifier)
            if since is None:
                await database.workspaces.update_one({"_id": workspace["_id"], f"file_reservations.{identifier}": {"$exists": False}},
                    {"$set": {f"file_reservations.{identifier}": utc_now()}})
            elif since < cutoff:
                await WorkspaceRepository(database).release_file(workspace["_id"], workspace["owner_id"], identifier)
