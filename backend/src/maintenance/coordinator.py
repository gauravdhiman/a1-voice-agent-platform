"""Postgres-backed, fail-closed maintenance run coordinator."""

import asyncio
import math
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable
from uuid import uuid4

from .runner import MaintenanceNotDue


class PostgresRunCoordinator:
    """Use atomic service-role RPCs to exclude overlapping job executions.

    Claims do not automatically expire. An operator must reconcile a failed
    or interrupted run before removing its record and allowing a retry.
    """

    def __init__(
        self, client, interval_for: Callable[[str], Awaitable[float]] = None
    ) -> None:
        if client is None:
            raise ValueError("A service-role database client is required")
        self._client = client
        self._interval_for = interval_for

    async def acquire(self, job: str) -> str | None:
        """Claim the job atomically; return None when a run is held."""
        token = str(uuid4())
        interval = await self._interval_for(job) if self._interval_for else 0
        if not math.isfinite(interval) or interval < 0:
            raise ValueError("Maintenance interval must be finite and nonnegative")
        # A lost claim response cannot strand an unused recovery reservation.
        # The worker must win a separate atomic transition before any side effect.
        reservation = f"reserved:{uuid4()}" if job == "recovery" else token
        response = await asyncio.to_thread(
            lambda: self._client.rpc(
                "claim_maintenance_run",
                {"p_job": job, "p_claim": reservation, "p_interval_seconds": interval},
            ).execute()
        )
        if job == "recovery" and response.data in ("claimed", "running"):
            return await asyncio.to_thread(
                self._activate_recovery,
                token,
                reservation if response.data == "claimed" else None,
            )
        if response.data == "claimed":
            return token
        if response.data == "running":
            return None
        if response.data == "blocked":
            raise RuntimeError("Maintenance job requires reconciliation")
        if response.data == "not_due":
            raise MaintenanceNotDue()
        raise RuntimeError("Unexpected maintenance claim response")

    def _activate_recovery(self, token: str, reservation: str | None) -> str | None:
        """Fence delayed workers before starting provider operations.

        Only unused reservations can be taken over. An active UUID or legacy
        claim is never eligible, regardless of age. A lost update response is
        recoverable only by reading back our own unique active token.
        """
        now = datetime.now(timezone.utc)
        query = (
            self._client.table("maintenance_runs")
            .update({"claim": token, "started_at": now.isoformat()})
            .eq("job", "recovery")
            .eq("state", "running")
        )
        if reservation:
            query = query.eq("claim", reservation)
        else:
            cutoff = now - timedelta(minutes=15)
            query = query.like("claim", "reserved:%").lt(
                "started_at", cutoff.isoformat()
            )
        try:
            rows = query.execute().data
        except Exception:
            rows = (
                self._client.table("maintenance_runs")
                .select("claim")
                .eq("job", "recovery")
                .eq("state", "running")
                .execute()
                .data
            )
        if rows == []:
            return None
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or rows[0].get("claim") != token
        ):
            raise RuntimeError("Recovery ownership was not confirmed")
        return token

    async def _finish(self, function: str, payload: dict) -> None:
        """Retry only the exact fenced database write, never the job itself."""
        attempts = 3 if payload["p_job"] == "recovery" else 1
        for attempt in range(attempts):
            try:
                response = await asyncio.to_thread(
                    lambda: self._client.rpc(function, payload).execute()
                )
            except Exception:
                if attempt + 1 == attempts:
                    raise
                await asyncio.sleep(2**attempt)
                continue
            if response.data is not True:
                raise RuntimeError("Maintenance ownership was not confirmed")
            return

    async def complete(self, job: str, token: str, succeeded: bool) -> None:
        """Finish an owned run, retaining failed runs for reconciliation."""
        await self._finish(
            "complete_maintenance_run",
            {"p_job": job, "p_claim": token, "p_succeeded": succeeded},
        )

    async def retry(self, job: str, token: str) -> None:
        """Release an explicitly retry-safe failure without recording success."""
        await self._finish("retry_maintenance_run", {"p_job": job, "p_claim": token})

    async def status(self, jobs: tuple[str, ...]) -> list[dict]:
        """Read non-sensitive job state and timestamps for monitoring."""

        def load():
            response = (
                self._client.table("maintenance_runs")
                .select(
                    "job,state,started_at,finished_at,last_succeeded_at,"
                    "last_failed_at,last_reconciled_at"
                )
                .in_("job", list(jobs))
                .execute()
            )
            if not isinstance(response.data, list):
                raise RuntimeError("Unexpected maintenance status response")
            rows = response.data
            for state in ("failed", "running"):
                guards = (
                    self._client.table("maintenance_runs")
                    .select("state,started_at")
                    .like("job", "phone-org:%")
                    .eq("state", state)
                    .order("started_at")
                    .limit(1)
                    .execute()
                )
                if not isinstance(guards.data, list):
                    raise RuntimeError("Unexpected phone guard status response")
                if guards.data:
                    rows.append({"job": "phone-guard", **guards.data[0]})
            return rows

        return await asyncio.to_thread(load)

    async def release_guard(self, job: str, token: str) -> None:
        """Release an API-side guard without changing scheduled-run timestamps."""
        response = await asyncio.to_thread(
            lambda: self._client.rpc(
                "release_maintenance_guard", {"p_job": job, "p_claim": token}
            ).execute()
        )
        if response.data is not True:
            raise RuntimeError("Maintenance ownership was not confirmed")
