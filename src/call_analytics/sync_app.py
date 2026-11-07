from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, time, timedelta

from call_analytics.bootstrap import (
    MSK,
    Application,
    BackfillApplication,
    SyncApplication,
    build_backfill_application,
    build_sync_application,
)

LOGGER = logging.getLogger(__name__)


def next_run(now: datetime, scheduled: time) -> datetime:
    candidate = datetime.combine(now.date(), scheduled, tzinfo=now.tzinfo)
    return candidate if candidate > now else candidate + timedelta(days=1)


async def run_once(
    limit: int | None = None, application: Application | SyncApplication | None = None
) -> None:
    app = application or build_sync_application()
    await app.sync.run_once(
        datetime.now(MSK),
        limit=limit if limit is not None else app.settings.sync_batch_limit,
    )


async def run_backfill(
    limit: int = 250, application: Application | BackfillApplication | None = None
) -> None:
    app = application or build_backfill_application()
    result = await app.sync.backfill_audio(limit)
    LOGGER.info(
        "audio backfill found=%s archived=%s skipped=%s failed=%s",
        result.found,
        result.archived,
        result.skipped,
        result.failed,
    )


async def run_scheduler(
    application: Application | SyncApplication | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(MSK),
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    app = application or build_sync_application()
    if not app.settings.sync_enabled:
        LOGGER.info("Grandstream scheduler is disabled")
        await asyncio.Event().wait()
    if app.settings.sync_run_on_start:
        await app.sync.run_once(clock(), limit=app.settings.sync_batch_limit)
    while True:
        now = clock()
        await sleep((next_run(now, app.settings.sync_time) - now).total_seconds())
        await app.sync.run_once(clock(), limit=app.settings.sync_batch_limit)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grandstream-sync")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--backfill-audio", action="store_true")
    parser.add_argument("--limit", type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=os.getenv("VOICE_LOG_LEVEL", "INFO"))
    args = _parser().parse_args(argv)
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")
    if args.backfill_audio:
        asyncio.run(run_backfill(limit=args.limit or 250))
    elif args.once:
        asyncio.run(run_once(limit=args.limit))
    else:
        asyncio.run(run_scheduler())


if __name__ == "__main__":
    main()


__all__ = ["main", "next_run", "run_backfill", "run_once", "run_scheduler"]
