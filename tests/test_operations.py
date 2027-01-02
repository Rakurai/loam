"""Behavior through real Loam acceptance, scheduling, transcripts and disk records."""

import asyncio
import base64
import json
from io import BytesIO
from pathlib import Path
from threading import Event as Gate

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from fastapi.testclient import TestClient
from PIL import Image

from loam import agents, builder, service
from loam.activity import Activity
from loam.adapter import ExecutionResult, Validation
from loam.engine import Engine
from loam.models import Diagnostic, Project
from loam.reader import Reader
from loam.review import ReviewStore
from loam.storage import write


def prompt_data(prompt):
    """Decode structured blocks independently of prose labels and whitespace."""
    decoder = json.JSONDecoder()
    values = []
    index = 0
    while index < len(prompt):
        if prompt[index] in "[{":
            try:
                value, index = decoder.raw_decode(prompt, index)
            except json.JSONDecodeError:
                pass
            else:
                values.append(value)
                continue
        index += 1
    return values


class Adapter:
    def describe(self):
        return {"revision": "1"}

    def must_keep(self, requested, basis):
        return {}

    def check_request(self, kind, request, settings):
        return []

    def equipment(self, settings):
        return [
            {
                "name": "starter",
                "effect": "edit",
                "templates": {"example": str(self.template)},
                "new_workflow": "Begin from example",
            }
        ]

    async def apply_edits(self, ctx, candidate, edits, controls, changes=None, basis=None):
        data = json.loads(candidate.read_text())
        data["size"] = edits[0]["value"]
        candidate.write_text(json.dumps(data))
        return controls | (changes or {}), []

    async def validate(self, ctx, candidate, basis, controls):
        return Validation()


class Builder:
    """An SDK substitute. Submit one edit and correct a renderer rejection on resume."""

    def __init__(self, options):
        self.resume = options.resume
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def query(self, prompt):
        if self.resume:
            assert "unsupported size" in prompt
        else:
            assert "Begin from example" in prompt
            start = self.options.mcp_servers["loam"]["start_from"]
            result = await start.handler({"name": "example"})
            assert json.loads(result["content"][0]["text"]) == {}

    async def receive_response(self):
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="builder",
            usage={"input_tokens": 3, "cache_read_input_tokens": 2, "output_tokens": 1},
            total_cost_usd=0.5,
            structured_output={
                "summary": "made a change",
                "ops": [{"op": "add", "path": "/size", "value": 336 if self.resume else 377}],
                "controls": {"policy": "fixed"},
            },
        )


@pytest.fixture
def project(tmp_path, monkeypatch):
    write(tmp_path, Project(name="Test", adapter="test"))
    monkeypatch.setattr(agents, "ClaudeSDKClient", Builder)
    monkeypatch.setattr(
        builder, "create_sdk_mcp_server", lambda name, tools: {t.name: t for t in tools}
    )
    Adapter.template = tmp_path / "example.json"
    Adapter.template.write_text("{}")
    return Engine({}), Reader(tmp_path), ReviewStore()


def attempts_for(reader, cid):
    index = reader.root / ".loam" / "agents" / "index.jsonl"
    return [
        item for item in map(json.loads, index.read_text().splitlines()) if item["record"] == cid
    ]


async def start(project, adapter, **request):
    engine, reader, reviews = project
    request["source"] = {"kind": "instruction", "instruction": "build"}
    cid = (await engine.submit(reader, adapter, "change", request, reviews))["id"]
    job = engine.jobs[reader.root, cid]
    return cid, job.task


@pytest.mark.asyncio
async def test_one_correction_preserves_usage_and_cached_submission(project):
    class Cached(Adapter):
        async def validate(self, ctx, candidate, basis, controls):
            size = json.loads(candidate.read_text())["size"]
            return Validation(warnings=[f"Unused output at size {size}"])

        async def execute(self, ctx, assignment, report):
            if json.loads(assignment.artifact.read_text())["size"] == 377:
                await report.finished(
                    1,
                    "failed",
                    {},
                    [
                        Diagnostic(category="candidate", message="unsupported size"),
                        Diagnostic(
                            category="candidate",
                            message="Expected 48 channels, received 16",
                            details={"node": "7"},
                        ),
                    ],
                )
                return ExecutionResult()
            await report.submitted(1, {"seed": 12})
            await report.finished(1, "completed", {}, [])
            await report.submitted(2, {"seed": 12})
            return ExecutionResult(limitation="cached")

    engine, reader, _ = project
    cid, task = await start(project, Cached(), execution={"count": 2})
    await task
    [change] = reader.changes()
    assert change.id == cid and change.outcome == "completed"
    assert reader.construction(cid).warnings == ["Unused output at size 336"]
    [correction] = change.corrections
    assert correction.stage == "execution"
    assert "unsupported size" in correction.cause.message
    [shape] = correction.additional_causes
    assert shape.message == "Expected 48 channels, received 16" and shape.details["node"] == "7"
    assert "336" in correction.diff[0].patch
    assert json.loads((reader.root / change.controls).read_text())["policy"] == "fixed"
    assert [row.input_tokens for row in change.usage] == [3, 3]
    assert all(row.cost_usd is None for row in change.usage)
    initial, correction = attempts_for(reader, cid)
    assert initial["session"] == correction["session"] == "builder"
    assert correction["attempt"] == 2 and "unsupported size" in correction["prompt"]
    [run] = reader.runs(cid)
    assert run.limitation == "cached"
    [sample] = run.samples
    assert sample.outcome == "completed" and sample.submitted == {"seed": 12}
    assert run.settings["unrealized_submissions"] == {"2": {"seed": 12}}
    assert not engine.activity(reader.root)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, expected",
    [
        ("limit_after_starter", "none"),
        ("application_interrupted", "submitted"),
        ("correction_stalled", "rejected"),
        ("validation_failed", "applied"),
        ("validation_stalled", "applied"),
        ("execution_stalled", "applied"),
        ("execution_failed", "applied"),
    ],
)
async def test_failed_work_preserves_last_builder_batch(project, monkeypatch, failure, expected):
    class Scripted(Adapter):
        async def apply_edits(self, ctx, candidate, edits, controls, changes=None, basis=None):
            if failure == "application_interrupted":
                raise OSError("storage unavailable")
            if failure == "correction_stalled":
                return controls, [
                    Diagnostic(category="candidate", message="invalid binding"),
                    Diagnostic(category="candidate", message="missing loader"),
                ]
            return await super().apply_edits(ctx, candidate, edits, controls, changes, basis)

        async def validate(self, ctx, candidate, basis, controls):
            if failure in ("validation_failed", "validation_stalled"):
                return Validation(
                    diagnostics=[Diagnostic(category="candidate", message="incompatible shape")]
                )
            return Validation()

        async def execute(self, ctx, assignment, report):
            cause = (
                Diagnostic(category="candidate", message="incompatible shape")
                if failure == "execution_stalled"
                else Diagnostic(category="other", message="render unavailable")
            )
            await report.finished(1, "failed", {}, [cause])
            return ExecutionResult()

    class Model(Builder):
        async def query(self, prompt):
            if self.resume:
                raise ConnectionError("unavailable during correction")
            await super().query(prompt)  # Copies the starter.

        async def receive_response(self):
            async for message in super().receive_response():
                if failure == "limit_after_starter":
                    message.subtype, message.is_error = "error_max_turns", True
                    message.structured_output = None
                yield message

    monkeypatch.setattr(agents, "ClaudeSDKClient", Model)
    _, reader, _ = project
    limits = {"correction_rounds": 1 if failure.endswith("_stalled") else 0}
    cid, task = await start(project, Scripted(), execution={"count": 1}, limits=limits)
    await task
    reopened = Reader(reader.root)
    change = reopened.change(cid)
    assert change.builder_batch == reopened.construction(cid).builder_batch == expected
    if failure == "execution_failed":
        assert change.outcome == "completed" and change.artifact
        [run] = reopened.runs(cid)
        assert run.outcome == "failed"
    else:
        assert change.outcome == "failed" and not reopened.runs(cid)
    if failure in ("validation_stalled", "execution_stalled"):
        [correction] = change.corrections
        assert correction.stage == ("execution" if failure == "execution_stalled" else "validation")
        assert correction.cause.message == "incompatible shape"
    elif failure == "correction_stalled":
        assert change.corrections[0].stage == "application"
        assert change.corrections[0].cause.message == "invalid binding"
        [missing] = change.corrections[0].additional_causes
        assert missing.message == "missing loader"
    elif failure == "validation_failed":
        assert change.artifact and change.diagnostics[0].message == "incompatible shape"
    elif failure == "limit_after_starter":
        assert change.artifact is None and change.diagnostics[0].category == "limit"


