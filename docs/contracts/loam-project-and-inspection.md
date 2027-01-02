# Loam project and inspection contract

**Contract 1 · Agreed**

A caller with the project directory and the Loam reader can reconstruct what was requested, built, executed and observed. Reading requires no running service, adapter, model, original external input or Optimus installation. This contract defines the records, relationships, reader operations and results. It follows [Loam L1–L8](../PRD.md), [Trellis T2–T6](../../../trellis/docs/PRD.md), [comfy-opt C2–C6](../../../comfy-opt/docs/PRD.md) and [Optimus O2–O5](../../../optimus/docs/PRD.md).

The [adapter contract](loam-adapter.md) defines domain payloads and execution capabilities. The [service contract](loam-service.md) defines submission, acceptance, liveness, refresh and stop. The [Optimus contract](../../../optimus/docs/contracts/optimus-caller.md) covers experimental decisions. None is needed to inspect the [worked projects](#worked-projects).

## 1. Project boundary

Open a project by its current directory. The name is for display. There is no additional project ID. Moving the directory preserves local identities. A copied directory is a separate context, even when it contains the same IDs. Every lookup is scoped to one open project.

One adapter domain applies throughout a project. Its installed revision may change. A project may be empty or have several independent roots. There is no project tip.

~~~text
project.json
changes/<change>/
    change.json
    artifact/                       final executable file or tree
    controls.json                   effective execution controls
    companions/                     optional layout, reference image or submitted source
    attempts/<number>/              optional material from a superseded candidate
    runs/<run>/
        run.json
        submitted/                  execution material shared by draws when needed
        outputs/                    optional isolated writer files
<adapter media roots>/              additive project originals
observations/<observation>.json
.loam/                              private working data and transcripts
.trellis/                           private Studio state
.optimus/                           private exploration state
~~~

Only populated locations need exist. Loam writes the public records. One record per change is authoritative for construction edges. Children and indexes are derived. No operation on a run or observation rewrites an ended change. Clients use the shared reader for interpretation and may open the artifact and output paths it returns. They do not enumerate private directories to reconstruct facts.

Use matching reader and writer versions. The portable files are authoritative. The contract provides no migration across record formats.

### Representation

- Public records are UTF-8 JSON objects. The notation below describes required fields. `T?` means a value of type T or explicit JSON null. Lists and maps may be empty. `Object` is a JSON object reserved for named domain data. Numeric values must be finite. Times are RFC 3339 with an explicit offset.
- Change, run, sample, output, observation and answer IDs are opaque, stable and unique within the project. Allocate a new ID for each distinct item. IDs used in paths are single safe path components. Never infer sequence or parentage from an ID. Short example IDs aid reading.
- Owned paths are project-relative with forward slashes. Resolve against the directory opened now. External inputs use their original absolute paths. `Inputs` maps each declaration name to a path reference or an ordered list of references. A reference is `{location: "project" | "external", path: string}`. A project attachment may be referenced explicitly. No private state needs to be enumerated. The operator keeps external contents stable. Missing external inputs affect future work only.
- Keep credentials, endpoint secrets, agent transcripts and model configuration secrets out of public records. Preserve effective settings needed to interpret results, even when the current defaults differ.

~~~text
Project = {name: string, adapter: string, settings: Object, defaults: Object}
Adapter = {name: string, revision: string}
~~~

Project settings include the domain's project-specific connection configuration. Defaults can include sample count. Machine-wide inference settings live outside the project. A change fixes its controls. A run records what was submitted. An observation records how each answer was obtained.

## 2. Common record rules

Each change, run and observation includes these fields directly.

~~~text
id: ID
adapter: Adapter
accepted_at: Time
started_at: Time?
ended_at: Time?
outcome: "completed" | "failed" | "stopped" | null
phase: string
diagnostics: [Diagnostic | {run: ID}]
usage: [Usage]

Diagnostic = {category: "candidate" | "dependency" | "infrastructure" |
                        "limit" | "stop" | "other",
              message: string, subject: ID?, details: Object}
Usage = {role: string, model: string?, elapsed_ms: number?,
         input_tokens: integer?, output_tokens: integer?, cost_usd: number?}
~~~

Publish the accepted request and `accepted_at` before acknowledging it. Start and end times describe actual work. Queue time is separate. A retained construction run carries the time Loam assigned that execution, even if it became public only after correction was ruled out. An attached observation is accepted when its first applicable retained subject exists.

| Record state | `started_at` | `ended_at` |
| --- | --- | --- |
| Accepted, no work started | null | null |
| Started, unfinished | Set | null |
| Ended after starting | Set | Set |
| Stopped in the queue | null | Set |

A record with both end time and outcome null is **unfinished**. `phase` is display text for the last reported activity. Never branch on it. The reader cannot conclude it is running, stopped or abandoned. Only a live service can confirm activity. A terminal record has both fields populated. Keep the last phase and ordered diagnostics, including an actionable cause for failure or stop. Diagnostic subjects can identify an affected sample or output. Record a sample failure once in the run with the sample ID. Only a change may use `{run: ID}` to point to its construction run for the cause.

Use `candidate` for an artifact defect, `dependency` for a required resource that is missing, `infrastructure` for unavailable service or capacity, `limit` for exhausted time or allowance, `stop` for explicit cancellation and `other` for an unexplained cause. An unavailable model freely chosen by a builder is a candidate defect. A missing inherited or explicitly required model is a dependency. A limitation belongs on the run and an unavailable answer carries its own reason.

A writer may add facts to an unfinished record. Publish each record atomically. Readers can observe progress across records at different instants. A missing related record during a write can be read again. No transactional snapshot across a project is promised. Ended records are immutable. A later answer, run or retry has its own identity.

Record usage for each activity once. Historical records can include `cost_usd`. Loam leaves it unset for new agent work. An unknown value is distinct from zero. Changes own construction and superseded attempts, runs own execution of the retained artifact, observations own measurement and judgment. Usage lists exclude linked records. An empty list means no commissioned role work. For work with unavailable accounting, include an entry with unknown fields. Do not sum elapsed wall times as if parallel activities were serial. An explicit stop retains available results. Unexpected process loss has no recovery guarantee.

## 3. Construction and lineage

~~~text
Change = common fields plus {
  parent: ID?, references: [ID],
  submission: {kind: "import" | "instruction" | "edits" | "candidate",
               source: Object, context: string, inputs: Inputs,
               controls: Object, limits: Object, summary: string?, execution: ExecutionSpec?},
  rubric: Rubric, artifact: string?, controls: string?,
  companions: [{role: string, path: string}],
  diff: [FileDelta], summary: string?, corrections: [Correction],
  builder_batch: ("none" | "submitted" | "rejected" | "applied")?, warnings: [string]
}
FileDelta = {path: string, action: "add" | "modify" | "remove", patch: string?}
Correction = {number: integer, stage: ("application" | "validation" | "execution")?,
              cause: Diagnostic, additional_causes: [Diagnostic],
              diff: [FileDelta],
              started_at: Time, ended_at: Time?}
ExecutionSpec = {count: positive integer, inputs: Inputs,
                 scoring: "original" | "none" | Rubric}
~~~

Submission controls and execution settings are adapter data. `submission.inputs` supplies construction material. `submission.execution.inputs` binds declared data inputs for that execution. `submission.limits` records effective limits for the whole request, including attached work. A standalone Execute keeps its effective limits in `Run.settings.limits`. The submission plus parent, references and original rubric is the accepted request. Store resolved inputs and defaults, including explicit overrides. A delegated source carries `instruction` verbatim. An exact edit carries ordered `edits` in the domain's vocabulary. An import or complete candidate carries `path` to the captured reviewed source. It may point to the retained artifact when identical. Otherwise preserve the submitted copy separately, including on failure. Never make Retry depend on the current editor canvas. Store the original requested controls separately from the final effective controls.

An import yields a completed root with no parent or initial run. From-scratch construction also has no parent. A parent or reference identifies an already ended change with an artifact in this project. No cycles, self references or duplicate reference edges. Only parent links determine lineage. An attempt without an artifact remains inspectable with its request and cause, but cannot be a basis. An ended failed or stopped change with an artifact can be a parent or workspace source.

`artifact` names the executable file or directory under this change's artifact directory. `controls` names the JSON object describing its effective execution interface. Both are null when nothing was retained. Domain-specific fields are readable as data without importing the adapter. Preserve a reviewed preview as a companion with role `reference_image`. A reference image may use an additive project original directly. The same file may have distinct roles in different records. A companion is never a sample, scored output or graph edge.

The diff lists changed files against the actual parent, or an empty basis for roots. Paths are relative to the executable tree, using the filename for a single file. Use unified text patches where possible. For binary changes the action and the two retained file contents establish the difference. Exclude companions and run files. Show controls separately. A summary is descriptive only.

For a delegated instruction, `builder_batch` describes the latest batch returned by Builder. Null or absent means unknown or inapplicable. `none` means no batch returned, even if Builder inspected or copied a starter. `submitted` means application is unconfirmed. `rejected` means application was refused. `applied` means the adapter accepted the batch, including a valid empty edit list. Validation and execution can still fail. A correction that returns no batch preserves the preceding disposition. Check artifact presence separately. `warnings` holds nonblocking notices from validation of the current candidate.

Keep objections and corrections in order. Record which stage triggered each correction before handing work back to Builder. `application` means the edits were rejected, `validation` means the candidate failed checks and `execution` means an attempted execution failed before its first successful sample. That execution remains outside the public run list even if the correction stalls. A missing or null stage is unknown. When a correction starts, record the first candidate objection in `cause` and all remaining objections in `additional_causes` in order. Older records without this list retain their first cause. When the correction ends, record the delta from the preceding candidate. A correction with no edit has an empty delta. If a changed candidate fails validation before its own execution, the preceding execution stays in correction history. Attempts that were subsequently edited contribute diagnostics, timing and usage to construction. Their files never enter the final gallery. Reserve `details.superseded_paths` on the correction cause for the list of reported project-relative file paths excluded from future executions. Resolve those paths within the currently opened project. Full intermediate artifacts are unnecessary. Only delegated instructions permit automatic correction. Exact edits and supplied candidates either stand as submitted or fail.

### Which outcome belongs where?

For this table, **validated** means an artifact exists and validation found no defect in it. Checks blocked by unavailable resources are deferred and listed with the cause. Their absence alone cannot fail validation.

A run represents execution of the artifact retained with the change. If a correction supersedes a candidate, its previous execution is a construction diagnostic. If the final candidate is retained, its execution is a run even on failure. Record a failed run when execution is blocked before any sample completes, subject to the stop rules below. Merely rejecting an invalid edit before execution creates no run.

| Event | Change | Run |
| --- | --- | --- |
| Validation succeeds and no run was requested | Completed | None |
| Work ends before a validated artifact exists | Failed or stopped | None |
| Validated, no completed sample, artifact defect and no further correction | Failed | Failed if execution started |
| Validated, explicit stop before first completion | Stopped | Stopped if started |
| Validated, any other cause before first completion, including time limit or unknown error | Completed | Failed for requested execution |
| First sample completes | Completed and fixed | Can continue collecting samples |
| Work ends after a completed sample | Unchanged | Completed, possibly partial, or stopped by explicit request |
| Scoring fails or stops | Unchanged | Unchanged |

A later standalone Execute never changes construction status. An infrastructure failure permits another Execute on the same completed change. A completed construction alone cannot establish a successful experimental try.

### Failed tip example

For failed D based on C, the reader returns D's submission against C for Retry, including D's requested `submission.controls`. A fresh instruction at D defaults to C and inherits C's original rubric, inputs and effective controls from the file named by `C.controls`. An explicit fix or editable workspace uses D. Retry approval creates sibling E and replaces D in the current Trellis tab only. Both remain visible through the reader. With no parent, retry starts another root. Loam stores no tab or preference.

## 4. Runs and files

~~~text
Run = common fields plus {
  change: ID, origin: "construction" | "execute",
  requested: positive integer, inputs: Inputs, settings: Object,
  samples: [Sample], outputs: [Output], late_files: [string], limitation: string?
}
Sample = {id: ID, number: positive integer, outcome: "completed" | "failed" | null,
          submitted: Object, facts: Object}
Output = {id: ID, sample: ID, path: string, media_type: string}
~~~

A change has at most one construction run. Discover runs by their change, including subsequent executions. Sample numbers label draws within the change and do not replace IDs. Start at one and continue after the highest recorded number on subsequent runs. A failure before any sample is allocated consumes no number. A run can end before every requested draw is attempted. A failed sample has a cause. An unfinished sample is not counted as completed. The adapter defines usable completion. A program may complete with facts alone. A media sample requires the usable deliveries defined by the adapter. A verified movie is one output. Posters and requested inspection frames are derived evidence outside the output list. Files can survive even on failed samples.

Keep reported submissions that have no realization under `Run.settings.unrealized_submissions`, keyed by draw number. A cached repeat produces no sample or scored output. Every sent sample, including a failed one, has `submitted` evidence identifying the executable and actual settings for that draw. Reserve `{}` for an unsent draw. Reference the artifact directly when unchanged. Keep a converted graph under the run’s `submitted/` directory. A `submitted.file` names a file in that run’s submitted directory. Use `Reader.submitted_file(sample_id)` to locate it. A shared graph plus per-draw overrides suffices if it reconstructs the submission, including seeds and output routing. There is no audit of the external system's internals. A domain can report a limitation such as only one realization from a fixed workflow.

Return separate counts for requested draws, completed samples and recorded output files. Count neither a retry of an observation nor a cached repeat without a new realization as another sample. Use a distinct regular file for each output. Record its project-relative path in the isolated run directory or an additive project store. Resolve paths inside the open project, including after relocation. The adapter must preserve originals. File or directory names never establish ownership. Each output belongs to exactly one sample in that run.

File presence and recorded evidence are distinct. A missing recorded file keeps its ID, facts and historical answers. Keep verified late paths reported during cancellation in late_files (empty when absent). They confer no output or sample identity. Never enumerate shared storage for results. Never silently assign it to a sample or score it. Exclude files from superseded construction attempts, private workspaces and reference images.

## 5. Observations and summaries

~~~text
Rubric = {questions: [Question], summaries: [Summary]}
Question = {id: string, text: string, scope: "run" | "sample" | "output",
            type: "boolean" | "integer" | "number" | "text",
            method: "measure" | "judge", measurement: string?,
            unit: string?, parameters: Object, min: number?, max: number?,
            choices: [Value]}
Value = boolean | integer | number | string
Summary = {id: string, question: string,
           operation: "count" | "median" | "range" | "fraction",
           predicate: {op: "eq" | "ne" | "lt" | "le" | "gt" | "ge", value: Value}?}
Subject = {kind: "run" | "sample" | "output", id: ID}
Observation = common fields plus {
  source_run: ID?, rubric: Rubric, subjects: [Subject], answers: [Answer]
}
Answer = {id: ID, subject: Subject, question: string, at: Time,
          method: {model: string?, revision: string?, settings: Object},
          value: Value?, unavailable: string?}
~~~

The change's rubric is its immutable original. Each observation holds the full effective definitions as asked. Question and summary IDs are unique within their respective lists in that rubric. Material needed by a question, such as a reference image, goes in `Question.parameters` as a path reference and participates in definition matching. A measurement names its domain measurement. A judgment may omit that name by using null. Bounds are inclusive, null means unbounded and empty choices means unrestricted. Types and units must agree with the value and predicate. Booleans are distinct from numbers. Equality and inequality work on compatible scalar types. Ordering, median and range require numbers. Only a fraction has a predicate. A Boolean fraction defaults to equality with true. Missing capabilities, missing references and undefined measurements yield unavailable answers with reasons.

When scoring accompanies execution, use the original rubric by default, no scoring for `none`, or only the supplied rubric. An empty question list needs no observation. The run does not own any rubric. For attached scoring, create one observation naming the supplying run when the first applicable subject exists. Create none if no subject qualifies. A failed run itself qualifies for a run question. Resolve the intended subjects as they become available and record the final set on closure. A superseded construction attempt never supplies an observation. An independent Observe has null `source_run` and explicitly selected subjects, potentially from several runs or changes. Resolve each subject against its own kind. No implicit inclusion of siblings or descendants.

A subject appears once in a request. For each question and subject of matching scope, record at most one answer per request. Every answer has one stable ID and one subject. Record either an available typed value or a nonempty reason for unavailability. Actual observer model, measurement revision and relevant settings describe the method, with unknowns explicit. New requests append evidence. They never revise an earlier answer.

| Reader finds | Interpretation |
| --- | --- |
| Intended pair with no answer | Pending or unanswered. Expose observation outcome, phase and diagnostic. |
| Answer with an unavailability reason | Attempted but unavailable. Preserve the reason. |
| Failed sample with no file | A failed realization. Never invent an output subject. |
| Recorded output absent on disk | File missing. Retain any historical answer. |

A completed observation accounts for every applicable pair, including unavailable ones. Failed or stopped observations can have gaps. Another request can select only those gaps. A new question is never retrospectively attributed to an earlier decision.

### Definition matching and selection

Compare every Question field except the local ID and, for direct measurements only, descriptive text. Judge wording, units, scope, type, method specification, parameters, bounds and allowed choices matter. Compare JSON objects independent of key order and lists in order. Matching names alone establishes nothing. Actual method revisions and judge identities remain visible alongside answers. The reader makes no judgment about experimental comparability. Compare summary definitions by matching their questions and comparing operation and predicate, independent of local names.

For an explicit set of subjects and a question definition, latest available selects one available answer per subject by greatest answer time, breaking ties by answer ID in lexical order. A later unavailable answer cannot hide an earlier value. Expose the newer unavailable evidence separately. This is an opt-in display selection. Reproducing an Optimus conclusion uses its cited answer IDs.

### Pure aggregation

Supply a rubric, one of its summary IDs, the intended subjects and explicit answer IDs. Reject unknown IDs, mismatched definitions, subjects outside the intended scope and multiple selected answers for one subject. Resolve the local question in each answer's own rubric before matching. Never silently choose, average or count repeated judgments as new samples.

Return the summary definition, intended subjects, selected IDs, contributing available IDs, total, available, missing and value. Total counts distinct intended subjects. Missing equals total minus available, including unavailable and unanswered subjects. An absent file does not erase a stored value.

- Count returns available, including zero.
- Fraction divides the number passing the predicate by available.
- Median sorts numbers and averages the middle pair for an even count.
- Range is maximum minus minimum.
- With no available answers, all reductions except count return null.

No aggregation writes a record. A caller preserving a conclusion keeps its own selection, definition and result.

## 6. Reader guarantees

The table describes the shared reader. The [Python API](../../README.md#reader-api) lists method names and return types. All calls except Open operate within its project context. They are read-only, including when files are missing.

| Call | Result |
| --- | --- |
| Open(directory) | Current root, project name, adapter, settings and defaults. Distinguish an empty project from an absent or unreadable manifest. |
| Changes(), Roots(), Change(id) | All attempts, parentless attempts or one record. Include failed and unfinished records with their states. Expose artifact presence and basis eligibility separately. |
| Parent(id), References(id), Children(id), Descendants(id), Lineage(id) | Direct parent or null, references in declared order, direct or transitive parent-linked children, or the inclusive path from tip to root. Never follow reference edges for ancestry. |
| Submission(id), Construction(id) | Original reusable request including parent, references and rubric, or actual artifact, controls, companions, diff, summary, Builder batch disposition, warnings, ordered corrections and diagnostics. Missing source material is reported explicitly. |
| Runs(change), Run(id), Sample(id), Output(id) | Recorded executions, individual facts, counts, ownership and subject identities. Resolve sample and file back to run and change. |
| SubmittedFile(sample) | Resolve a recorded `submitted.file` filename within its owning run's submitted directory. Report a missing file separately from an absent or malformed filename. Never infer a submission from a draw number. |
| Resolve(path), Files(run) | Current location and presence of a declared file or tree. List recorded outputs including missing ones and separately identify available late paths and unrecorded files in any isolated run output directory. An inaccessible, non-regular or redirected output is unavailable, even when a link points to another file inside this project. |
| Observations(filter), Observation(id), Answer(id) | All requests or those touching specified subjects, runs or changes. Return each request once, including incomplete ones. Resolve an answer with its owning request, full definition and method. |
| Match(question, question), Latest(question, subjects), Summarize(rubric, summary, subjects, answers) | Definition equality, opt-in current selection and deterministic reduction as above. |

Queries by run or change include observations of their contained subjects and pending requests naming the supplying run. Explicit subject filters match exact subjects. A list of records is newest first by `accepted_at`, then ascending ID for ties. Samples follow draw order, diagnostics and corrections follow occurrence order. A refresh sees newly published records without reopening the project. Timing and nonduplicated usage travel with each record.

Report unknown identity, invalid record, broken link, missing file and unavailable answer distinctly. Include the affected ID or path and reason. Report an unreadable record by path and continue with the others. No reader call determines an operator's selection.

## Worked projects

Both [ComfyUI](examples/comfy/) and [program](examples/program/) are complete, synthetic project directories. The filenames and contents are illustrative domain data. They exercise the reader without a running service, installed adapter or inference. [Expected readings](examples/README.md) give the cross-record checks and example reductions.
