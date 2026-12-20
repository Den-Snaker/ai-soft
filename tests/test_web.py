import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
import web_app as web
from session_store import SessionStore


VALID_PROFILE = {"mission": "Проверенная миссия", "values": ["Рост"], "vision": "", "strategy": [], "first_steps": [], "decision_filter": []}


class FakeStream:
    def __init__(self, fail=False, empty=False, stop_reason="end_turn"):
        self.fail, self.empty, self.stop_reason = fail, empty, stop_reason
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def get_final_message(self):
        return SimpleNamespace(stop_reason=self.stop_reason)
    def __iter__(self):
        if not self.empty:
            yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="Привет **мир**"))
        if self.fail:
            raise RuntimeError("private upstream diagnostic must stay private")


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(web, "store", SessionStore())
    fake = Mock()
    fake.messages.stream.side_effect = lambda **_: FakeStream()
    fake.messages.create.return_value = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=json.dumps(VALID_PROFILE))])
    monkeypatch.setattr(web, "new_client", lambda: fake)
    with TestClient(web.app, base_url="http://localhost") as c:
        yield c, fake


def begin(c):
    sid = str(uuid4())
    r = c.post("/api/start", json={"methodology": "adizes", "session_id": sid})
    assert r.status_code == 200 and '"type": "done"' in r.text
    return sid


def test_start_chat_summary_and_profile_export(setup):
    c, fake = setup
    sid = begin(c)
    r = c.post("/api/chat", json={"session_id": sid, "message": " Мой вопрос "})
    assert '"type": "done"' in r.text
    with web.store.acquire(sid) as s:
        assert len(s.messages) == 4 and s.messages[-2]["content"] == "Мой вопрос"
    r = c.post("/api/extract", json={"session_id": sid})
    assert r.status_code == 200 and r.json()["mission"] == "Проверенная миссия"
    assert "Проверенная миссия" in c.get("/api/export/markdown", params={"session_id": sid}).text
    docx = c.get("/api/export/docx", params={"session_id": sid})
    assert docx.status_code == 200 and docx.content.startswith(b"PK")
    assert fake.close.call_count >= 3


def test_failed_stream_preserves_previous_history_and_releases_lock(setup, caplog):
    c, fake = setup
    sid = begin(c)
    with web.store.acquire(sid) as s:
        previous = copy.deepcopy(s.messages)
    fake.messages.stream.side_effect = lambda **_: FakeStream(fail=True)
    r = c.post("/api/chat", json={"session_id": sid, "message": "не терять историю"})
    assert '"type": "error"' in r.text and '"type": "done"' not in r.text
    assert "private upstream" not in r.text and "private upstream" not in caplog.text
    with web.store.acquire(sid) as s:
        assert s.messages == previous
    fake.messages.stream.side_effect = lambda **_: FakeStream()
    assert '"type": "done"' in c.post("/api/chat", json={"session_id": sid, "message": "ещё раз"}).text


def test_empty_initial_reply_does_not_consume_session_capacity(setup):
    c, fake = setup
    sid = str(uuid4())
    fake.messages.stream.side_effect = lambda **_: FakeStream(empty=True)
    r = c.post("/api/start", json={"methodology": "kaizen", "session_id": sid})
    assert '"type": "error"' in r.text and '"type": "done"' not in r.text
    assert c.post("/api/chat", json={"session_id": sid, "message": "x"}).status_code == 404


def test_duplicate_start_and_parallel_operation_refused(setup):
    c, _ = setup
    sid = begin(c)
    assert c.post("/api/start", json={"methodology": "kaizen", "session_id": sid}).status_code == 409
    lease = web.store.acquire(sid)
    try:
        for path, body in [("chat", {"message": "race"}), ("extract", {})]:
            assert c.post("/api/"+path, json={"session_id": sid, **body}).status_code == 409
    finally:
        lease.close()


@pytest.mark.parametrize("body", [{"session_id": "invalid", "message": "x"}, {"session_id": str(uuid4()), "message": "  "}, {"session_id": str(uuid4()), "message": "x"*8001}])
def test_chat_input_limits(setup, body):
    c, fake = setup
    assert c.post("/api/chat", json=body).status_code == 422
    fake.messages.stream.assert_not_called()


@pytest.mark.parametrize("n", [-1, 101, "bad"])
def test_random_count_is_bounded(setup, n):
    assert setup[0].get("/api/values/random", params={"n": n}).status_code == 422


def test_values_and_search_api(setup):
    c, _ = setup
    assert c.get("/api/values").json()["total"] == web.TOTAL_VALUES
    assert c.get("/api/values/random?n=0").json() == {"values": []}
    assert c.get("/api/values?search="+"x"*257).status_code == 422
    assert c.get("/api/values?search=Рост").status_code == 200


