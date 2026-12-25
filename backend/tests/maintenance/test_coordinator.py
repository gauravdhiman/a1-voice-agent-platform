"""Contract tests for database-backed maintenance coordination."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.maintenance.coordinator import PostgresRunCoordinator
from src.maintenance.runner import MaintenanceNotDue


@pytest.mark.asyncio
async def test_acquire_returns_an_ownership_token_only_when_confirmed():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data="claimed")
    coordinator = PostgresRunCoordinator(client)
    claim = await coordinator.acquire("refresh")
    name, payload = client.rpc.call_args.args
    assert name == "claim_maintenance_run"
    assert payload == {"p_job": "refresh", "p_claim": claim, "p_interval_seconds": 0}
    assert claim


@pytest.mark.asyncio
async def test_existing_claim_prevents_duplicate_execution():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data="running")
    assert await PostgresRunCoordinator(client).acquire("refresh") is None


@pytest.mark.asyncio
async def test_unexpected_claim_response_fails_closed():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=None)
    with pytest.raises(RuntimeError):
        await PostgresRunCoordinator(client).acquire("refresh")


@pytest.mark.asyncio
async def test_not_due_is_distinct_from_a_busy_or_failed_job():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data="not_due")
    with pytest.raises(MaintenanceNotDue):
        await PostgresRunCoordinator(client).acquire("refresh")


@pytest.mark.asyncio
async def test_failed_job_requires_reconciliation():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data="blocked")
    with pytest.raises(RuntimeError, match="reconciliation"):
        await PostgresRunCoordinator(client).acquire("refresh")


@pytest.mark.asyncio
async def test_lost_ownership_cannot_be_reported_as_success():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=False)
    with pytest.raises(RuntimeError):
        await PostgresRunCoordinator(client).complete("refresh", "old-token", True)


@pytest.mark.asyncio
async def test_failure_is_recorded_with_ownership_token():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=True)
    await PostgresRunCoordinator(client).complete("refresh", "owner", False)
    client.rpc.assert_called_once_with(
        "complete_maintenance_run",
        {"p_job": "refresh", "p_claim": "owner", "p_succeeded": False},
    )


@pytest.mark.asyncio
async def test_retryable_failure_uses_distinct_fenced_rpc():
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=True)
    await PostgresRunCoordinator(client).retry("refresh", "owner")
    client.rpc.assert_called_once_with(
        "retry_maintenance_run", {"p_job": "refresh", "p_claim": "owner"}
    )


@pytest.mark.asyncio
async def test_status_masks_organization_guard_identity():
    client = MagicMock()
    table = client.table.return_value
    for name in ("select", "in_", "like", "eq", "order", "limit"):
        getattr(table, name).return_value = table
    table.execute.side_effect = [
        SimpleNamespace(data=[{"job": "refresh", "state": "idle"}]),
        SimpleNamespace(
            data=[{"state": "failed", "started_at": "2026-11-02T00:00:00Z"}]
        ),
        SimpleNamespace(data=[]),
    ]
    result = await PostgresRunCoordinator(client).status(("refresh",))
    assert result == [
        {"job": "refresh", "state": "idle"},
        {"job": "phone-guard", "state": "failed", "started_at": "2026-11-02T00:00:00Z"},
    ]


def recovery_client():
    """Model a PostgREST table builder and separate RPC result stream."""
    client = MagicMock()
    query = client.table.return_value
    for method in ("select", "eq", "update", "like", "lt"):
        getattr(query, method).return_value = query
    return client, query


@pytest.mark.asyncio
async def test_recovery_requires_reservation_activation():
    client, query = recovery_client()
    client.rpc.return_value.execute.return_value.data = "claimed"
    query.execute.return_value.data = []
    assert await PostgresRunCoordinator(client).acquire("recovery") is None
    reserved = client.rpc.call_args.args[1]["p_claim"]
    assert reserved.startswith("reserved:")
    query.eq.assert_any_call("claim", reserved)
    query.eq.assert_any_call("state", "running")
    query.eq.assert_any_call("job", "recovery")


@pytest.mark.asyncio
@pytest.mark.parametrize("won", [True, False])
async def test_takeover_only_targets_unused_reservations(won):
    client, query = recovery_client()
    client.rpc.return_value.execute.return_value.data = "running"
    query.execute.side_effect = lambda: SimpleNamespace(
        data=[query.update.call_args.args[0]] if won else []
    )
    token = await PostgresRunCoordinator(client).acquire("recovery")
    assert token == (query.update.call_args.args[0]["claim"] if won else None)
    query.like.assert_called_once_with("claim", "reserved:%")
    query.lt.assert_called_once()
    assert query.lt.call_args.args[0] == "started_at"
    query.eq.assert_any_call("state", "running")
    query.eq.assert_any_call("job", "recovery")


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["complete", "retry"])
async def test_recovery_retries_only_fenced_bookkeeping(finish, monkeypatch):
    monkeypatch.setattr("src.maintenance.coordinator.asyncio.sleep", AsyncMock())
    client = MagicMock()
    client.rpc.return_value.execute.side_effect = [
        RuntimeError("database unavailable"),
        SimpleNamespace(data=True),
    ]
    coordinator = PostgresRunCoordinator(client)
    if finish == "complete":
        await coordinator.complete("recovery", "owner", True)
    else:
        await coordinator.retry("recovery", "owner")
    assert client.rpc.call_count == 2
    assert client.rpc.call_args_list[0] == client.rpc.call_args_list[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_response", [False, True])
async def test_recovery_activation_proves_exact_ownership(lost_response):
    client, query = recovery_client()
    client.rpc.return_value.execute.return_value.data = "claimed"

    def execute():
        if lost_response and query.execute.call_count == 1:
            raise RuntimeError("response lost")
        return SimpleNamespace(data=[query.update.call_args.args[0]])

    query.execute.side_effect = execute
    token = await PostgresRunCoordinator(client).acquire("recovery")
    assert token and token not in client.rpc.call_args.args[1]["p_claim"]
    if lost_response:
        query.select.assert_called_once_with("claim")
        assert all(token not in c.args for c in query.eq.call_args_list)


@pytest.mark.asyncio
async def test_recovery_never_accepts_another_owner_after_response_loss():
    client, query = recovery_client()
    client.rpc.return_value.execute.return_value.data = "claimed"
    query.execute.side_effect = [
        RuntimeError("response lost"),
        SimpleNamespace(data=[{"claim": "another"}]),
    ]
    with pytest.raises(RuntimeError, match="ownership"):
        await PostgresRunCoordinator(client).acquire("recovery")


@pytest.mark.asyncio
async def test_recovery_bookkeeping_retries_are_bounded(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.maintenance.coordinator.asyncio.sleep", sleep)
    client = MagicMock()
    client.rpc.return_value.execute.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError, match="unavailable"):
        await PostgresRunCoordinator(client).complete("recovery", "owner", True)
    assert client.rpc.call_count == 3
    assert [call.args for call in sleep.await_args_list] == [(1,), (2,)]


@pytest.mark.asyncio
async def test_rejected_recovery_write_is_never_retried():
    client = MagicMock()
    client.rpc.return_value.execute.return_value.data = False
    with pytest.raises(RuntimeError, match="ownership"):
        await PostgresRunCoordinator(client).retry("recovery", "owner")
    assert client.rpc.call_count == 1
