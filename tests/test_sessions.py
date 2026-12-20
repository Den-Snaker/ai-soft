import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pytest
from session_store import SessionStore, SessionError


def test_duplicate_never_overwrites_live_history():
    store = SessionStore()
    lease = store.create("same", "adizes", "system")
    lease.session.messages = [{"role": "assistant", "content": "keep"}]
    lease.close()
    with pytest.raises(SessionError, match="уже существует") as e:
        store.create("same", "kaizen", "changed")
    assert e.value.status_code == 409
    with store.acquire("same") as s:
        assert s.methodology == "adizes" and s.messages[0]["content"] == "keep"


def test_failed_initial_lease_is_removed_and_close_is_idempotent():
    store = SessionStore()
    old = store.create("same", "adizes", "system")
    old.close()
    fresh = store.create("same", "kaizen", "other")
    fresh.session.messages = [{"role": "user", "content": "new"}]
    old.close()  # must not discard the new session or release its lock
    with pytest.raises(SessionError) as e:
        store.acquire("same")
    assert e.value.status_code == 409
    fresh.close()
    current = store.acquire("same")
    fresh.close()
    with pytest.raises(SessionError):
        store.acquire("same")
    current.close()


def test_expiry_capacity_and_busy_sessions():
    now = [0]
    store = SessionStore(capacity=1, ttl=10, clock=lambda: now[0])
    lease = store.create("old", "adizes", "sys")
    lease.session.messages = [{"role": "user", "content": "hello"}]
    now[0] = 100
    with pytest.raises(SessionError) as e:
        store.create("new", "kaizen", "sys")
    assert e.value.status_code == 503  # active streams never expire
    lease.close()
    now[0] = 111
    fresh = store.create("new", "kaizen", "sys")
    fresh.close()
    with pytest.raises(SessionError) as e:
        store.acquire("old")
    assert e.value.status_code == 404


def test_parallel_requests_have_only_one_lease():
    store = SessionStore()
    first = store.create("s", "adizes", "sys")
    first.session.messages = [{"role": "user", "content": "hello"}]
    first.close()
    def acquire(_):
        try:
            return store.acquire("s")
        except SessionError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(acquire, range(2)))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    winners[0].close()


def test_response_closes_lease_before_body_started():
    import web_app
    store = SessionStore()
    lease = store.create(str(uuid4()), "adizes", "system")
    response = web_app.LeasedStreamingResponse(iter(["unused"]), lease)
    async def send(_):
        raise OSError("simulated closed transport")
    async def receive():
        return {"type": "http.disconnect"}
    scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "POST", "headers": []}
    with pytest.raises(Exception):
        asyncio.run(response(scope, receive, send))
    assert lease.closed
    with pytest.raises(SessionError) as e:
        store.acquire(lease.session.id)
    assert e.value.status_code == 404


def test_cancelled_response_cannot_commit_late_chunks_into_new_session():
    store = SessionStore()
    cancelled = store.create("same", "adizes", "sys")
    old_session = cancelled.session
    cancelled.close()
    fresh = store.create("same", "kaizen", "new")
    assert cancelled.commit([{"role":"assistant", "content":"late"}]) is False
    assert old_session.messages == [] and fresh.session.messages == []
    assert fresh.commit([{"role":"assistant", "content":"new"}]) is True
    fresh.close()
