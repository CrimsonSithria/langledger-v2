"""Anchor reconciliation worker.

Periodically scans `anchor_records` for `status='pending'` rows and retries
each one via the configured anchor backend. Updates `status='confirmed'`
on success (filling in transaction_id, sequence_number, anchored_at) or
bumps retry_count + last_error on failure. Exceeds max_retries → status='failed'.

Designed to run as a long-lived asyncio task inside the ingester process.
Lifecycle is wired in main.py's lifespan.
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from anchors.common.interface import (
    AnchorBackendError,
    AnchorBackendIntegrityError,
    AnchorBackendUnavailable,
)

from ..db.schema import AnchorRecord, Event, HashChain

if TYPE_CHECKING:
    from anchors.common.interface import AnchorBackend

logger = logging.getLogger(__name__)


class AnchorReconciler:
    """Background task that retries pending anchor writes."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        anchor: AnchorBackend,
        *,
        poll_interval_seconds: float = 30.0,
        max_retries: int = 10,
        batch_size: int = 50,
    ):
        self._session_factory = session_factory
        self._anchor = anchor
        self._poll = poll_interval_seconds
        self._max_retries = max_retries
        self._batch = batch_size
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is not None:
            return
        if self._anchor.name == "none":
            logger.info("anchor.reconciler.skipped backend=none")
            return
        self._task = asyncio.create_task(self._run(), name="anchor_reconciler")
        logger.info(
            "anchor.reconciler.started backend=%s interval=%ss max_retries=%d",
            self._anchor.name, self._poll, self._max_retries,
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.debug("anchor.reconciler.cancel_error", exc_info=True)
            self._task = None
        logger.info("anchor.reconciler.stopped")

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception as e:
                logger.exception("anchor.reconciler.tick_failed err=%s", e)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll)
                # stop was set
                return
            except TimeoutError:
                continue

    async def _tick(self) -> None:
        async with self._session_factory() as session:
            pending = await self._fetch_pending(session)
            if not pending:
                return
            logger.info(
                "anchor.reconciler.batch backend=%s pending=%d",
                self._anchor.name,
                len(pending),
            )
            for row in pending:
                await self._retry_one(session, row)

    async def _fetch_pending(self, session: AsyncSession) -> list[AnchorRecord]:
        stmt = (
            select(AnchorRecord)
            .where(
                AnchorRecord.status == "pending",
                AnchorRecord.backend == self._anchor.name,
                AnchorRecord.retry_count < self._max_retries,
            )
            .order_by(AnchorRecord.event_id)
            .limit(self._batch)
        )
        return list((await session.execute(stmt)).scalars())

    async def _retry_one(self, session: AsyncSession, row: AnchorRecord) -> None:
        # Need prev_chain_hash and tenant_id for write_hash — pull from PG
        ev_stmt = (
            select(Event.tenant_id, HashChain.prev_chain_hash)
            .join(HashChain, HashChain.event_id == Event.event_id)
            .where(Event.event_id == row.event_id)
        )
        ev_row = (await session.execute(ev_stmt)).first()
        if ev_row is None:
            # Orphan AnchorRecord — event was deleted. Mark failed.
            await self._mark_failed(session, row, "event row missing")
            return
        tenant_id, prev_hash = ev_row
        try:
            receipt = await self._anchor.write_hash(
                str(row.event_id),
                row.anchored_hash,
                prev_hash,
                tenant_id,
            )
        except AnchorBackendUnavailable as e:
            await self._bump_retry(session, row, f"unavailable: {e}")
            return
        except AnchorBackendIntegrityError as e:
            await self._mark_failed(session, row, f"integrity: {e}")
            return
        except AnchorBackendError as e:
            await self._bump_retry(session, row, f"error: {e}")
            return
        # Success — update to confirmed
        await session.execute(
            update(AnchorRecord)
            .where(
                AnchorRecord.event_id == row.event_id,
                AnchorRecord.backend == row.backend,
            )
            .values(
                status="confirmed",
                transaction_id=receipt.transaction_id,
                block_number=receipt.block_number,
                sequence_number=receipt.sequence_number,
                anchored_at=receipt.consensus_timestamp,
                gas_cost=receipt.gas_cost_wei,
                last_error=None,
            )
        )
        await session.commit()
        logger.info(
            "anchor.reconciler.confirmed event_id=%s backend=%s tx_id=%s",
            row.event_id, row.backend, receipt.transaction_id,
        )

    async def _bump_retry(self, session: AsyncSession, row: AnchorRecord, error: str) -> None:
        new_retry = row.retry_count + 1
        new_status = "failed" if new_retry >= self._max_retries else "pending"
        await session.execute(
            update(AnchorRecord)
            .where(
                AnchorRecord.event_id == row.event_id,
                AnchorRecord.backend == row.backend,
            )
            .values(
                retry_count=new_retry,
                last_error=error[:500],
                status=new_status,
            )
        )
        await session.commit()
        if new_status == "failed":
            logger.error(
                "anchor.reconciler.exhausted event_id=%s backend=%s retries=%d err=%s",
                row.event_id, row.backend, new_retry, error,
            )

    async def _mark_failed(self, session: AsyncSession, row: AnchorRecord, error: str) -> None:
        await session.execute(
            update(AnchorRecord)
            .where(
                AnchorRecord.event_id == row.event_id,
                AnchorRecord.backend == row.backend,
            )
            .values(status="failed", last_error=error[:500])
        )
        await session.commit()