@pytest.mark.asyncio
async def test_expiry_during_attached_scoring_ends_both_records(project, monkeypatch):
    monkeypatch.setattr("loam.job.EXECUTION_SETTLEMENT_SECONDS", 0)
    scoring = asyncio.Event()

    class Busy(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.finished(1, "completed", {}, [])
            await asyncio.Event().wait()

        async def observe(self, ctx, questions, subjects, report):
            scoring.set()
            await asyncio.Event().wait()

    engine, reader, _ = project
    cid, task = await start(
        project,
        Busy(),
        execution={"count": 2},
        rubric={"questions": [{"id": "q", "measurement": "label"}]},
    )
    async with asyncio.timeout(3):
        await scoring.wait()
        [run] = reader.runs(cid)
        engine.jobs[reader.root, run.id].limits["seconds"] = 0
        await task
    assert reader.change(cid).outcome == "completed"
    [observation] = reader.observations(change=cid)
    assert observation.outcome == "failed"
    assert observation.diagnostics[-1].category == "limit"
    assert reader.run(run.id).samples[0].outcome == "completed"
    assert "unconfirmed" in reader.run(run.id).limitation
    assert not engine.activity(reader.root)


def test_service_rejects_bad_input_and_distinguishes_bugs(monkeypatch, caplog):
    def broken(name):
        raise KeyError("private input")

    monkeypatch.setattr(service, "load", broken)
    with TestClient(service.app) as client:
        bad = client.post("/describe", json={})
        assert bad.status_code == 422 and bad.json()["errors"][0]["field"] == "adapter"
        fault = client.post("/describe", json={"adapter": "broken"})
    assert fault.status_code == 500 and "KeyError" in fault.text
    assert "private input" not in fault.text + caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("during_repair", [False, True])
async def test_stop_keeps_usage_and_any_prior_execution_failure(
    project, monkeypatch, during_repair
):
    ready, stop = asyncio.Event(), asyncio.Event()

    class FailedRender(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.finished(
                1, "failed", {}, [Diagnostic(category="candidate", message="unsupported size")]
            )
            return ExecutionResult()

    class Interrupted(Builder):
        async def receive_response(self):
            if self.resume or not during_repair:
                ready.set()
                await stop.wait()
            async for message in super().receive_response():
                yield message

        async def interrupt(self):
            stop.set()

    monkeypatch.setattr(agents, "ClaudeSDKClient", Interrupted)
    engine, reader, _ = project
    cid, task = await start(project, FailedRender(), execution={"count": 1})
    async with asyncio.timeout(3):
        await ready.wait()
        await engine.stop(reader.root, cid)
        await task
    change = reader.change(cid)
    assert change.outcome == "stopped"
    if during_repair:
        [correction] = change.corrections
        assert correction.stage == "execution" and correction.ended_at
        assert correction.cause.message == "unsupported size"
    usage = [(u.input_tokens, u.output_tokens) for u in change.usage]
    assert usage == [(3, 1)] * (2 if during_repair else 1)


@pytest.mark.asyncio
async def test_aborted_stream_retains_initialized_session(project, monkeypatch):
    class LostConnection(Builder):
        async def receive_response(self):
            yield SystemMessage("init", {"session_id": "partial-session"})
            raise ConnectionError

    monkeypatch.setattr(agents, "ClaudeSDKClient", LostConnection)
    _, reader, _ = project
    cid, task = await start(project, Adapter())
    await task
    [entry] = attempts_for(reader, cid)
    assert entry["session"] == "partial-session" and entry["outcome"] == "failed"


@pytest.mark.asyncio
async def test_model_media_failure_keeps_cause_without_exposing_provider_text(project, monkeypatch):
    class Rejected(Builder):
        async def receive_response(self):
            async for message in super().receive_response():
                message.is_error = True
                message.terminal_reason = "api_error"
                message.api_error_status = 500
                message.result = "API Error: 500 Failed to load image or audio file private-content"
                message.structured_output = None
                yield message

    monkeypatch.setattr(agents, "ClaudeSDKClient", Rejected)
    engine, reader, _ = project
    cid, task = await start(project, Adapter())
    await task
    change = reader.change(cid)
    assert change.outcome == "failed" and not change.corrections
    diagnostic = change.diagnostics[-1]
    assert diagnostic.category == "infrastructure" and "media" in diagnostic.message
    assert "private-content" not in diagnostic.message
    assert all(
        "private-content" not in e.label for e in engine.feeds[reader.root].snapshot().history
    )


@pytest.mark.asyncio
async def test_prose_json_after_skill_fails_with_diagnostic_and_usage(project, monkeypatch):
    engine, reader, _ = project
    plugin = reader.root / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name": "sizes"}')
    for name in ("resize", "new-workflow"):
        (plugin / "skills" / name).mkdir(parents=True)
        (plugin / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\nBody.")

    class Equipped(Adapter):
        def equipment(self, settings):
            return [*super().equipment(settings), {"effect": "edit", "skill": str(plugin)}]

    class ProseOnly(Builder):
        async def query(self, prompt):
            await super().query(prompt)
            options = self.options
            assert options.tools == ["Skill"] and options.skills == ["sizes:resize"]
            assert options.plugins == [{"type": "local", "path": str(plugin)}]
            assert options.env["CLAUDE_CODE_SIMPLE"] == "" and options.can_use_tool is None

        async def receive_response(self):
            yield AssistantMessage(
                [
                    ToolUseBlock("skill-1", "Skill", {"skill": "sizes:resize"}),
                    ToolUseBlock("skill-2", "Skill", {"skill": "sizes:resize"}),
                    ToolUseBlock("skill-3", "Skill", {"skill": "private-unknown"}),
                ],
                "m",
            )
            yield UserMessage([ToolResultBlock("skill-2", "Unavailable", True)])
            yield UserMessage([ToolResultBlock("skill-3", "Unrecognized", False)])
            yield UserMessage([ToolResultBlock("skill-1", "Body.", False)])
            async for message in super().receive_response():
                message.result = json.dumps(message.structured_output)
                message.structured_output = None
                yield message

    monkeypatch.setattr(agents, "ClaudeSDKClient", ProseOnly)
    cid, task = await start(project, Equipped())
    await task
    change = reader.change(cid)
    assert change.outcome == "failed" and change.artifact is None
    assert "StructuredOutput" in change.diagnostics[-1].message
    history = engine.feeds[reader.root].snapshot().history
    assert any(e.kind == "warning" and "StructuredOutput" in e.label for e in history)
    [usage] = change.usage
    assert (usage.input_tokens, usage.output_tokens) == (3, 1)
    [loaded] = [e for e in history if e.kind == "skill"]
    assert "sizes:resize" in loaded.label


@pytest.mark.asyncio
async def test_builder_timeout_fails_once_without_publishing_template(project, monkeypatch):
    class Timeout(Builder):
        async def query(self, prompt):
            await super().query(prompt)
            raise TimeoutError

    monkeypatch.setattr(agents, "ClaudeSDKClient", Timeout)
    _, reader, _ = project
    cid, task = await start(project, Adapter())
    await task
    change = reader.change(cid)
    assert change.outcome == "failed" and change.artifact is None
    [usage] = change.usage
    [attempt] = attempts_for(reader, cid)
    assert attempt["model"] == usage.model and attempt["outcome"] == "failed"


@pytest.mark.asyncio
async def test_judge_gets_ordered_images_and_questions_without_tools(project, monkeypatch):
    from loam.adapter import AgentAssignment
    from loam.models import Adapter as Identity
    from loam.models import Observation
    from loam.storage import now

    messages = []

    class Judge(Builder):
        async def query(self, prompt):
            assert not self.options.tools and not self.options.mcp_servers
            assert self.options.system_prompt == "Judge visually"
            async for msg in prompt:
                messages.extend(msg["message"]["content"])

    monkeypatch.setattr(agents, "ClaudeSDKClient", Judge)
    _, reader, _ = project
    one, two = reader.root / "target.webp", reader.root / "ref.jpg"
    Image.new("RGBA", (7, 13), (21, 42, 63, 84)).save(one, lossless=True)
    original = one.read_bytes()
    Image.new("RGB", (4, 3)).save(two)
    observation = Observation(id="o1", adapter=Identity(name="example"), accepted_at=now())
    facility = agents.Facility(reader.root, observation, "judge", {}, asyncio.Event())
    await facility.commission(
        AgentAssignment(
            "image-judge",
            "Compare",
            [],
            [],
            {},
            system_prompt="Judge visually",
            images=[("Target", one), ("Reference", two)],
        )
    )
    assert [m.get("text") for m in messages] == ["Target", None, "Reference", None, "Compare"]
    target, reference = [m["source"] for m in messages if m["type"] == "image"]
    assert one.read_bytes() == original and target["media_type"] == "image/png"
    with Image.open(BytesIO(base64.b64decode(target["data"]))) as png, Image.open(one) as webp:
        assert png.format == "PNG" and png.size == webp.size and png.tobytes() == webp.tobytes()
    assert base64.b64decode(reference["data"]) == two.read_bytes()
    assert reference["media_type"] == "image/jpeg"
    [entry] = attempts_for(reader, "o1")
    assert entry["images"] == ["Target", "Reference"]
    assert entry["system_prompt"] == "Judge visually"


@pytest.mark.asyncio
async def test_missing_dependency_is_retained_and_not_sent_for_correction(project, monkeypatch):
    class Mixed(Adapter):
        async def validate(self, ctx, candidate, basis, controls):
            assert ctx.instruction == "build"
            diagnostics = [Diagnostic(category="dependency", message="required file missing")]
            if json.loads(candidate.read_text())["size"] == 377:
                diagnostics.append(Diagnostic(category="candidate", message="unsupported size"))
            return Validation(diagnostics=diagnostics)

    class Correction(Builder):
        async def query(self, prompt):
            assert "required file missing" not in prompt
            await super().query(prompt)

    monkeypatch.setattr(agents, "ClaudeSDKClient", Correction)
    _, reader, _ = project
    cid, task = await start(project, Mixed())
    await task
    change = reader.change(cid)
    assert change.outcome == "completed" and len(change.corrections) == 1
    assert [d.category for d in change.diagnostics] == ["dependency"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_batch", [False, True])
async def test_rejection_reports_only_retained_edits_and_absent_targets(
    project, monkeypatch, prior_batch
):
    class Sequenced(Adapter):
        async def apply_edits(self, ctx, candidate, edits, controls, changes=None, basis=None):
            if len(edits) == 2:
                return controls, [Diagnostic(category="candidate", message="invalid binding")]
            return await super().apply_edits(ctx, candidate, edits, controls, changes, basis)

        async def validate(self, ctx, candidate, basis, controls):
            if json.loads(candidate.read_text())["size"] == 377:
                return Validation(
                    diagnostics=[Diagnostic(category="candidate", message="bad size")]
                )
            return Validation()

    class Recording(Builder):
        async def query(self, prompt):
            if not self.resume:
                await super().query(prompt)
            self.reject = "bad size" in prompt if prior_batch else not self.resume

        async def receive_response(self):
            async for message in super().receive_response():
                if self.reject:
                    message.structured_output["ops"].append(
                        {"op": "add", "path": "/12", "value": 0}
                    )
                yield message

    monkeypatch.setattr(agents, "ClaudeSDKClient", Recording)
    _, reader, _ = project
    cid, task = await start(project, Sequenced())
    await task
    change = reader.change(cid)
    assert change.outcome == "completed"
    assert json.loads((reader.root / change.artifact).read_text()) == {"size": 336}
    attempts = attempts_for(reader, cid)
    rejected = attempts[-1]["prompt"]
    assert "invalid binding" in rejected and "rejected (2 operations)" in rejected
    if prior_batch:
        assert "applied (1 operation)" in attempts[1]["prompt"]
        assert "template example with batch 1" in rejected
        assert ["/12"] in prompt_data(rejected)
    else:
        assert "template example only" in rejected
        assert ["/size", "/12"] in prompt_data(rejected)


@pytest.mark.asyncio
async def test_reasoning_settings_are_optional_and_role_specific(project, monkeypatch):
    from loam.adapter import AgentAssignment
    from loam.models import Adapter as Identity
    from loam.models import Observation
    from loam.storage import now

    options = []

    class Capture(Builder):
        async def query(self, prompt):
            options.append((self.options.thinking, self.options.effort))

    monkeypatch.setattr(agents, "ClaudeSDKClient", Capture)
    _, reader, _ = project
    record = Observation(id="o1", adapter=Identity(name="example"), accepted_at=now())
    facility = agents.Facility(reader.root, record, "model", {}, asyncio.Event())
    for key in (
        "LOAM_BUILDER_THINKING",
        "LOAM_BUILDER_EFFORT",
        "LOAM_JUDGE_THINKING",
        "LOAM_JUDGE_EFFORT",
    ):
        monkeypatch.delenv(key, raising=False)
    for role in ("builder", "image-judge"):
        await facility.commission(AgentAssignment(role, "task", [], [], {}))
    monkeypatch.setenv("LOAM_BUILDER_THINKING", '{"type":"enabled","budget_tokens":2048}')
    monkeypatch.setenv("LOAM_BUILDER_EFFORT", "high")
    monkeypatch.setenv("LOAM_JUDGE_THINKING", '{"type":"disabled"}')
    monkeypatch.setenv("LOAM_JUDGE_EFFORT", "low")
    for role in ("builder", "image-judge"):
        await facility.commission(AgentAssignment(role, "task", [], [], {}))
    assert options == [
        (None, None),
        (None, None),
        ({"type": "enabled", "budget_tokens": 2048}, "high"),
        ({"type": "disabled"}, "low"),
    ]


@pytest.mark.asyncio
async def test_builder_can_borrow_from_named_reference_without_replacing_parent(
    project, monkeypatch
):
    _, reader, _ = project
    parent, task = await start(project, Adapter(), controls={"original": True})
    await task
    ref, task = await start(project, Adapter(), controls={"donor": True})
    await task
    donor = reader.change(ref)
    donor.summary = "Red kite"
    write(reader.root, donor)
    (reader.root / donor.artifact).write_text('{"size":128,"color":"red"}')
    image = reader.root / "photo.png"
    Image.new("RGB", (4, 3)).save(image)
    movie = reader.root / "disguised.png"
    movie.write_bytes(b"\0\0\0\x18ftypmp42")
    schema = {
        "type": "object",
        "properties": {"policy": {"type": "string"}},
        "additionalProperties": False,
    }

    class ReadReference(Builder):
        async def query(self, prompt):
            assert self.options.output_format["schema"]["properties"]["controls"] == schema
            [message] = [msg async for msg in prompt]
            label, content, task = message["message"]["content"]
            assert "photo.png" in label["text"]
            assert base64.b64decode(content["source"]["data"]) == image.read_bytes()
            assert "ref1" in task["text"] and "Red kite" in task["text"] and ref not in task["text"]
            data = prompt_data(task["text"])
            assert {"original": True} in data and {"policy": "fixed"} in data
            assert {"photo.png": "photo.png", "movie": "disguised.png"} in data
            assert ["movie"] in data
            read = self.options.mcp_servers["loam"]["read_reference"]
            response = await read.handler({"name": "ref1"})
            assert json.loads(response["content"][0]["text"])["color"] == "red"

    class Edit(Adapter):
        def must_keep(self, requested, basis):
            return {"original": basis.controls["original"]}

        def equipment(self, settings):
            return [{"effect": "edit", "controls_schema": schema}]

        async def apply_edits(self, ctx, candidate, edits, controls, changes, basis):
            assert candidate.read_text() == basis.artifact.read_text()
            assert controls == basis.controls and controls["original"]
            return controls, []

    monkeypatch.setattr(agents, "ClaudeSDKClient", ReadReference)
    cid, task = await start(
        project,
        Edit(),
        parent=parent,
        references=[ref],
        inputs={
            "photo.png": {"location": "project", "path": "photo.png"},
            "movie": {"location": "project", "path": movie.name},
        },
    )
    await task
    assert reader.change(cid).outcome == "completed"


@pytest.mark.asyncio
async def test_live_roots_follow_correction_and_scoring_without_changing_stop(project, monkeypatch):

    allow_reply = asyncio.Event()
    scoring = asyncio.Event()
    executing = asyncio.Event()
    complete = asyncio.Event()

    class SlowBuilder(Builder):
        async def receive_response(self):
            await allow_reply.wait()
            yield SystemMessage("init", {"tools": ["mcp__loam__start_from"]})
            yield AssistantMessage(
                [
                    ToolUseBlock("t", "mcp__loam__start_from", {"name": "private path"}),
                    ToolUseBlock("u", "mcp__loam__private_tool", {}),
                    ToolUseBlock("v", "private_identifier", {}),
                    ToolUseBlock("w", "mcp__other__start_from", {}),
                ],
                "local",
            )
            yield UserMessage([ToolResultBlock("t", "private result")])
            async for message in super().receive_response():
                yield message

    class Render(Adapter):
        async def execute(self, ctx, assignment, report):
            if json.loads(assignment.artifact.read_text())["size"] == 377:
                await report.finished(
                    1, "failed", {}, [Diagnostic(category="candidate", message="unsupported size")]
                )
            elif assignment.first_number == 1:
                await report.finished(1, "completed", {}, [])
                await ctx.stop.wait()
            else:
                await report.progress(2, "queued")
                ctx.queued(True)
                await report.progress(2, "unavailable")
                executing.set()
                await complete.wait()
                ctx.queued(False)
                await report.finished(2, "completed", {}, [])
            return ExecutionResult()

        async def observe(self, ctx, questions, subjects, report):
            scoring.set()
            await ctx.stop.wait()

    engine, reader, reviews = project
    monkeypatch.setattr(agents, "ClaudeSDKClient", SlowBuilder)
    adapter = Render()
    feed = engine.feeds[reader.root]
    messages = feed.messages()

    async def wait_for(item_id, reason):
        async for message in messages:
            if isinstance(message, Activity):
                for item in message.items:
                    if item.id == item_id and item.wait == reason:
                        return item
        pytest.fail("Disconnected before the expected wait")

    async with asyncio.timeout(4):
        assert not (await anext(messages)).items
        cid, task = await start(
            project,
            adapter,
            execution={"count": 2},
            rubric={"questions": [{"id": "q", "measurement": "label"}]},
        )
        other, sibling = await start(project, adapter)
        queued = await wait_for(other, "model")
        assert queued.state == "queued" and queued.root == other
        live = {i.id: i for i in feed.snapshot().items}
        assert live[cid].state == "active" and live[cid].wait is None
        assert live[cid].source == "Agents" and live[cid].attempt == 1
        allow_reply.set()
        await scoring.wait()
        await sibling
        [run] = reader.runs(cid)
        [obs] = reader.observations(change=cid)
        snapshot = feed.snapshot()
        assert {i.id for i in snapshot.items} == {run.id, obs.id}
        assert all(i.root == cid and i.accepted_at == live[cid].accepted_at for i in snapshot.items)
        assert any(e.kind == "correction" and e.root == cid for e in snapshot.history)
        labels = [e.label for e in snapshot.history if e.kind == "tool"]
        assert any("start_from" in label for label in labels)
        assert any("unavailable" in label.lower() for label in labels)
        assert any(e.kind == "usage" for e in snapshot.history)
        assert reader.change(cid).usage[0].input_tokens == 3
        payload = snapshot.model_dump_json()
        assert "unsupported size" not in payload and "private" not in payload
        request = {"change": cid, "execution": {"count": 1, "scoring": "none"}}
        later = (await engine.submit(reader, adapter, "execute", request, reviews))["id"]
        independent = engine.jobs[reader.root, later].task
        waiting = await wait_for(later, "execution")
        assert waiting.root == later and waiting.change_id == cid
        await messages.aclose()
        assert (await engine.stop(reader.root, run.id))["signaled"] == [run.id]
        await executing.wait()
        live = {i.id: i for i in feed.snapshot().items}
        assert live[later].wait == "target" and live[obs.id].state == "active"
        assert (await engine.stop(reader.root, cid))["signaled"] == [obs.id]
        complete.set()
        await asyncio.gather(task, independent)
        assert not feed.snapshot().items
        assert reader.run(later).outcome == "completed"
        assert reader.run(run.id).outcome == "stopped"


@pytest.mark.asyncio
async def test_inherited_unknown_measurement_survives_with_unavailable_evidence(project):
    from loam.client import Refused
    from loam.models import Question

    class Render(Adapter):
        def describe(self):
            flag = Question(id="flag", measurement="flag", type="boolean")
            return {
                "revision": "1",
                "methods": [
                    {
                        "name": "checks",
                        "scope": "sample",
                        "parameters": [],
                        "outputs": [flag.model_dump()],
                    }
                ],
            }

        async def execute(self, ctx, assignment, report):
            await report.finished(1, "completed", {}, [])
            return ExecutionResult()

    adapter = Render()
    _, reader, _ = project
    question = {"id": "q", "measurement": "flag", "type": "boolean", "parameters": {"bad": 1}}
    rubric = {
        "questions": [question],
        "summaries": [{"id": "s", "operation": "fraction", "question": "q"}],
    }
    with pytest.raises(Refused) as caught:
        await start(project, adapter, rubric=rubric)
    assert caught.value.errors[0]["field"] == "rubric.questions.0.parameters.bad"
    question["measurement"] = "retired"
    parent, task = await start(project, adapter, rubric=rubric)
    await task
    engine, _, reviews = project
    request = {
        "parent": parent,
        "execution": {"count": 1},
        "source": {"kind": "edits", "edits": [{"value": 128}]},
    }
    child = (await engine.submit(reader, adapter, "change", request, reviews))["id"]
    await engine.jobs[reader.root, child].task
    [obs] = reader.observations(change=child)
    assert obs.outcome == "completed" and obs.rubric == reader.change(parent).rubric
    assert obs.rubric.summaries[0].predicate.value is True
    [answer] = obs.answers
    assert answer.unavailable and "retired" in answer.unavailable
    result = reader.summarize(obs.rubric, "s", obs.subjects, [answer.id])
    assert result.value is None and result.missing == 1


@pytest.mark.asyncio
async def test_editable_copy_binds_construction_inputs_overlaid_by_initial_execution(project):
    from loam.client import Refused
    from loam.models import ExecutionSpec, PathRef, Run

    class Copying(Adapter):
        async def editable_copy(self, ctx, artifact, companions, controls):
            if not ctx.inputs["photo"].exists():
                raise ValueError("Missing photo")
            ctx.write_paths[0].write_bytes(
                ctx.inputs["photo"].read_bytes() + ctx.inputs["mask"].read_bytes()
            )
            return []

    def ref(folder):
        path = reader.root / folder / "input.png"
        path.parent.mkdir()
        path.write_bytes(folder.encode())
        return PathRef(location="project", path=f"{folder}/input.png")

    _, reader, reviews = project
    adapter = Copying()
    cid, task = await start(project, adapter)
    await task
    change = reader.change(cid)
    change.submission.inputs = {"photo": ref("original"), "mask": ref("mask")}
    change.submission.execution = ExecutionSpec(inputs={"photo": ref("override")})
    write(reader.root, change)
    write(
        reader.root,
        Run(
            id="later",
            change=cid,
            adapter=change.adapter,
            accepted_at=change.ended_at,
            origin="execute",
            inputs={"photo": ref("later")},
        ),
    )
    destination = reader.root / "copy" / "workflow.json"
    await reviews.editable_copy(reader.root, adapter, {}, reader.change(cid), destination)
    assert destination.read_bytes() == b"overridemask"
    destination.write_bytes(b"operator edit")
    with pytest.raises(Refused):
        await reviews.editable_copy(reader.root, adapter, {}, change, destination)
    assert destination.read_bytes() == b"operator edit"
    (reader.root / "override/input.png").unlink()
    with pytest.raises(Refused, match="Missing photo"):
        await reviews.editable_copy(
            reader.root, adapter, {}, change, destination.with_name("second.json")
        )


@pytest.mark.asyncio
async def test_stopping_an_observation_waiting_for_model_capacity_leaves_the_holder_alone(project):
    from loam.adapter import AgentAssignment
    from loam.models import Method

    holding, release = asyncio.Event(), asyncio.Event()
    commissioned: list[str] = []

    class Judged(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.finished(1, "completed", {}, [])
            return ExecutionResult()

        async def observe(self, ctx, questions, subjects, report):
            await ctx.agents.commission(AgentAssignment("judge", "look", [], [], {}))
            for subject in subjects:
                await report.answer(subject.subject, questions[0].id, {"value": 1}, Method())

    async def hold(self, assignment):
        commissioned.append(assignment.role)
        holding.set()
        await release.wait()
        return {}

    engine, reader, reviews = project
    adapter = Judged()
    cid, task = await start(project, adapter, execution={"count": 1, "scoring": "none"})
    await task
    [run] = reader.runs(cid)
    question = {"id": "q", "scope": "run", "measurement": "m", "type": "integer"}
    request = {"subjects": [{"kind": "run", "id": run.id}], "rubric": {"questions": [question]}}

    async def observe():
        oid = (await engine.submit(reader, adapter, "observe", request, reviews))["id"]
        return oid, engine.jobs[reader.root, oid].task

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agents.Facility, "commission", hold)
        async with asyncio.timeout(4):
            first, first_task = await observe()
            await holding.wait()
            messages = engine.feeds[reader.root].messages()
            await anext(messages)
            second, second_task = await observe()
            async for message in messages:
                if isinstance(message, Activity) and any(
                    i.id == second and i.wait == "model" for i in message.items
                ):
                    break
            else:
                pytest.fail("No model-capacity wait reached the subscriber")
            await messages.aclose()
            assert (await engine.stop(reader.root, second))["signaled"] == [second]
            await second_task
            assert reader.observation(second).outcome == "stopped"
            assert not first_task.done()
            release.set()
            await first_task
            third, third_task = await observe()
            await third_task
    assert reader.observation(first).outcome == "completed"
    assert [a.value for a in reader.observation(first).answers] == [1]
    assert reader.observation(second).answers == []
    assert reader.observation(second).usage == []
    assert reader.observation(third).outcome == "completed"
    assert commissioned == ["judge", "judge"]


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_builder_sees_effective_workflow_when_inspection_succeeds(
    project, monkeypatch, available
):
    _, reader, _ = project
    parent, task = await start(project, Adapter(), controls={"unit": "px"})
    await task
    inspected = []
    messages = []

    class Inspectable(Adapter):
        async def inspect_workflow(self, settings, graph, controls, inputs):
            inspected.append((graph, controls, inputs))
            if not available:
                raise RuntimeError("offline")
            return "size in pixels"

        async def execute(self, ctx, assignment, report):
            await report.finished(1, "completed", {}, [])
            return ExecutionResult()

    class Capture(Builder):
        async def query(self, prompt):
            messages.append(prompt)

    def file(name):
        path = reader.root / "private" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(name)
        return {"location": "project", "path": f"private/{name}"}

    monkeypatch.setattr(agents, "ClaudeSDKClient", Capture)
    child, task = await start(
        project,
        Inspectable(),
        parent=parent,
        inputs={"primary": file("original"), "extra": [file("a"), file("b")]},
        execution={"count": 1, "inputs": {"primary": file("replacement")}},
    )
    await task
    assert reader.change(child).outcome == "completed"
    assert inspected == [
        (
            {"size": 377},
            {"unit": "px", "policy": "fixed"},
            {"primary": "replacement", "extra": ["a", "b"]},
        )
    ]
    [prompt] = messages
    assert {"size": 377} in prompt_data(prompt) and "private/" not in prompt
    assert ("size in pixels" in prompt) == available


@pytest.mark.asyncio
async def test_shared_files_survive_correction_reopen_and_stop_without_directory_discovery(project):
    from loam.models import Subject
    from loam.scoring import evidence

    engine, reader, reviews = project
    root = reader.root
    output = root / "shared"
    output.mkdir()
    discarded = output / "discarded"
    kept = output / "kept"
    late = output / "late"
    (output / "manual").write_text("manual")
    outside = Path(__file__).resolve()
    escape = output / "escape"
    escape.symlink_to(outside)

    class Shared(Adapter):
        async def execute(self, ctx, assignment, report):
            assert ctx.project_root == root
            if not discarded.exists():
                discarded.write_text("discarded")
                await report.output(1, discarded, "text/plain")
                await report.finished(
                    1, "failed", {}, [Diagnostic(category="candidate", message="unsupported size")]
                )
            elif not kept.exists():
                assert assignment.prior_outputs == {discarded}
                with pytest.raises(ValueError):
                    await report.output(1, escape, "text/plain")
                with pytest.raises(ValueError):
                    await report.output(1, discarded, "text/plain")
                kept.write_text("accepted")
                await report.output(1, kept, "text/plain")
                await report.finished(1, "completed", {}, [])
            else:
                assert assignment.prior_outputs == {discarded, kept}
                await engine.stop(root, report.record_id)
                late.write_text("late")
                await report.late(2, late)
            return ExecutionResult()

    cid, task = await start(project, Shared(), execution={"count": 1})
    await task
    [first] = reader.runs(cid)
    assert first.outcome == "completed"
    [original] = first.outputs
    assert original.path == "shared/kept"
    moved = root / "moved"
    moved.mkdir()
    for name in ("shared", "changes", "project.json"):
        (root / name).rename(moved / name)
    root = moved
    reader = Reader(root)
    discarded, kept, late = (root / "shared" / p.name for p in (discarded, kept, late))
    second = (
        await engine.submit(
            reader, Shared(), "execute", {"change": cid, "execution": {"count": 1}}, reviews
        )
    )["id"]
    await engine.jobs[root, second].task
    assert reader.run(second).outcome == "stopped"
    assert reader.run(second).samples == []
    assert reader.files(second).recorded == []
    assert reader.files(second).unrecorded == ["shared/late"]
    assert reader.files(first.id).unrecorded == []
    assert not list(root.glob("changes/*/runs/*/outputs"))
    reopened = Reader(moved)
    subject = Subject(kind="output", id=original.id)
    assert evidence(reopened, subject).files == [moved / original.path]
    (moved / original.path).unlink()
    (moved / original.path).symlink_to(discarded)
    assert reopened.files(first.id).missing == [original.id]
    assert evidence(reopened, subject).files == []


@pytest.mark.asyncio
async def test_review_files_stay_in_their_project_until_discard_or_restart(tmp_path):
    from loam.adapter import Prepared

    entered = asyncio.Event()
    release = asyncio.Event()

    class Capture(Adapter):
        async def prepare(self, ctx, source, basis):
            artifact = ctx.write_paths[0] / "graph.json"
            artifact.write_text(source.read_text())
            if not entered.is_set():
                entered.set()
                await release.wait()
            return Prepared(artifact)

    async def prepare(store, name):
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        source = root / "source.json"
        source.write_text(name)
        review = await store.prepare(root, Capture(), {}, {"path": source.name}, None)
        assert review["artifact"].is_relative_to(root / ".loam" / "reviews")
        return review

    store = ReviewStore()
    pending = asyncio.create_task(prepare(store, "one"))
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = await prepare(store, "one")
    release.set()
    first = await pending
    assert first["artifact"].read_text() == "one"
    other = await prepare(store, "two")
    store.discard(tmp_path / "one", first["handle"])
    assert not first["artifact"].exists()
    assert second["artifact"].read_text() == "one"
    assert other["artifact"].read_text() == "two"

    fresh = await prepare(ReviewStore(), "one")
    assert not second["artifact"].exists()
    assert fresh["artifact"].read_text() == "one"
    assert other["artifact"].read_text() == "two"


@pytest.mark.asyncio
async def test_failed_and_unresolved_preparations_release_partial_files(project):
    from loam.adapter import Prepared

    class Incomplete(Adapter):
        async def prepare(self, ctx, source, basis):
            (ctx.write_paths[0] / "partial.json").write_text("private")
            if ctx.settings.get("fail"):
                raise OSError("no space")
            return Prepared(None, unresolved=[{"field": "source.path", "message": "invalid"}])

    _, reader, store = project
    root = reader.root
    source = {"path": "example.json"}
    review = await store.prepare(root, Incomplete(), {}, source, None)
    assert not review["handle"]
    assert not list(root.rglob("partial.json"))
    with pytest.raises(OSError, match="no space"):
        await store.prepare(root, Incomplete(), {"fail": True}, source, None)
    assert not list(root.rglob("partial.json"))


@pytest.mark.asyncio
async def test_linked_review_directory_cannot_write_or_sweep_another_project(tmp_path):
    from loam.client import Refused

    other = tmp_path / "other"
    retained = other / ("a" * 32) / "graph.json"
    retained.parent.mkdir(parents=True)
    retained.write_text("{}")
    root = tmp_path / "project"
    (root / ".loam").mkdir(parents=True)
    (root / ".loam" / "reviews").symlink_to(other)
    with pytest.raises(Refused, match="Review scratch"):
        await ReviewStore().prepare(root, Adapter(), {}, {"path": str(retained)}, None)
    assert retained.read_text() == "{}"


@pytest.mark.asyncio
async def test_relative_review_reuses_one_original_and_snapshots_layout_on_retry(project):
    from loam.adapter import Companion, Prepared
    from loam.client import Refused

    engine, reader, reviews = project
    root = reader.root
    preview = root / "preview.png"
    preview.write_bytes(b"original")

    class Capture(Adapter):
        async def prepare(self, ctx, source, basis):
            assert ctx.project_root == root and source == preview
            artifact = ctx.write_paths[0] / "graph.json"
            artifact.write_text("{}")
            layout = ctx.write_paths[0] / "layout.json"
            layout.write_text("layout")
            return Prepared(
                artifact,
                companions=[
                    Companion("reference_image", source, shared=True),
                    Companion("layout", layout),
                ],
            )

    with pytest.raises(Refused):
        await reviews.prepare(root, Capture(), {}, {"path": "../preview.png"}, None)
    source = {"path": "preview.png"}
    layouts = []
    for _ in range(2):
        review = await reviews.prepare(root, Capture(), {}, source, None)
        request = {"source": {"kind": "import", "handle": review["handle"]}}
        cid = (await engine.submit(reader, Capture(), "change", request, reviews))["id"]
        assert not list((root / ".loam" / "reviews").rglob("graph.json"))
        await engine.jobs[root, cid].task
        change = reader.change(cid)
        assert change.outcome == "completed"
        image, layout = change.companions
        assert image.path == "preview.png"
        assert (root / layout.path).read_text() == "layout"
        layouts.append(layout.path)
        source = {"submission_of": cid}
    assert layouts[0] != layouts[1]
    assert list(root.rglob("*.png")) == [preview]


@pytest.mark.asyncio
async def test_isolated_writer_scores_valid_question_despite_escaping_reference(project):
    from loam.models import Method

    _, reader, _ = project
    (reader.root / "escape").symlink_to(Path(__file__).resolve())
    (reader.root / "reference").write_text("same")

    class Local(Adapter):
        async def execute(self, ctx, assignment, report):
            assignment.outputs_dir.mkdir()
            output = assignment.outputs_dir / "answer"
            output.write_text("same")
            await report.output(1, output, "text/plain")
            await report.finished(1, "completed", {}, [])
            return ExecutionResult()

        async def observe(self, ctx, questions, subjects, report):
            [question] = questions
            [item] = subjects
            reference = Path(question.parameters["reference"])
            assert reference.read_text() == item.files[0].read_text()
            await report.answer(item.subject, question.id, {"value": "equal"}, Method())

    questions = [
        {
            "id": name,
            "measurement": "compare",
            "scope": "output",
            "parameters": {"reference": {"location": "project", "path": name}},
        }
        for name in ("reference", "escape")
    ]
    cid, task = await start(
        project, Local(), execution={"count": 1}, rubric={"questions": questions}
    )
    await task
    [run] = reader.runs(cid)
    assert reader.files(run.id).missing == []
    [obs] = reader.observations()
    answers = {a.question: a for a in obs.answers}
    assert answers["reference"].value == "equal"
    assert answers["escape"].unavailable


@pytest.mark.parametrize("bad", ["not-a-list", [1], ["../other"], ["/absolute"], ["."]])
def test_invalid_superseded_paths_cannot_enter_execution_history(bad):
    with pytest.raises(ValueError):
        Diagnostic(category="candidate", details={"superseded_paths": bad})


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [False, True])
async def test_dispatched_construction_settles_late_evidence_on_stop_or_expiry(project, expire):
    dispatched = asyncio.Event()

    class Pending(Adapter):
        async def execute(self, ctx, assignment, report):
            await report.submitted(1, {"prompt_id": "known"})
            if not expire:
                ctx.queued(True)
            dispatched.set()
            await ctx.stop.wait()
            ctx.queued(False)
            late = ctx.project_root / "late"
            late.write_text("unscored")
            await report.late(1, late)
            return ExecutionResult()

    engine, reader, _ = project
    cid, task = await start(project, Pending(), execution={"count": 1})
    async with asyncio.timeout(3):
        await dispatched.wait()
        if expire:
            engine.jobs[reader.root, cid].limits["seconds"] = 0
        else:
            assert (await engine.stop(reader.root, cid))["signaled"] == [cid]
        await task
    [run] = reader.runs(cid)
    assert run.outcome == ("failed" if expire else "stopped")
    assert reader.change(cid).outcome == ("completed" if expire else "stopped")
    assert run.settings["unrealized_submissions"]["1"] == {"prompt_id": "known"}
    assert run.samples == [] and run.outputs == []
    assert reader.files(run.id).unrecorded == ["late"]
    if expire:
        assert run.diagnostics[-1].category == "limit"


@pytest.mark.asyncio
async def test_read_tool_limits_media_and_unassigned_files(project, monkeypatch):
    from loam.adapter import AgentAssignment
    from loam.models import Adapter as Identity
    from loam.models import Observation
    from loam.storage import now

    _, reader, _ = project
    text = reader.root / "description"
    text.write_text("assigned")
    movie = reader.root / "clip.txt"
    movie.write_bytes(b"\0\0\0\x18ftypmp42")
    decisions = []

    class Inspect(Builder):
        async def query(self, prompt):
            hook = self.options.hooks["PreToolUse"][0].hooks[0]
            for path in (text, movie, reader.root / "project.json"):
                event = {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Read",
                    "tool_input": {"file_path": str(path)},
                }
                result = await hook(event, None, {})
                decisions.append(result["hookSpecificOutput"]["permissionDecision"])

    monkeypatch.setattr(agents, "ClaudeSDKClient", Inspect)
    observation = Observation(id="o1", adapter=Identity(name="example"), accepted_at=now())
    facility = agents.Facility(reader.root, observation, "judge", {}, asyncio.Event())
    await facility.commission(AgentAssignment("review", "Read", [text, movie], [], {}))
    assert decisions == ["allow", "deny", "deny"]

    class ReadImage(Builder):
        async def query(self, prompt):
            async for _ in prompt:
                pytest.fail("An unsupported movie reached the image transport")

    monkeypatch.setattr(agents, "ClaudeSDKClient", ReadImage)
    with pytest.raises(agents.AgentInfrastructure, match="still"):
        await facility.commission(
            AgentAssignment("review", "Inspect", [], [], {}, images=[("Movie", movie)])
        )


@pytest.mark.asyncio
async def test_mixed_run_preserves_survivors_and_independent_answers(project):
    from dataclasses import asdict

    from loam.adapter import MediaFacts, MediaSaver
    from loam.models import Method

    class Mixed(Adapter):
        async def execute(self, ctx, assignment, report):
            # Simulate already verified adapter deliveries, including a failed
            # draw before the first completion and a wholly cached final prompt.
            routes = [asdict(MediaSaver("3", "video")), asdict(MediaSaver("4", "image"))]
            video = MediaFacts("video", "video/mp4", duration_seconds=2.0)
            still = MediaFacts("image", "image/png")
            cases = [
                ({"a.png": still}, "3"),
                ({"b.mp4": video, "b.png": still, "c.png": still}, None),
                ({"d.mp4": video}, "4"),
                ({}, "3"),
            ]
            for draw, (files, missing) in enumerate(cases, 1):
                await report.submitted(draw, {"savers": routes})
                for name, facts in files.items():
                    path = ctx.project_root / name
                    path.write_bytes(b"reported by adapter")
                    await report.output(draw, path, facts.media_type)
                errors = []
                if missing:
                    errors.append(
                        Diagnostic(
                            category="other",
                            message="Missing required saver",
                            details={"node": missing},
                        )
                    )
                media = {name: asdict(facts) for name, facts in files.items()}
                await report.finished(
                    draw, "failed" if errors else "completed", {"media": media}, errors
                )
            await report.submitted(5, {"savers": routes})
            return ExecutionResult(limitation="Cached repeat")

        async def observe(self, ctx, questions, subjects, report):
            for item in subjects:
                movie = item.facts["media_type"] == "video/mp4"
                answer = {"unavailable": "Still only"} if movie else {"value": 0}
                await report.answer(item.subject, "width", answer, Method())

    _, reader, _ = project
    q = {"id": "width", "scope": "output", "measurement": "width", "type": "integer"}
    cid, task = await start(project, Mixed(), execution={"count": 5}, rubric={"questions": [q]})
    await task
    reopened = Reader(reader.root)
    [run] = reopened.runs(cid)
    assert run.outcome == "completed"
    assert [s.outcome for s in run.samples] == ["failed", "completed", "failed", "failed"]
    assert run.samples[1].facts["media"]["b.mp4"]["duration_seconds"] == 2.0
    assert (
        run.settings["unrealized_submissions"]["5"]["savers"] == run.samples[0].submitted["savers"]
    )
    assert [d.details["node"] for d in run.diagnostics] == ["3", "4", "3"]
    [obs] = reopened.observations()
    assert obs.outcome == "completed"
    assert sorted(a.subject.id for a in obs.answers) == sorted(o.id for o in run.outputs)
    answers = {a.subject.id: a for a in obs.answers}
    assert [answers[o.id].value for o in run.outputs] == [0, None, 0, 0, None]
    assert [a.unavailable for a in obs.answers if a.value is None] == ["Still only"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool, source",
    [
        ("start_from", "template"),
        ("read_reference", "artifact"),
        ("start_from", "artifact"),
        ("start_from", "controls"),
    ],
)
async def test_blocked_builder_read_leaves_event_loop_available(project, monkeypatch, tool, source):
    engine, reader, _ = project
    donor_id, setup = await start(project, Adapter(), controls={"donor": True})
    await setup
    donor = reader.change(donor_id)
    blocked = {
        "template": Adapter.template,
        "artifact": reader.root / donor.artifact,
        "controls": reader.root / donor.controls,
    }[source]
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Gate()
    original = Path.open

    def delayed_open(path, *args, **kwargs):
        if path == blocked:
            loop.call_soon_threadsafe(started.set)
            if not release.wait(3):
                raise TimeoutError("Builder read blocked the loop")
        return original(path, *args, **kwargs)

    class Borrow(Builder):
        async def query(self, prompt):
            handler = self.options.mcp_servers["loam"][tool].handler
            name = "example" if source == "template" else "ref1"
            with monkeypatch.context() as patch:
                patch.setattr(Path, "open", delayed_open)
                response = await handler({"name": name})
            assert json.loads(response["content"][0]["text"]) == (
                {} if source == "template" else {"size": 377}
            )
            if tool == "read_reference":
                await super().query(prompt)

    monkeypatch.setattr(agents, "ClaudeSDKClient", Borrow)
    cid, task = await start(project, Adapter(), references=[donor_id])
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert engine.activity(reader.root)[0]["id"] == cid
    finally:
        release.set()
    await task
    change = reader.change(cid)
    assert change.outcome == "completed"
    controls = json.loads((reader.root / change.controls).read_text())
    assert ("donor" in controls) == (tool == "start_from" and source != "template")


@pytest.mark.asyncio
async def test_allowance_counts_edits_and_scoring_after_model_waits(project, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from loam import job as job_module
    from loam.adapter import AgentAssignment
    from loam.models import Method

    elapsed = 0
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(job_module, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(
        job_module,
        "datetime",
        SimpleNamespace(
            now=lambda tz: origin + timedelta(seconds=elapsed), fromisoformat=datetime.fromisoformat
        ),
    )
    engine, reader, _ = project
    engine.configure({"models": {"builder": "shared", "judge": "shared"}})
    capacity = asyncio.Semaphore(1)
    engine.slots["agents_per_model", "shared"] = capacity
    deadlines = []

    class TimedBuilder(Builder):
        async def receive_response(self):
            nonlocal elapsed
            elapsed += 5
            async for response in super().receive_response():
                yield response

    async def judge(self, assignment):
        nonlocal elapsed
        elapsed += 3
        return {}

    class TimedAdapter(Adapter):
        async def apply_edits(self, ctx, *args, **kwargs):
            nonlocal elapsed
            deadlines.append(ctx.deadline)
            elapsed += 7
            return await super().apply_edits(ctx, *args, **kwargs)

        async def execute(self, ctx, assignment, report):
            await capacity.acquire()
            await report.finished(1, "completed", {}, [])
            return ExecutionResult()

        async def observe(self, ctx, questions, subjects, report):
            nonlocal elapsed
            await ctx.agents.commission(AgentAssignment("judge", "look", [], [], {}))
            deadlines.append(ctx.deadline)
            elapsed += 4
            await report.answer(subjects[0].subject, questions[0].id, {"value": True}, Method())

    monkeypatch.setattr(agents, "ClaudeSDKClient", TimedBuilder)
    monkeypatch.setattr(agents.Facility, "commission", judge)
    question = {"id": "done", "scope": "run", "measurement": "done", "type": "boolean"}
    await capacity.acquire()
    cid, task = await start(
        project,
        TimedAdapter(),
        execution={"count": 1},
        rubric={"questions": [question]},
        limits={"seconds": 100},
    )
    job = engine.jobs[reader.root, cid]
    messages = engine.feeds[reader.root].messages()
    async with asyncio.timeout(4):
        for remaining in (100, 88):
            async for message in messages:
                if isinstance(message, Activity) and any(i.wait == "model" for i in message.items):
                    break
            elapsed += 20
            assert job.remaining() == remaining
            capacity.release()
        await task
    await messages.aclose()
    [obs] = reader.observations(change=cid)
    assert obs.outcome == "completed"
    assert job.remaining() == 81
    assert deadlines == [origin + timedelta(seconds=s) for s in (120, 140)]
