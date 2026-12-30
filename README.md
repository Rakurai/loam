# Loam

Local project operations and evidence. Loam stores ordinary JSON records in a
project directory; the **reader** interprets them with no service, adapter,
model or Optimus installation. See `docs/contracts/loam-project-and-inspection.md`.

## Reader API (Contract 1)

```python
from loam.models import Subject
from loam.reader import Reader, ReaderError

r = Reader("path/to/project")      # r.root: absolute Path, r.project: Project
```

All results are Pydantic v2 models from `loam.models` (unknown fields ignored;
nullable, list and dict fields default). By default each call reads files afresh. Use `Reader(dir, snapshot=True)` for repeated lookups within one projection. Call `refresh()` or create a new projection on the next poll. See [architecture](docs/architecture.md). Lists are newest first by `accepted_at`, then ascending ID.

| Call | Returns |
| --- | --- |
| `Reader(dir)`, `refresh()` | `Project`; raises `ReaderError` (`missing_file` / `invalid_record`) for an absent or unreadable manifest |
| `changes()`, `roots()`, `change(id)` | `list[Change]`, `list[Change]`, `Change` |
| `parent(id)`, `references(id)`, `children(id)`, `descendants(id)`, `lineage(id)` | `Change \| None`, `list[Change]`; `lineage` is tip → root over parent links only |
| `has_artifact(id)`, `eligible_basis(id)` | `bool` (artifact on disk; ended with artifact) |
| `submission(id)` | `Request` (parent, references, rubric, submission) |
| `construction(id)` | `Construction` (artifact, controls, companions, diff, corrections, diagnostics, `missing` paths) |
| `runs(change)`, `run(id)` | `list[Run]`, `Run` |
| `sample(id)`, `output(id)`, `sample_run(id)`, `output_run(id)` | `Sample`, `Output`, owning `Run` |
| `resolve(path)`, `files(run)` | `Resolved` (presence), `Files` (`recorded`, `missing` output IDs, `unrecorded` paths) |
| `observations(change=None, run=None, subjects=None)` | `list[Observation]`, each once; filters AND together. Change/run match contained subjects and requests whose `source_run` is that run |
| `observation(id)`, `answer(id)`, `answer_observation(id)` | `Observation`, `Answer`, owning `Observation` |
| `Reader.match(q1, q2)` | `bool`; equality of every `Question` field except `id`, and except `text` when the method is `measure` |
| `latest(question, subjects, observations=None)` | `list[Answer]`: one available answer per subject, greatest `at`, ties to the greatest answer ID |
| `newer_unavailable(question, subjects, observations=None)` | unavailable answers newer than the selected one |
| `summarize(rubric, summary, subjects, answers)` | `Summarized` with `answer_ids`, `contributing_ids`, `total`, `available`, `missing`, `value` |

`summary` is a summary ID in `rubric` (or a `Summary`); `answers` are answer IDs.
Unknown IDs, mismatched definitions, subjects outside scope and several answers
for one subject raise `ReaderError`. `ReaderError` carries `kind`
(`unknown_id`, `invalid_record`, `broken_link`, `missing_file`), `reason`, `id`
and `path`. Unreadable records found while listing are skipped and collected in
`Reader.problems` (cleared on refresh). Supplying observation IDs restricts latest-answer selection to those records.

```python
r = Reader("docs/contracts/examples/program")
o = r.observation("o1")
subs = [Subject(kind="sample", id=i) for i in ("s1", "s2", "s3")]
r.summarize(o.rubric, "median", subs, ["a1", "a2", "a3"]).value   # 2.0
```

## Checks

```
PYTHONPATH=src pytest tests
uv run ruff check src && uv run mypy src
```

## Running the service

Use Python 3.13 and install Loam with the chosen adapter. In a standalone
checkout, `uv sync` installs Loam alone. The reader needs no running service.
Use `uv run loam-serve` for loopback service. The default URL is
`http://127.0.0.1:8771`. Set `LOAM_URL` consistently in the process and callers
to use a different port. Start only one service for the same projects.

`loam.client.Client()` uses async methods named in
[Contract 3](docs/contracts/loam-service.md). Supply absolute project paths
as strings and pass ordinary JSON dictionaries. The client raises
`loam.client.Refused` with `.errors` for field corrections. HTTP clients can
GET /status and POST the other one-shot call names with the same named arguments.

For live activity, use `async for message in client.stream(project)` or POST
`/activity/stream` with the same project argument. Close the iterator when
switching projects. Reconnect explicitly after an interruption. Replace the
previous view from the initial snapshot and refresh evidence. Losing a stream
says nothing about the outcome of accepted work. Restart an older service
when idle to enable streaming.

```python
from loam.client import Client

async def active(project: str):
    client = Client()
    return await client.activity(project)
```

The service discovers factories via `loam.adapters`. See
[Contract 2](docs/contracts/loam-adapter.md) and `src/loam/adapter.py`.
Register a factory returning the adapter. Its describe result carries
name, revision and artifact_name. A check_request method returns a list
of field errors before acceptance. Call context.queued(True) during known
target waits and context.queued(False) when ready to resume execution.

Machine configuration lives under LOAM_HOME (default ~/.loam). Local
commissions use ANTHROPIC_BASE_URL and LOAM_MODEL. Private SDK sessions,
logs and the session index live under each project's .loam/agents directory.
They may contain instructions, images and tool responses. Keep them private.
Only set LOAM_FALLBACK_MODEL for an authorized Bedrock fallback after two
unsuccessful local attempts. Supply the region and profile via the normal AWS environment. LOAM_LOCAL_SECONDS caps local attempts when set.
Use `uv run ruff check src` and `uv run mypy src` before local merges.

## Optional reasoning settings

Set `LOAM_BUILDER_THINKING` and `LOAM_BUILDER_EFFORT` for the builder,
or `LOAM_JUDGE_THINKING` and `LOAM_JUDGE_EFFORT` for the image judge.
Thinking takes an SDK JSON object such as `{"type":"disabled"}` or
`{"type":"enabled","budget_tokens":2048}`. Effort takes an SDK level name
such as `low` or `high`. All four are unset by default. The model server
determines whether the settings take effect.
