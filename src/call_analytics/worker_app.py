from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from datetime import datetime, timedelta
from typing import Protocol

from call_analytics.bootstrap import MSK, build_worker_application
from domain import JobStatus

LOGGER = logging.getLogger(__name__)


class _IterationWorker(Protocol):
    @property
    def report_batch_size(self) -> int: ...

    async def step_pipelined(self) -> bool: ...

    async def run_once(self) -> bool: ...

    async def wait_active_reports(self, timeout: float) -> None: ...


async def run_worker_iteration(worker: _IterationWorker, idle_sleep: float) -> None:
    try:
        if worker.report_batch_size > 1:
            processed = await worker.step_pipelined()
        else:
            processed = await worker.run_once()
        if not processed:
            if worker.report_batch_size > 1:
                await worker.wait_active_reports(timeout=idle_sleep)
            else:
                await asyncio.sleep(idle_sleep)
    except asyncio.CancelledError:
        raise
    except Exception:
        LOGGER.exception("processing worker iteration failed")
        await asyncio.sleep(idle_sleep)


async def run_worker() -> None:
    logging.basicConfig(level=os.getenv("VOICE_LOG_LEVEL", "INFO"))
    idle_sleep = float(os.getenv("VOICE_WORKER_IDLE_SLEEP_SECONDS", "1"))
    app = build_worker_application()
    active_jobs = [
        *await app.jobs.list_by_status(JobStatus.PENDING),
        *await app.jobs.list_by_status(JobStatus.RUNNING),
    ]
    cleared = await app.recording_workspace.clear_stale(
        datetime.now(MSK) - timedelta(hours=24),
        protected=tuple(job.recording_id for job in active_jobs),
    )
    recovered = await app.worker.recover_interrupted_jobs()
    if recovered:
        LOGGER.warning("recovered %s interrupted jobs", recovered)
    if cleared:
        LOGGER.warning("cleared %s stale recording workspaces", cleared)
    watchdog_interval = float(os.getenv("VOICE_WORKER_WATCHDOG_INTERVAL_SECONDS", "60"))
    stale_after = float(os.getenv("VOICE_WORKER_STALE_AFTER_SECONDS", "2100"))
    stale_max_attempts = app.settings.worker_max_stage_attempts

    async def process_forever() -> None:
        try:
            while True:
                await run_worker_iteration(app.worker, idle_sleep)
        finally:
            await app.worker.shutdown_pipelined()

    async def watchdog_forever() -> None:
        while True:
            await asyncio.sleep(watchdog_interval)
            try:
                cutoff = datetime.now(MSK) - timedelta(seconds=stale_after)
                requeued, exhausted = await app.worker.recover_stale_jobs(
                    cutoff,
                    stale_max_attempts,
                )
                if requeued or exhausted:
                    LOGGER.warning(
                        "watchdog requeued=%s exhausted=%s",
                        requeued,
                        exhausted,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("processing watchdog iteration failed")

    runner = asyncio.gather(process_forever(), watchdog_forever())
    loop = asyncio.get_running_loop()
    registered_signals: list[signal.Signals] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, runner.cancel)
            registered_signals.append(sig)
    try:
        await runner
    except asyncio.CancelledError:
        LOGGER.info("processing worker stopped on signal")
    finally:
        for sig in registered_signals:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
