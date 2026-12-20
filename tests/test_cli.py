import importlib.util
from pathlib import Path
from unittest.mock import Mock
import anthropic
import httpx
import pytest


@pytest.fixture(params=["MissionHelper2", "mission_helper"])
def cli(request, monkeypatch):
    p = Path(__file__).resolve().parents[1] / request.param / "app.py"
    spec = importlib.util.spec_from_file_location("cli_"+request.param, p)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "console", Mock())
    monkeypatch.setattr(module, "clear_screen", lambda: None)
    return module


def test_failed_api_turn_never_appends_user(cli, monkeypatch):
    history = [{"role": "user", "content": "opening"}, {"role": "assistant", "content": "answer"}]
    before = [dict(x) for x in history]
    def fail(*_):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://example.invalid"))
    monkeypatch.setattr(cli, "stream_response", fail)
    assert cli.send_turn(None, history, "sys", "new") is False
    assert history == before
    monkeypatch.setattr(cli, "stream_response", lambda *_: "ok")
    assert cli.send_turn(None, history, "sys", "new") is True
    assert history[-2:] == [{"role": "user", "content": "new"}, {"role": "assistant", "content": "ok"}]


def test_many_resets_do_not_recurse(cli, monkeypatch):
    monkeypatch.setattr(cli, "stream_response", lambda *_: "ok")
    cli.console.input.side_effect = ["/new"]*1100 + ["/exit"]
    cli.run_chat_session(None, "adizes")
    assert cli.console.input.call_count == 1101


def test_empty_reply_does_not_commit(cli, monkeypatch):
    history = []
    monkeypatch.setattr(cli, "stream_response", lambda *_: "  ")
    assert not cli.send_turn(None, history, "sys", "x")
    assert history == []


def test_truncated_provider_turn_is_not_committed(cli):
    from types import SimpleNamespace
    class Stream:
        def __enter__(self):return self
        def __exit__(self, *_):return False
        def __iter__(self):
            yield SimpleNamespace(type="content_block_delta",delta=SimpleNamespace(type="text_delta",text="partial"))
        def get_final_message(self):return SimpleNamespace(stop_reason="max_tokens")
    client=Mock();client.messages.stream.return_value=Stream()
    history=[]
    assert not cli.send_turn(client,history,"sys","question")
    assert history==[]
