"""
services/scheduler/core/sla_checker.py

SLAChecker — detects SLA violations and writes SLAViolation records.

Per CONCURRENCY_SPEC: single writer to sla_violations table.
Called from SchedulerTickLoop Phase 6 (after OCC commit).

Violation types checked each tick:
  1. DEADLINE_MISS: Task status=COMPLETED but actual_latency > deadline
  2. STARVATION:    Class B task PENDING with aging_factor >= 0.45
                    (near-max aging = task has waited excessively long)
  3. NODE_OVERLOAD: Task status=FAILED (dropped due to queue saturation)

Only new violations are recorded (tasks with existing violation records
are skipped using a lookup by task_id).
"""

from __future__ import annotations
from datetime import datetime, timezone
from typing import List
import structlog

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from services.scheduler.models.task import Task, TaskStatus, LatencyClass
from services.scheduler.models.sla_violation import (
    SLAViolation, ViolationType, ViolationSeverity
)
from services.scheduler.db.session import AsyncSessionLocal

logger = structlog.get_logger(__name__)

# Aging threshold above which Class B tasks are considered starved
STARVATION_AGING_THRESHOLD = 0.45


class SLAChecker:
    """Stateless SLA violation detector."""

    async def check_and_record(self, sim_hour: int) -> int:
        """
        Scan for new SLA violations and write records.
        Returns count of new violations recorded.
        """
        total_recorded = 0

        async with AsyncSessionLocal() as session:
            async with session.begin():
                # ── Check 1: Deadline misses (completed tasks) ────────────
                deadline_violations = await self._check_deadline_misses(
                    session, sim_hour
                )
                for v in deadline_violations:
                    session.add(v)
                total_recorded += len(deadline_violations)

                # ── Check 2: Class B starvation ───────────────────────────
                starvation_violations = await self._check_starvation(
                    session, sim_hour
                )
                for v in starvation_violations:
                    session.add(v)
                total_recorded += len(starvation_violations)

                # ── Check 3: Node overload drops ──────────────────────────
                overload_violations = await self._check_overload_drops(
                    session, sim_hour
                )
                for v in overload_violations:
                    session.add(v)
                total_recorded += len(overload_violations)

        if total_recorded > 0:
            logger.info(
                "sla_checker.violations_recorded",
                count=total_recorded,
                sim_hour=sim_hour,
                breakdown={
                    "deadline_miss": len(deadline_violations),
                    "starvation": len(starvation_violations),
                    "overload": len(overload_violations),
                }
            )

        return total_recorded

    async def _check_deadline_misses(
        self, session: AsyncSession, sim_hour: int
    ) -> List[SLAViolation]:
        """
        Find completed tasks where actual_latency_ms > deadline_ms
        and no existing violation record exists.
        """
        # Find completed tasks with latency data
        result = await session.execute(
            select(Task).where(
                Task.status == TaskStatus.COMPLETED,
                Task.actual_latency_ms.isnot(None),
                Task.actual_latency_ms > Task.deadline_ms,
            ).limit(100)
        )
        violating_tasks: List[Task] = list(result.scalars().all())

        if not violating_tasks:
            return []

        # Check which ones already have violation records
        existing_ids = await self._get_existing_violation_task_ids(
            session, [t.id for t in violating_tasks]
        )

        violations = []
        for task in violating_tasks:
            if task.id in existing_ids:
                continue

            latency = task.actual_latency_ms
            deadline = task.deadline_ms
            overshoot_ms = latency - deadline
            overshoot_pct = (overshoot_ms / max(1.0, deadline)) * 100.0

            # Mark task as SLA_VIOLATED
            task.status = TaskStatus.SLA_VIOLATED

            violations.append(SLAViolation(
                task_id=task.id,
                node_id=task.assigned_node_id,
                latency_class=task.latency_class.value,
                violation_type=ViolationType.DEADLINE_MISS,
                severity=SLAViolation.compute_severity(overshoot_pct),
                deadline_ms=deadline,
                actual_latency_ms=latency,
                overshoot_ms=round(overshoot_ms, 2),
                overshoot_pct=round(overshoot_pct, 2),
                sim_hour=sim_hour,
                detected_at=datetime.now(timezone.utc),
            ))

        return violations

    async def _check_starvation(
        self, session: AsyncSession, sim_hour: int
    ) -> List[SLAViolation]:
        """
        Find Class B tasks with near-maximum aging factor (starvation).
        """
        result = await session.execute(
            select(Task).where(
                Task.status == TaskStatus.PENDING,
                Task.latency_class == LatencyClass.CLASS_B,
                Task.aging_factor >= STARVATION_AGING_THRESHOLD,
            ).limit(50)
        )
        starved_tasks: List[Task] = list(result.scalars().all())

        if not starved_tasks:
            return []

        existing_ids = await self._get_existing_violation_task_ids(
            session, [t.id for t in starved_tasks]
        )

        violations = []
        for task in starved_tasks:
            if task.id in existing_ids:
                continue

            # Mark task as violated so it contributes to the completion denominator
            task.status = TaskStatus.SLA_VIOLATED

            violations.append(SLAViolation(
                task_id=task.id,
                node_id=None,
                latency_class=task.latency_class.value,
                violation_type=ViolationType.STARVATION,
                severity=ViolationSeverity.HIGH,
                deadline_ms=task.deadline_ms,
                actual_latency_ms=None,
                overshoot_ms=None,
                overshoot_pct=None,
                sim_hour=sim_hour,
                detected_at=datetime.now(timezone.utc),
            ))

        return violations

    async def _check_overload_drops(
        self, session: AsyncSession, sim_hour: int
    ) -> List[SLAViolation]:
        """Find tasks that failed due to node overload (status=FAILED)."""
        result = await session.execute(
            select(Task).where(Task.status == TaskStatus.FAILED).limit(50)
        )
        failed_tasks: List[Task] = list(result.scalars().all())

        if not failed_tasks:
            return []

        existing_ids = await self._get_existing_violation_task_ids(
            session, [t.id for t in failed_tasks]
        )

        violations = []
        for task in failed_tasks:
            if task.id in existing_ids:
                continue

            violations.append(SLAViolation(
                task_id=task.id,
                node_id=task.assigned_node_id,
                latency_class=task.latency_class.value,
                violation_type=ViolationType.NODE_OVERLOAD,
                severity=ViolationSeverity.HIGH,
                deadline_ms=task.deadline_ms,
                actual_latency_ms=None,
                overshoot_ms=None,
                overshoot_pct=None,
                sim_hour=sim_hour,
                detected_at=datetime.now(timezone.utc),
            ))

        return violations

    @staticmethod
    async def _get_existing_violation_task_ids(
        session: AsyncSession, task_ids: List[str]
    ) -> set:
        """Return set of task_ids that already have violation records."""
        result = await session.execute(
            select(SLAViolation.task_id).where(
                SLAViolation.task_id.in_(task_ids)
            )
        )
        return {row[0] for row in result.fetchall()}
