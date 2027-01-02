# Loam implementation

The [PRD](PRD.md) governs project operations. The [reader](contracts/loam-project-and-inspection.md) reads ordinary records offline. It requires no service or domain adapter. A snapshot lazily indexes records and answer ownership for a single projection. Refresh clears the indexes. Records can change between first reads of different files. This is a view of live data without transaction isolation.

The [service](contracts/loam-service.md) uses FastAPI on loopback and accepts work on one event loop. Shared structural and semantic checks live in `loam.validation`. Other callers may use `validate_inputs`, `validate_limits`, `validate_rubric` and `usable_basis` with an error list. The [adapter](contracts/loam-adapter.md) supplies domain checks. Review handles survive refusal or failed staging. Acceptance scans a fresh project snapshot off the event loop before checking review ownership. The engine writes the accepted record before exposing activity and consuming the review. Stop signals active work immediately. For a historical ID it checks the records off the loop and looks for a live owner again before replying.

The service and installed callers share `loam.adapter.load`. The optional [workflow inspection interface](contracts/loam-adapter.md#optional-workflow-inspection) provides domain-specific scalar definitions and sample controls. A client can open recorded evidence without this capability. The adapter interprets the graph and controls. Loam resolves recorded files and preserves submissions.

Review handles are process-local. Each capture has its own directory under the project’s `.loam/reviews` so the service can discard it without touching other reviews or writing private files to shared temporary storage. The next preparation for that project after restart cleans up abandoned captures. Acceptance stages the executable and nonshared companions under the new change before consuming the handle. A shared reference image stays at its project path. Only isolated output writers create a run output directory. The reader resolves shared files by record and never scans shared roots. Retry can refer to that retained source. The caller owns workspace retirement, selection and branch placement. An independent observation records what was asked. Only the caller knows whether it authorized a change to future criteria.

The service reports configured builder and judge selections without probing the inference server. Capacity is keyed by model across projects. There is no separate endpoint capacity setting.

Each job owns its deadline, scoped stop signals and capacity accounting. A terminal write failure keeps the computed result in memory and the activity visible for publication retry. Closing the process loses that retry. The engine never replays the operation. Attached run questions use the computed terminal result while publication is pending. Independent observations still require an ended run on disk.

Work constructs the candidate and handles bounded builder correction. Each attempt records usage once on the change. A correction records the failed stage and objections before the next Builder call, then retains the candidate delta. A failed provisional execution that triggers repair remains in correction history even if the repair is interrupted. The [change record](contracts/loam-project-and-inspection.md) tracks the latest Builder batch independently of retained files and execution. Each new submission clears the previous validation warnings. A run report holds submissions until the first output or draw outcome establishes a sample. The first success fixes the change. Subsequent draws and scoring may continue. Stopping an execution leaves scoring active for retained subjects. Expiry ends attached work as well. Model capacity waits pause accounting for the assignment. When the model returns, edits and scoring count against the allowance and the adapter receives an updated deadline. A target queue pauses budget accounting while the adapter still owns the submitted job. Stop and expiry give the dispatched adapter up to six seconds to cancel its target and report known late files before Loam cancels the call. Local capacity waits have no dispatched job to settle. Output scope derives from the canonical project directory and change ID, so moving or copying a project changes that scope.

Logs identify operation IDs, causes, duration and unexpected failure sites without private exception arguments. See the [setup instructions](../README.md) for configuration.

The SDK keeps private transcripts under each project's `.loam/agents/config`. Loam appends one entry per attempt to `.loam/agents/index.jsonl`, including its owning record, usage position, assignment, system guidance, ordered image labels, outcome and SDK session ID. A failed start may have no ID. Corrections can share an ID. Existing archives remain in place. For offline inspection, launch a separate process with that project's config directory as `CLAUDE_CONFIG_DIR` and call `get_session_messages` with the recorded ID. This returns visible messages and tool results. The SDK transcript in `projects/` also contains metadata messages such as the full text of a loaded skill.

Local token accounting assumes LM Studio includes cache hits in its input total. Loam records available counts and elapsed time without publishing dollar estimates. Historical costs remain readable.

The builder receives small workflows inline and submits a structured patch and changed controls. Loam applies them through the adapter and validates the result. Validation defects and pre-success execution defects resume the same session. An unsuccessful model attempt restores the candidate and controls together. The builder uses native SDK skills from the [adapter's local plugins](contracts/loam-adapter.md). It can copy a named template or reference on request. Builder tools read workflows and controls off the service event loop. A replacement is staged separately so an interrupted read cannot overwrite the restored candidate. Only the assigned large candidate is readable through SDK Read. An SDK hook restricts Read to assigned text. A bounded prefix check rejects binary movies before workflow or SDK text reads. Image blocks use still detection before reading bodies. Builders see unavailable binding labels, never automatic movie frames. Adapter commissions keep simple mode and separate file assignments. The standard judge receives labelled images without tools.

`agent_turns` counts model responses across every attempt of a conversation, including corrections. Loam counts each distinct public `AssistantMessage.message_id` once per attempt, so blocks streamed from one response and parallel tool calls cost one. Synthetic messages cost nothing. A message without an ID costs one, which can overcount and never grants extra allowance. The SDK’s `ResultMessage.num_turns` is not used: it counts every streamed block and overstates parallel calls. A resumed session streams only its new messages. A failed, stopped or timed-out attempt is still charged for the responses it received, and an SDK in-session limit marks the allowance exhausted. The per-call SDK cap is the remaining allowance and the shared bound is unchanged. `seconds` and the submission limit stay independent. Each entry in the private attempt index records `started`, the responses counted, and the allowance remaining, so a refusal to start differs from reaching the limit in session.

On correction, the builder sees the instruction, the retained parent, template or reference and the batches applied since that basis was selected. A successful replacement starts a new batch history. For a rejected batch Loam reports the operation count, identifies absent top-level JSON Patch targets in the retained file and relays the adapter’s objections. Validation and execution defects instead call for additional edits to the applied result. Only what the objections require remains outstanding. Retained batches are not repeated.

The assignment separates the operator’s instruction from facts Loam holds: the working file, effective controls, build inputs and adapter inspection. The instruction may carry suggested mechanics. A request to change something is work to do. A belief about what is currently true is checked against those facts, which decide when they differ, and the summary says so. Build inputs are the binding keys available for use, each with its file’s basename, and are no evidence that any node uses them. A name inside the working file is not an available key. Execution input overrides are listed separately with their basenames, with or without an inspection. Directories never appear. A new workflow lists the starters of the current equipment, grouped by equipment and omitting a purpose the new-workflow guidance already states. Leaving a setting unchanged needs no control entry. The builder protects a setting for later edits only when the instruction or protected controls ask for it. Domain guidance, starter content and diagnostics stay with the adapter.

For an initial instruction on an existing workflow, the builder can also receive a compact [adapter inspection](contracts/loam-adapter.md#optional-workflow-inspection) of its starting graph and effective bindings. The graph stays available for editing. The inspection does not replace validation.

The builder sees construction input names on every submission and correction. A reference supplies a workflow, while its original inputs remain separate. For local inference, [loam.media](../src/loam/media.py) converts still WebP images to PNG in memory at their original dimensions. Animated WebP requires a still image. Project files and the files used for execution stay unchanged.

A summary alone can leave a valid candidate unchanged. The builder result has no separate signal for an instruction it could not fulfill. An already satisfied request and a reported inability can therefore both reach execution. Check the actual changes, controls and builder summary when assessing the result.

## Project activity

Each project has a transient feed owned by the service event loop. Jobs supply
the original acceptance time and record ID to every attached item. Slot waits
are observed at acquisition. The [adapter](contracts/loam-adapter.md#6-execute-and-report)
supplies display detail separately from queue accounting. Agent telemetry uses
SDK boundaries and installed skill names. Only assigned built-ins and exact
tools advertised by the SDK for configured MCP servers can appear by name. It excludes prompts, results and
transcript text. Progress never writes evidence.

[Contract 3](contracts/loam-service.md#live-project-activity) defines replacement
and history. The service opens the project manifest off the event loop.
A reader joins at snapshot creation without yielding the loop.
Each subscriber can queue 256 messages. Overflow closes its stream. SSE
transport sends time out after three seconds, including keepalives sent every
ten seconds. Shutdown has a four-second grace limit. Polling and Stop use
the original record and signal maps independently of the stream.

## Rubric authoring

[Adapter discovery](contracts/loam-adapter.md#authoring-catalog) supplies the method list.
Both agents use `loam.catalog.authoring_schema` and `authoring_description`.
`author_question` expands a selected output and `identify` recovers its method,
effective parameters and output. Callers resolve local material labels before submission.
Validation checks the catalog for every submission path. Scoring records unavailable
answers for unknown methods before dispatching the remaining questions.
Use `Reader.match` for questions and additionally `Reader.match_summary` for reductions.
