"""Aggregate agent turn accounting and builder orientation, with synthetic SDK streams."""

import json
from types import SimpleNamespace

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from loam import agents, builder
from loam.agents import AgentLimit, Facility, _Call
from loam.builder import BuilderHistory, BuilderPrompt
from loam.models import Change, Diagnostic


def reply(ids, model="m"):
    """One assistant message per id entry. Repeating an id models streamed blocks."""
    return [
        AssistantMessage(content=[TextBlock("x")], model=model, message_id=i, session_id="s")
        for i in ids
    ]


def result(num_turns, subtype="success", output=None):
    return ResultMessage(
        subtype=subtype,
        duration_ms=1,
        duration_api_ms=1,
        is_error=subtype != "success",
        num_turns=num_turns,
        session_id="s",
        usage={"input_tokens": 1, "output_tokens": 1},
        structured_output={"summary": "ok"} if output is None else output,
    )


class Script:
    """Replace the SDK client. Each attempt replays the next scripted stream."""

    def __init__(self, *streams):
        self.streams = list(streams)
        self.options = []

    def client(self, options):
        self.options.append(options)
        stream = self.streams.pop(0)

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def query(self, prompt):
                pass

            async def interrupt(self):
                pass

            async def receive_response(self):
                for item in stream:
                    if isinstance(item, BaseException):
                        raise item
                    yield item

        return Client()


def facility(tmp_path, monkeypatch, *streams, cap=32):
    script = Script(*streams)
    monkeypatch.setattr(agents, "ClaudeSDKClient", script.client)
    record = SimpleNamespace(id="c", usage=[])
    return Facility(tmp_path, record, "m", {"agent_turns": cap}, agents.asyncio.Event()), script


def call():
    return _Call("builder", "builder", "go", "", {"type": "object"}, [], {})


def index(tmp_path):
    lines = (tmp_path / ".loam" / "agents" / "index.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


@pytest.mark.asyncio
async def test_parallel_calls_cost_one_response_and_resume_keeps_allowance(tmp_path, monkeypatch):
    # Five responses, four with parallel blocks: the SDK reports 17 turns.
    blocks = reply(["a"]) + reply(["b"] * 4) + reply(["c"] * 4) + reply(["d"] * 4) + reply(["e"] * 4)
    fac, script = facility(
        tmp_path, monkeypatch, [*blocks, result(17)], [*reply(["f"]), result(2)], cap=32
    )
    await fac._attempt(call())
    await fac._attempt(call())
    assert script.options[1].resume == "s"
    assert script.options[1].max_turns == 27
    first, second = index(tmp_path)
    assert (first["turns"], first["remaining"]) == (5, 27)
    assert (second["turns"], second["remaining"]) == (1, 26)


@pytest.mark.asyncio
async def test_synthetic_messages_are_free_and_missing_ids_count_singly(tmp_path, monkeypatch):
    streams = [
        *reply(["gone"], model="<synthetic>"),
        *reply(["a", "a"]),
        *reply([None, None]),
        result(9),
    ]
    fac, _ = facility(tmp_path, monkeypatch, streams)
    await fac._attempt(call())
    assert index(tmp_path)[0]["turns"] == 3


@pytest.mark.asyncio
async def test_failed_attempt_is_charged_for_responses_it_received(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path,
        monkeypatch,
        [*reply(["a", "b", "b"]), ConnectionError("down")],
        [*reply(["c"]), result(1)],
    )
    with pytest.raises(agents.AgentInfrastructure):
        await fac._attempt(call())
    await fac._attempt(call())
    assert script.options[1].max_turns == 30


@pytest.mark.asyncio
async def test_exhaustion_refuses_before_starting(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path, monkeypatch, [*reply(["a"]), result(9, subtype="error_max_turns")], cap=8
    )
    with pytest.raises(AgentLimit):
        await fac._attempt(call())  # The SDK reached its limit in session.
    with pytest.raises(AgentLimit):
        await fac._attempt(call())
    assert len(script.options) == 1
    in_session, refused = index(tmp_path)
    assert (in_session["started"], in_session["remaining"]) == (True, 0)
    assert (refused["started"], refused["turns"]) == (False, 0)


@pytest.mark.asyncio
async def test_exact_allowance_is_spent_not_exceeded(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path, monkeypatch, [*reply(["a", "b", "c"]), result(3)], [*reply(["d"]), result(1)], cap=4
    )
    await fac._attempt(call())
    await fac._attempt(call())
    assert script.options[1].max_turns == 1
    with pytest.raises(AgentLimit):
        await fac._attempt(call())


def change(inputs=None, execution=None):
    submission = {
        "kind": "instruction",
        "source": {"instruction": "Set size"},
        "inputs": inputs or {},
    }
    if execution:
        submission["execution"] = {"inputs": execution}
    return Change.model_validate(
        {
            "id": "c",
            "adapter": {"name": "test"},
            "accepted_at": "2027-01-01T00:00:00+00:00",
            "submission": submission,
        }
    )


def ref(path):
    return {"location": "external", "path": path}


def test_file_identities_and_starters_are_listed_without_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "create_sdk_mcp_server", lambda name, tools: {})
    equipment = [
        {
            "name": name,
            "purpose": "Starting workflows",
            "effect": "edit",
            "templates": {key: str(tmp_path / f"{key}.json") for key in keys},
            "new_workflow": "Starting workflows",
        }
        for name, keys in (("one", ["plain", "upscale"]), ("two", ["video"]))
    ]
    for key in ("plain", "upscale", "video"):
        (tmp_path / f"{key}.json").write_text("{}")
    candidate = tmp_path / "work" / "w.json"
    candidate.parent.mkdir()
    prompt = BuilderPrompt(
        tmp_path,
        change(
            inputs={"clip": ref("/private/dir/source.mp4")},
            execution={"motion": ref("/private/dir/other.mp4")},
        ),
        candidate,
        {},
        equipment,
        [],
        {},
        BuilderHistory(),
        None,
    ).prompt
    assert "source.mp4" in prompt
    assert "other.mp4" in prompt
    assert "/private" not in prompt
    assert prompt.count("Starting workflows") == 1
    for key in ("plain", "upscale", "video"):
        assert key in prompt


def test_correction_keeps_instruction_and_file_identities(tmp_path):
    candidate = tmp_path / "w.json"
    candidate.write_text('{"b": 1}')
    history = BuilderHistory("parent p")
    history.record(1, None, [{"op": "add", "path": "/a"}], rejected=True)
    objection = Diagnostic(category="candidate", message="bad", details={"not_applied": True})
    prompt = BuilderPrompt(
        tmp_path,
        change(inputs={"clip": ref("/private/dir/source.mp4")}),
        candidate,
        {},
        [],
        [objection],
        {},
        history,
        None,
    ).prompt
    assert "Set size" in prompt
    assert "source.mp4" in prompt
    assert "/private" not in prompt
    assert '"/a"' in prompt
