# Loam service contract

**Contract 3 · Agreed**

Trellis and Optimus use one local service to commission work. Either can disconnect immediately after acceptance. A project directory and a record ID are enough to follow the result from another process.

The [project and inspection contract](loam-project-and-inspection.md) defines durable evidence and the offline reader. The [adapter contract](loam-adapter.md) defines domain work. This contract connects those two for [Loam L1–L8](../PRD.md), [Trellis T1–T8](../../../trellis/docs/PRD.md), [Optimus O1–O5](../../../optimus/docs/PRD.md) and [comfy-opt C1–C6](../../../comfy-opt/docs/PRD.md). The service accepts each call as a JSON `POST /<call>` on loopback, with `GET /status` for `status` and `POST /activity/stream` for the stream below.

## 1. Lifetime and scope

The launcher checks status and reuses the running service or starts it if absent. One service can work on several projects. Closing a consumer leaves it running. Restart requires explicit action and ends active work.

Every project call names its current absolute directory. IDs and preparation handles resolve within that project. Different spellings of the same directory share scheduling and stop scope. A copied project is independent. Move projects while idle and use the new directory on subsequent calls. There is no project registration, active selection or project ID.

Only local callers may use the service. Service settings govern Loam’s own agents and capacity. Project settings govern the configured adapter, including the ComfyUI instance. Trellis and Optimus retain their own reasoning settings. Trellis runs a separate ComfyUI instance for each project. Loam never starts or stops one.

## 2. Calls

In the tables, `project` is the directory. `ID`, `Inputs`, `Rubric`, `Subject`, `ExecutionSpec` and `FileDelta` have their Contract 1 meanings. `?` means optional. All calls can return the same refusal.

~~~text
Refused = {errors: [{field: string, message: string}]}
Accepted = {id: ID}
~~~

Return at least one error on refusal. Name the affected request field with dotted object keys and zero-based list positions such as `rubric.questions.0.id`. Use `request` for a problem affecting the whole call. Return independent errors together where possible. A refusal starts no work, creates no record and consumes no preparation. A failure after acceptance belongs in the records. Internal faults are server errors with a diagnostic reference. Do not treat them as refusals or automatically replay an uncertain submission.

| Call | Result and effect |
| --- | --- |
| `status()` | Service readiness and installed adapter names with a revision or discovery error for each. |
| `models()`, `limits()` | Effective builder and judge model selections, plus capacity and request limits, defaults and ceilings. These calls do not probe model availability. Omit secrets. |
| `configure(models?, limits?)` | Update only the supplied machine-setting keys, preserving omitted models, defaults and capacity keys. Return the effective public configuration. Keep credential values private. |
| `create(project, name, adapter, settings, defaults)` | Create an empty project and return its manifest. Refuse to overwrite an existing project. |
| `update(project, settings?, defaults?)` | Validate and replace the supplied sections of the manifest. Preserve omitted sections, domain and history. Return the updated manifest. |
| `describe(adapter)` | Domain declarations for project setup, construction, execution and questions. Works before a project exists. |
| `equipment(project)` | Contract 2 equipment for the project’s configured adapter and settings. |
| `prepare(project, source, parent?)` | Capture a candidate for review and return the material described below. |
| `discard(project, handle)` | Release an unused capture. Leave the source and draft untouched. |
| `editable_copy(project, change, destination)` | Write an independent workspace copy to a fresh destination. Return its location and any limitations. |
| `change(project, request)` | Accept construction and return its change ID. Includes import and publication. |
| `execute(project, request)` | Accept another execution and return its run ID. |
| `observe(project, request)` | Accept an independent observation and return its observation ID. |
| `activity(project)` | Snapshot of all queued and active work in this project. |
| `stream(project)` | Project activity and history over Server-Sent Events (SSE). |
| `stop(project, id)` | Request the scoped stop in section 5. Return the IDs signaled. |

