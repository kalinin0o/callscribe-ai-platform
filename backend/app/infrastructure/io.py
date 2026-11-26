import asyncio


async def run_io(function, *args):
    # Threads cannot be cancelled: finish and close handles before compensating cleanup.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except Exception:
            pass
        raise
