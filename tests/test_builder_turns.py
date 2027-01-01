"""Aggregate agent turn accounting and builder orientation, with synthetic SDK streams."""

import json
from pathlib import Path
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
async def test_parallel_calls_cost_one_response_and_correction_is_delivered(tmp_path, monkeypatch):
    # Five responses, the last three batches of four parallel reads: the SDK reports 17 turns.
    blocks = reply(["a"]) + reply(["b"] * 4) + reply(["c"] * 4) + reply(["d"] * 4) + reply(["e"] * 4)
    fac, script = facility(
        tmp_path, monkeypatch, [*blocks, result(17)], [*reply(["f"]), result(2)], cap=32
    )
    await fac._attempt(call())
    assert fac._turns["builder"] == 5
    await fac._attempt(call())  # The correction starts and resumes the same session.
    assert script.options[1].resume == "s"
    assert script.options[1].max_turns == 27
    assert fac._turns["builder"] == 6
    first, second = index(tmp_path)
    assert (first["turns"], first["remaining"], first["started"]) == (5, 27, True)
    assert (second["turns"], second["remaining"], second["started"]) == (1, 26, True)


@pytest.mark.asyncio
async def test_synthetic_and_missing_ids(tmp_path, monkeypatch):
    synthetic = reply(["gone"], model="<synthetic>")
    unknown = reply([None, None])  # Grouping unknown: each counts, never fewer than real.
    fac, _ = facility(tmp_path, monkeypatch, [*synthetic, *reply(["a", "a"]), *unknown, result(9)])
    await fac._attempt(call())
    assert fac._turns["builder"] == 3


@pytest.mark.asyncio
async def test_turns_accumulate_across_resumed_attempts(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path,
        monkeypatch,
        [*reply(["a", "b"]), result(2)],
        [*reply(["c", "c"]), result(2)],
    )
    await fac._attempt(call())
    await fac._attempt(call())
    assert fac._turns["builder"] == 3
    assert script.options[1].max_turns == 30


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
    assert fac._turns["builder"] == 2
    await fac._attempt(call())
    assert script.options[1].max_turns == 30
    assert index(tmp_path)[0]["turns"] == 2


@pytest.mark.asyncio
async def test_exhaustion_refuses_before_starting_and_says_so(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path, monkeypatch, [*reply(["a"]), result(9, subtype="error_max_turns")], cap=8
    )
    with pytest.raises(AgentLimit):
        await fac._attempt(call())
    assert fac._turns["builder"] == 8  # The SDK reached its limit in session.
    with pytest.raises(AgentLimit):
        await fac._attempt(call())
    assert len(script.options) == 1  # No second start.
    in_session, refused = index(tmp_path)
    assert (in_session["started"], in_session["outcome"], in_session["remaining"]) == (
        True,
        "limit",
        0,
    )
    assert (refused["started"], refused["outcome"], refused["turns"]) == (False, "limit", 0)


@pytest.mark.asyncio
async def test_exact_allowance_is_not_raised(tmp_path, monkeypatch):
    fac, script = facility(
        tmp_path, monkeypatch, [*reply(["a", "b", "c"]), result(3)], [*reply(["d"]), result(1)], cap=4
    )
    await fac._attempt(call())
    await fac._attempt(call())
    assert script.options[1].max_turns == 1
    with pytest.raises(AgentLimit):
        await fac._attempt(call())


def change(instruction="Set size", inputs=None):
    return Change.model_validate(
        {
            "id": "c",
            "adapter": {"name": "test"},
            "accepted_at": "2027-01-01T00:00:00+00:00",
            "submission": {
                "kind": "instruction",
                "source": {"instruction": instruction},
                "inputs": inputs or {},
            },
        }
    )


def test_orientation_in_assignment_and_correction(tmp_path, monkeypatch):
    template = tmp_path / "t.json"
    template.write_text("{}")
    equipment = [
        {
            "name": "starters",
            "purpose": "Starting workflows",
            "effect": "edit",
            "templates": {"plain": str(template)},
            "new_workflow": "Begin from a starter",
        }
    ]
    monkeypatch.setattr(builder, "create_sdk_mcp_server", lambda name, tools: {})
    candidate = tmp_path / "work" / "w.json"
    candidate.parent.mkdir()
    fresh = BuilderPrompt(
        tmp_path, change(), candidate, {}, equipment, [], {}, BuilderHistory(), None
    )
    assert "Starters (start_from replaces the working file): plain: Starting workflows" in fresh.prompt
    assert "not an established binding" in fresh.system_prompt
    assert "follow them" in fresh.system_prompt
    assert "needs no control entry" in fresh.system_prompt

    history = BuilderHistory("parent p")
    history.record(1, None, [{"op": "add", "path": "/a"}], rejected=True)
    candidate.write_text('{"b": 1}')
    objection = Diagnostic(category="candidate", message="bad", details={"not_applied": True})
    fix = BuilderPrompt(
        tmp_path,
        change(inputs={}),
        candidate,
        {},
        equipment,
        [objection],
        {},
        history,
        None,
    )
    assert "Instruction: Set size" in fix.prompt
    assert "Retained: parent p only." in fix.prompt
    assert 'Targets absent from the retained file: ["/a"]' in fix.prompt
    assert "Supplied input names (established bindings)" in fix.prompt
    assert "Do not repeat retained batches" in fix.prompt
    assert Path(candidate).exists()
