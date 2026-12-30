# Loam

Loam commissions changes, executions and observations through a local service. Its [reader](docs/contracts/loam-project-and-inspection.md) works offline without an adapter, optimizer or model. See the [product requirements](docs/PRD.md) and [architecture](docs/architecture.md).

## Try the reader

Use Python 3.12 or 3.13 and uv. From this checkout, run `uv sync --frozen`. The following example works with `uv run python` in the checkout. It summarizes three samples in a [synthetic project](docs/contracts/examples/README.md).

```python
from loam.models import Subject
from loam.reader import Reader

r = Reader("docs/contracts/examples/program")
o = r.observation("o1")
subs = [Subject(kind="sample", id=i) for i in ("s1", "s2", "s3")]
result = r.summarize(o.rubric, "median", subs, ["a1", "a2", "a3"])
print(result.value, result.available, result.total)  # 2.0 2 3
```

## Reader API

By default, record lookups read the current files. Use `Reader(directory, snapshot=True)` for repeated lookups within one projection. Call `refresh()` to reload the manifest and clear cached records and issues. Changes, runs and observations sort newest first by `accepted_at`, then by ascending ID.

| Call | Returns |
| --- | --- |
| `Reader(dir)` | Reader with absolute `root` and `project` manifest. Opening or refreshing raises `ReaderError` (`missing_file` / `invalid_record`) for an absent or unreadable manifest |
| `changes()`, `roots()`, `change(id)` | `list[Change]`, `list[Change]`, `Change` |
| `parent(id)`, `references(id)`, `children(id)`, `descendants(id)`, `lineage(id)` | `Change \| None`, `list[Change]`. `lineage` is tip → root over parent links only |
| `has_artifact(id)`, `eligible_basis(id)` | `bool` for file presence and eligibility as a parent, respectively |
| `submission(id)` | `Request` (parent, references, rubric, submission) |
| `construction(id)` | `Construction` (artifact, controls, companions, diff, corrections, diagnostics, `missing` paths) |
| `runs(change)`, `run(id)` | `list[Run]`, `Run` |
| `sample(id)`, `output(id)`, `sample_run(id)`, `output_run(id)` | `Sample`, `Output`, owning `Run` |
| `submitted_file(sample_id)` | `Resolved` for the recorded submission filename in the owning run. Check `present` before reading. |
| `resolve(path)`, `files(run)` | `Resolved` (presence), `Files` (`recorded`, `missing` output IDs, `unrecorded` paths) |
| `observations(change=None, run=None, subjects=None)` | `list[Observation]`, each once. All filters must match. Change/run match contained subjects and requests whose `source_run` is that run |
| `observation(id)`, `answer(id)`, `answer_observation(id)` | `Observation`, `Answer`, owning `Observation` |
| `Reader.match(q1, q2)` | `bool` for equality of every `Question` field except `id`, and except `text` when the method is `measure` |
| `Reader.match_summary(a, b)` | Compare reductions after matching their questions. |
| `latest(question, subjects, observations=None)` | `list[Answer]` with one available answer per subject, greatest `at`, ties to the greatest answer ID |
| `newer_unavailable(question, subjects, observations=None)` | unavailable answers newer than the selected one |
| `summarize(rubric, summary, subjects, answers)` | `Summarized` with `answer_ids`, `contributing_ids`, `total`, `available`, `missing`, `value` |

`summary` is a summary ID in `rubric` (or a `Summary` whose ID selects that definition). `answers` are answer IDs.
Unknown IDs, mismatched definitions, subjects outside scope and several answers
for one subject raise `ReaderError`. `ReaderError` carries `kind`
(`unknown_id`, `invalid_record`, `broken_link`, `missing_file`), `reason`, `id`
and `path`. Unreadable records found while listing are skipped and collected in
`Reader.problems` (cleared on refresh). Supplying observation IDs restricts latest-answer selection to those records.

## Running the service

Run `uv run loam-serve` from this checkout for the standalone service. Domain work requires the adapter installed in the same Python environment. With sibling Loam and [comfy-opt](../comfy-opt/README.md) checkouts, run `uv sync --frozen` and `uv run loam-serve` **from comfy-opt** to include both. The adapter uses the project's configured ComfyUI. Start that target separately or use the Studio launcher.

Use a single service for a given set of projects. Check `GET /status` for available adapters and any discovery errors before starting work. The service binds to `127.0.0.1` on port 8771 by default. To change ports, set `LOAM_URL` to the same loopback URL in the service and its callers.

`loam.client.Client()` uses async methods named in
[Contract 3](docs/contracts/loam-service.md). Supply absolute project paths
as strings and pass ordinary JSON dictionaries. The client raises
`loam.client.Refused` with `.errors` for field corrections. HTTP clients can
GET /status and POST the other one-shot call names with the same named arguments.

For live activity, use `async for message in client.stream(project)` or POST
`/activity/stream` with the same project argument. Close the iterator when
switching projects. Reconnect explicitly after an interruption. Replace the
previous view from the initial snapshot and refresh evidence. Losing a stream
says nothing about the outcome of accepted work.

Keep each accepted ID and inspect its record after a disconnect. Change acceptance can precede both execution and scoring. To publish a reviewed workflow, submit a candidate with its handle, original parent and explicit execution request. A refusal leaves the handle usable. An accepted change retains the capture. If the service restarts before acceptance, prepare the source again and review any differences.

```python
from loam.client import Client

async def active(project: str):
    client = Client()
    return await client.activity(project)
```

An adapter registers a factory under `loam.adapters`. See [Contract 2](docs/contracts/loam-adapter.md) and the [Python interfaces](src/loam/adapter.py).

## Agent configuration

Machine configuration lives in `config.json` under `LOAM_HOME` (default `~/.loam`). Local commissions use `ANTHROPIC_BASE_URL` and `LOAM_MODEL`. Saved per-role model choices override the default. Check `await client.models()` and `await client.limits()` before commissioning work.

Private SDK sessions, logs and the session index live under each project's `.loam/agents` directory.
They may contain instructions, images and tool responses. Keep them private.
Leave `LOAM_FALLBACK_MODEL` unset for local-only operation. If Bedrock is authorized, set it to the fallback model and supply the region and profile through the AWS environment. Fallback follows two qualifying local failures. A positive `LOAM_LOCAL_SECONDS` caps each local attempt in seconds.

### Optional reasoning settings

Set `LOAM_BUILDER_THINKING` and `LOAM_BUILDER_EFFORT` for the builder,
or `LOAM_JUDGE_THINKING` and `LOAM_JUDGE_EFFORT` for the image judge.
Thinking takes an SDK JSON object such as `{"type":"disabled"}` or
`{"type":"enabled","budget_tokens":2048}`. Effort takes an SDK level name
such as `low` or `high`. All four are unset by default. The model server
determines whether the settings take effect.

## Offline checks

From the Loam checkout after setup, run the relevant tests and both static checks.

```sh
uv run pytest -q tests/test_reader.py tests/test_reader_repair.py
uv run ruff check src
uv run mypy src
```