@pytest.mark.parametrize("text", ['[]', '{"values":"not an array"}', '{"values":[123]}', '{"mission":{"bad":"shape"}}', '{"extra":true}'])
def test_provider_profile_schema_preserves_old_profile(setup, text):
    c, fake = setup
    sid = begin(c)
    c.post("/api/chat", json={"session_id": sid, "message": "x"})
    with web.store.acquire(sid) as s:
        s.profile = {"mission": "keep"}
    decoded = json.loads(text)
    if isinstance(decoded, dict):
        text = json.dumps({**VALID_PROFILE, **decoded})
    fake.messages.create.return_value = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])
    r = c.post("/api/extract", json={"session_id": sid})
    assert r.status_code == 502 and "raw" not in r.json()
    with web.store.acquire(sid) as s:
        assert s.profile == {"mission": "keep"}


def test_profile_fences_and_limits():
    assert web.parse_profile('```json\n' + json.dumps({**VALID_PROFILE, 'mission':'Valid'}) + '\n```')["mission"] == "Valid"
    with pytest.raises(ValueError):
        web.parse_profile(json.dumps({**VALID_PROFILE, "values": ["x"]*31}))


def test_local_host_origin_and_static_boundaries(setup):
    c, _ = setup
    assert c.get("/", headers={"host": "untrusted.example"}).status_code == 400
    assert c.post("/api/start", json={"methodology": "adizes"}, headers={"origin": "https://untrusted.example"}).status_code == 403
    r = c.get("/api/values")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
    assert "img-src 'self' data:" in r.headers["content-security-policy"]
    assert c.get("/static/purify.min.js").status_code == 200
    assert c.get("/static/%2e%2e/web_app.py").status_code == 404
    assert "cdn.jsdelivr.net" not in c.get("/").text


def test_truncated_provider_completion_is_not_committed(setup):
    c, fake = setup
    sid = begin(c)
    with web.store.acquire(sid) as s:
        before = copy.deepcopy(s.messages)
    fake.messages.stream.side_effect = lambda **_: FakeStream(stop_reason="max_tokens")
    r = c.post("/api/chat", json={"session_id":sid,"message":"truncated"})
    assert '"type": "done"' not in r.text and '"type": "error"' in r.text
    with web.store.acquire(sid) as s:
        assert s.messages == before


@pytest.mark.parametrize("valid", [True, False])
def test_profile_cleanup_failure_preserves_operation_outcome(setup, caplog, valid):
    c, fake = setup
    sid = begin(c)
    c.post("/api/chat", json={"session_id": sid, "message": "profile"})
    with web.store.acquire(sid) as s:
        s.profile = {"mission": "keep"}
    if not valid:
        fake.messages.create.return_value = SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text='[]')])
    fake.close.side_effect = RuntimeError("cleanup upstream detail must not be logged")
    with TestClient(web.app, base_url="http://localhost", raise_server_exceptions=False) as tolerant:
        result = tolerant.post("/api/extract", json={"session_id": sid})
    assert result.status_code == (200 if valid else 502)
    with web.store.acquire(sid) as s:
        assert s.profile["mission"] == ("Проверенная миссия" if valid else "keep")
    assert "cleanup upstream detail" not in result.text
    assert "cleanup upstream detail" not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.parametrize("stop_reason", ["max_tokens", "tool_use", None])
def test_incomplete_profile_reply_never_replaces_saved_profile(setup, stop_reason):
    c, fake = setup
    sid = begin(c)
    c.post("/api/chat", json={"session_id": sid, "message": "profile"})
    with web.store.acquire(sid) as s:
        s.profile = {"mission": "keep"}
    fake.messages.create.return_value.stop_reason = stop_reason
    result = c.post("/api/extract", json={"session_id": sid})
    assert result.status_code == 502
    with web.store.acquire(sid) as s:
        assert s.profile == {"mission": "keep"}


@pytest.mark.parametrize("partial", [{}, {"mission": "new"}, {"mission": "new", "values": []}])
def test_partial_profile_schema_preserves_old_values(setup, partial):
    c, fake = setup
    sid = begin(c)
    c.post("/api/chat", json={"session_id": sid, "message": "profile"})
    with web.store.acquire(sid) as s:
        s.profile = dict(VALID_PROFILE)
    fake.messages.create.return_value = SimpleNamespace(stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text=json.dumps(partial))])
    result = c.post("/api/extract", json={"session_id": sid})
    assert result.status_code == 502
    with web.store.acquire(sid) as s:
        assert s.profile == VALID_PROFILE
