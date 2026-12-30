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
nullable, list and dict fields default). Every call reads the files afresh and
never writes. Lists are newest first by `accepted_at`, then ascending ID.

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
| `Reader.match(q1, q2)` | `bool`; equality of every `Question` field except `id` |
| `latest(question, subjects)` | `list[Answer]`: one available answer per subject, greatest `at`, ties to the greatest answer ID |
| `newer_unavailable(question, subjects)` | unavailable answers newer than the selected one |
| `summarize(rubric, summary, subjects, answers)` | `Summarized` with `answer_ids`, `contributing_ids`, `total`, `available`, `missing`, `value` |

`summary` is a summary ID in `rubric` (or a `Summary`); `answers` are answer IDs.
Unknown IDs, mismatched definitions, subjects outside scope and several answers
for one subject raise `ReaderError`. `ReaderError` carries `kind`
(`unknown_id`, `invalid_record`, `broken_link`, `missing_file`), `reason`, `id`
and `path`. Unreadable records found while listing are skipped and collected in
`Reader.problems` (reset by `changes()`).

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