Opening an existing project, reading evidence and summarizing answers use the reader directly. Optional media inspection uses the [installed adapter](loam-adapter.md#optional-media-inspection) on an authorized local path. No media bodies travel through these calls. No service call is required for those operations. Discovery and review calls return their results directly. Only Change, Execute and Observe enqueue project work.

## 3. Review and approval

~~~text
PrepareSource = {path: Path} | {submission_of: ID}
Review = {handle: string?, artifact: Path?, inputs: Inputs, controls: Object,
          companions: [{role: string, path: Path}], diff: [FileDelta],
          unresolved: [{field: string, message: string}], warnings: [string]}
~~~

Prepare accepts a `PrepareSource`. Resolve relative paths under the open project and reject escapes. An absolute path may identify an external source. A `path` identifies a local file or directory such as a saved workflow or a selected preview. `submission_of` identifies an accepted import or complete candidate in this project. Reuse its retained submission and companions directly, including after failure or a queued stop. Refuse a missing capture at `source.submission_of`. For a child, supply the parent’s artifact and effective controls to the adapter. Return the captured material, proposed controls, actual difference from that parent and any issues. A review without an executable explains why and has no usable handle. No agent, change or managed run is involved.

The handle binds the capture to its project and basis. The caller can resolve control choices and edit the summary, inputs, rubric and execution request before approval. If an edit changes executable content or the basis, prepare and review the new result. Approval uses the captured executable and companions, including any `reference_image`. Never reread the canvas or convert the source again. A reference image survives workspace removal and is excluded from scoring. Keep additive project originals by reference through acceptance and Retry. Capture independent snapshots of executables, layout and nonshared companions.

The service keeps temporary captures inside their own project. Preparation failure or a result without a usable handle releases the temporary files. A refused Change leaves its handle usable. Acceptance takes ownership of the capture and consumes the handle, including while queued. Discard releases only an unused handle. There is no timer. After a restart, the service recognizes no previous preparations or handles. Trellis keeps typed choices in its draft and requests a fresh review after handle loss. A consumed handle is never required to reconstruct Retry.

## 4. Commissioning work

~~~text
ChangeRequest = {parent: ID?, references: [ID], source: Source,
                 context: string, inputs: Inputs, controls: Object,
                 summary: string?, rubric: Rubric, execution: ExecutionSpec?,
                 limits: Object}
Source = {kind: "instruction", instruction: string}
       | {kind: "edits", edits: adapter-defined edits}
       | {kind: "import" | "candidate", handle: string}
ExecuteRequest = {change: ID, execution: ExecutionSpec, limits: Object}
ObserveRequest = {subjects: [Subject], rubric: Rubric, limits: Object}
~~~

Apply [catalog](loam-adapter.md#authoring-catalog) checks to fresh, inherited, Retry and scoring rubrics after generic validation. Resolve defaults. Reject invalid known parameters or unregistered outputs of a known method at the affected field. A structurally valid unknown measurement name remains in the rubric and produces unavailable answers. Never substitute a different measurement.

Check request shape, project and adapter, referenced identities, basis eligibility, declared inputs, control constraints, rubric consistency, counts and limits before acceptance. Check handles against the reviewed basis. A malformed patch is refused. Failure to apply a well-formed patch to the working copy is a recorded failure. An unavailable execution dependency alone does not invalidate a request.

- **Change** starts from scratch or one ended parent retaining an artifact. References supply context. Import has no parent, references or execution. A complete candidate can be published with fresh execution. Preserve submitted controls independently of later builder choices. Convert the accepted source to Contract 1’s `submission.kind` and `submission.source`, replacing a handle with the retained source path.
- **Execute** requires a completed change with its artifact. Accept while its construction run is still collecting samples. Use the change’s effective controls and the supplied data bindings. Each execution requests a positive draw count.
- **Observe** names existing retained subjects explicitly. Require at least one applicable question and subject pair. Subjects can span changes. Run questions require an ended run. Missing files can yield unavailable answers.

For either execution path, default scoring to `original`. Accept `none` or a supplied rubric. Empty scoring creates no observation. Create one attached observation when its first applicable retained subject exists, even if judging must wait. Add subjects as they become available. Keep scoring open between batches until the run ends and every applicable pair is accounted for, unless scoring itself stops or fails. Run questions wait until execution ends. Keep observation failure independent of execution.

Resolve defaults and freeze the accepted request, relevant settings and limits on acceptance. Callers submitting reviewed choices send those choices explicitly. Refuse incompatible choices instead of silently substituting new defaults. Later edits to configuration apply to future requests. External input files remain the operator’s responsibility.

### Identity and publication

Assign the project-scoped ID, publish its readable record and register live work before acknowledging acceptance. The caller can exit. A reopened Studio can place even a queued change using its parent and original request. Preserve consumed captures with the submission immediately. Set `accepted_at` on acceptance and `started_at` only when work begins. Stopping queued work closes that record with a stop cause, `ended_at` and null `started_at`. A run stopped in the queue consumes no draw and starts no scoring.

There is no additional submission ID. A retained construction run names its change with `origin: construction`. A standalone run uses `origin: execute`. Attached scoring names its `source_run`. An independent observation has no source run. While a candidate may still be corrected, show its provisional execution as change activity. Superseded attempts remain in construction history. Publish the retained run when the candidate becomes fixed, including when execution fails without further correction.

## 5. Polling and stop

~~~text
Activity = {id: ID, kind: "change" | "run" | "observation",
            state: "queued" | "active" | "stopping", phase: string}
activity(project) -> [Activity]
stop(project, id) -> {signaled: [ID]}
~~~

Read relationships from the records. Include queued work. Each ID appears once. Phase is display text. Polling requires no subscriptions, callbacks or persistent event history.

A caller polls activity and refreshes the reader, joining on ID. Include work started by other callers. Publish terminal evidence before removing live work. When handing off to attached work, make its activity or finished record discoverable before dropping the last live entry for its predecessor. A completed change can disappear from activity while its run and observation remain. For example, if oF alone remains live, read its source run rF to identify F. If a poll overlaps a transition, refresh before treating a missing link as final. Follow the links to wait for the desired results.

| Target | Effect |
| --- | --- |
| Change | Stop its builder, construction execution and attached scoring, including any still active after the change completed. Exclude later Execute requests, independent observations and children. |
| Run | Stop further draws and preserve available files and facts. Let attached scoring finish on available subjects, including final run facts. |
| Observation | Stop only that observation. Keep answers already obtained. Do not resume scoring later draws under that request. |

Apply the stop to queued work too. A change stop prevents its submission from starting further attached work. Until a provisional construction execution has a retained run ID, its stop target is the change. An ended record can identify still-active work within its scope. Never reopen or rewrite the ended record. A known target with nothing left to stop returns an empty list. Refuse an unknown target. A stop acknowledges the signal. Poll until the affected work leaves activity. Late external files do not acquire scores or sample identities.

When the service is unreachable, live state is unknown. After restart, a successful activity lookup excludes abandoned work. Refresh the reader to distinguish an ended record from an unfinished one with no live owner. The latter is no longer running in Loam. Accepted records survive restart, including queued requests that never started. While alive, Loam retries a failed terminal write using the already computed result and keeps the operation visible until publication. No recovery, replay, duplicate suppression or inferred stop record is promised after restart.

### Live project activity

POST `/activity/stream` with JSON `{"project":"<absolute directory>"}` under the same loopback and origin policy. Refuse invalid requests before streaming with HTTP 422 and the usual errors. Respond with `text/event-stream`. Scope is the requested project for this connection. No private path is echoed. Each named message has a JSON data object whose type matches the SSE event name.

- **snapshot** immediately replaces current items and history on every connection, including idle (empty items). Capture and register the subscriber together. History contains the available chronological events. Keep the newest 2,000 events in order, regardless of detail level. Set gap when history has been evicted.
- **activity** replaces the entire live list and health without changing history. Both snapshot and activity carry scope `project` and health `live`. Treat disconnect as stale until a fresh snapshot. No replay cursor, durable log, mutation, restart guarantee or automatic work resubmission. Bound slow readers and disconnect on overflow. Transport comments keep the connection alive.
- **event** appends one historical entry. Keep order as emitted. Include record id, root, change_id (null for independent observations), UTC time at, source (Loam, Agents, comfy-opt or ComfyUI), level (summary or detail), kind and a safe mechanical label. Use `sample_retained`, `completed`, `failed` and `stopped` for evidence refresh. Restrict facts to identifiers, roles, model and tool names, counts, stages, durations, usage where known and diagnostic categories. Exclude prompts, reasoning, raw arguments and results, credentials, paths and bytes.

Live items use the polling id, kind and state vocabulary. Keep polling unchanged. Root is the independently accepted ID, retained across provisional work, publication and attached scoring. Stop still targets individual records. accepted_at is that root’s acceptance, even while queued. phase describes the current stage. phase_at marks its start and updated_at the last observation. Times are UTC ISO strings. wait is model or execution capacity, target queue, samples between scoring batches, or null. An assigned model awaiting a response is active. Include nullable attempt, draw and progress. Replace numeric readings without resetting phase time, coalescing rapid updates to about four per second. Clear readings on stage change or loss. Publication rules above apply. Reporting and observers must never consume work capacity or control deadlines.

In this example F has finished construction. Its run and scoring share F while a new Execute waits independently. Scoring ends and the next live list removes it.

~~~text
event: snapshot
data: {"type": "snapshot", "scope": "project", "health": "live", "gap": false, "items": [{"id": "rF", "kind": "run", "state": "active", "phase": "KSampler · node 5", "root": "F", "change_id": "F", "accepted_at": "2026-01-10T09:00:01Z", "phase_at": "2026-01-10T09:00:20Z", "updated_at": "2026-01-10T09:00:28Z", "wait": null, "attempt": null, "draw": 2, "progress": {"label": "KSampler · node 5", "value": 12, "maximum": 30}, "source": "ComfyUI"}, {"id": "oF", "kind": "observation", "state": "active", "phase": "Scoring", "root": "F", "change_id": "F", "accepted_at": "2026-01-10T09:00:01Z", "phase_at": "2026-01-10T09:00:19Z", "updated_at": "2026-01-10T09:00:19Z", "wait": null, "attempt": null, "draw": null, "progress": null, "source": "Loam"}, {"id": "rG", "kind": "run", "state": "queued", "phase": "Waiting for execution capacity", "root": "rG", "change_id": "F", "accepted_at": "2026-01-10T09:00:24Z", "phase_at": "2026-01-10T09:00:24Z", "updated_at": "2026-01-10T09:00:24Z", "wait": "execution", "attempt": null, "draw": null, "progress": null, "source": "Loam"}], "history": [{"type": "event", "at": "2026-01-10T09:00:18Z", "source": "Loam", "level": "summary", "id": "F", "root": "F", "change_id": "F", "kind": "completed", "label": "Change completed"}]}

event: event
data: {"type": "event", "at": "2026-01-10T09:00:29Z", "source": "Loam", "level": "summary", "id": "oF", "root": "F", "change_id": "F", "kind": "completed", "label": "Observation completed"}

event: activity
data: {"type": "activity", "scope": "project", "health": "live", "gap": false, "items": [{"id": "rF", "kind": "run", "state": "active", "phase": "KSampler · node 5", "root": "F", "change_id": "F", "accepted_at": "2026-01-10T09:00:01Z", "phase_at": "2026-01-10T09:00:20Z", "updated_at": "2026-01-10T09:00:28Z", "wait": null, "attempt": null, "draw": 2, "progress": {"label": "KSampler · node 5", "value": 12, "maximum": 30}, "source": "ComfyUI"}, {"id": "rG", "kind": "run", "state": "queued", "phase": "Waiting for execution capacity", "root": "rG", "change_id": "F", "accepted_at": "2026-01-10T09:00:24Z", "phase_at": "2026-01-10T09:00:24Z", "updated_at": "2026-01-10T09:00:24Z", "wait": "execution", "attempt": null, "draw": null, "progress": null, "source": "Loam"}]}
~~~

## 6. Concurrency and limits

Loam defines these request keys in `limits`. The `limits()` call publishes defaults and ceilings. Omitted applicable keys take their defaults. Record effective values for Change and Execute. Reject unsupported keys and out-of-range overrides before acceptance.

| Key | Meaning |
| --- | --- |
| `seconds` | Positive finite seconds of active work for the request, including attached work. Count overlapping work once. |
| `correction_rounds` | Nonnegative integer for delegated Change. Zero allows only the initial candidate. |
| `agent_turns` | Positive integer ceiling per commissioned conversation, including resumed turns. |

Adapters declare additional keys under `limits.adapter` through `describe`. The service publishes `executions_per_project` and `agents_per_model` as positive concurrency ceilings configured separately from request allowances. Each applicable ceiling must have room before dispatch.

Serialize executions of the same change, including its construction run. Assign the next draw number when the waiting run starts, using the latest retained sequence. A completed change can immediately supply a parent while its run continues. Other changes and existing evidence stay available.

Limit concurrent execution assignments per project, defaulting to one. The same limit covers program benchmarks and ComfyUI renders. Bound agent assignments across projects by the configured model or endpoint. This service uses model identity. Waiting for a resource uses no slot for that resource. Release agent capacity during rendering and execution capacity during builder correction or scoring.

Start a work allowance when its assignment begins. Exclude Loam queue time, including waits between assignments. Exclude identifiable waits in the target’s own queue. If the adapter cannot distinguish target waiting from execution, count elapsed time after dispatch. Apply this accounting to Contract 2 deadlines. A queued activity spends no time of its own. A shared request allowance can still expire while another part of that request is working. Record wall-clock timestamps as observed. A caller’s separate exploration budget remains its own responsibility.

## 7. Review walks

1. **Publish a preview.** Prepare an earlier preview from F. Refuse an incompatible control, then accept a corrected request with the same handle. A later canvas edit affects neither artifact nor reference. A second use of the accepted handle fails.
2. **Follow [F](examples/README.md).** At 00:00:29 UTC F is complete. Its run rF and observation oF can still be live. Start a child immediately and queue another Execute on F. After rF ends with three attempted draws, the next run starts at draw four. Stopping the queued Execute instead leaves a stopped run consuming no draw.
3. **Choose the stop target.** In separate trials, stop rF and finish scoring retained files, stop oF and continue rendering, or stop F and end both. A separate Execute on F remains unaffected by a stop of F.
4. **Follow an Optimus try.** Keep the returned change ID. Read its retained run and attached answers, then request an independent observation across tries. Stopping the exploration requires Optimus to stop its separately commissioned work. Loam needs no exploration identity.
5. **Reconnect.** Close Studio during a run and reopen it. Match live entries to records without duplicate cards. After a service restart, preserve existing evidence, show inactive unfinished work and refresh a lost preparation explicitly.
6. **Stream work.** Accept two changes with one builder slot. Confirm the wait, acquisition and correction keep their original roots. Reconnect during execution. Replace recent history and confirm a separate Execute remains independent during attached scoring.
