# Loam · Project operations

**Product requirements**

An operator or an automated caller can construct an executable artifact, run it and examine the evidence later. The same work has the same meaning regardless of who requested it. A project remains useful without an optimizer and readable without a running service.

Loam comprises a persistent local service for project operations and a shared reader for project facts. A domain adapter supplies the expertise for a particular kind of artifact. The [worked projects](contracts/examples/README.md) illustrate the same evidence model for ComfyUI image generation and a program reporting test outcomes and duration.

## Requirements

**L1 · Start and inspect.** Serve local callers only. Loam owns project defaults, adapter configuration, and the model settings, credentials and limits for agents it commissions. Discover available domains and supported inputs, settings, questions, limits and defaults. Start empty or retain an independent copy of an existing artifact without inference or execution. An imported artifact becomes a root change with no run. For directory imports the adapter specifies which files belong. Opening a project must preserve existing work. Explain invalid requests at the affected field before accepting work. Resolve relative sources from the open project. Never depend on an implicit active project.

**L2 · Construct.** A change may start from scratch or from one named parent, with optional references. A caller can delegate an instruction, specify exact edits or supply a complete candidate. Keep the accepted request, reviewed candidate, input references, original rubric and relevant controls stable during work. Operators keep external files stable at recorded paths. Loam does not detect replacement. Never write into a parent, reference, external input or editable workspace. Retain the original submission for inspection and reuse even on failure. Keep the actual difference from the basis and an available summary. The submitted summary cannot substitute for the actual difference.

A caller can request an independent editable copy. Review captures the selected source and any reference image against the chosen basis. Later workspace changes must leave the reviewed material intact. Publication can run the captured workflow afresh. A preview remains an unscored reference. Multiple reviews can reference one additive project original. Capture executable and layout independently. Keep temporary review files private to the project that owns them.

Only Loam records construction relationships. Each parent or reference points to existing work. Multiple children can share a parent. Any ended change retaining an artifact can supply a parent or workspace, including a failed or stopped change. An attempt without an artifact cannot. Retained artifacts, their lineage, sampling policy and original rubric are immutable through supported operations. Submitting a revised request against the same parent creates a distinct change and preserves the earlier attempt. A completed change can acquire further runs and observations. A project has no shared current change, branch reservation or experimental ranking.

**L3 · Deliver a usable change.** Validate the assigned artifact against the editable surface and domain constraints. Construction without execution can finish on successful validation. When execution is requested, a first completed sample finalizes the artifact and counts toward the requested total. Later sample failures cannot trigger a rewrite. If infrastructure prevents execution of a validated artifact, construction completes and the run fails. Execute can try the same artifact later. If the artifact itself prevents completion and no correction remains, construction and its final run both fail. An execution of a superseded candidate belongs to the correction history.

A delegated builder can make bounded corrections in the same assignment. Keep objections, corrections and causes in order. Return mechanical diagnostics to the builder, preserve useful context and validate corrections before execution. An infrastructure failure or disappointing score does not authorize a repair. For exact edits and complete candidates, deliver precisely what was specified or report failure. Never silently repair them. Retain a failed construction's useful final edit and diagnostics for inspection. Keep the cause visible even if no artifact was produced.

**L4 · Execute.** Run an existing change without a builder or planner. Hold its configuration fixed. Distinguish declared data inputs and stochastic variation from configuration edits. Record start and end times for changes and runs, and the adapter identity and revision for each run. Retain input references, submitted settings, material runtime transformations, diagnostics and associations between samples and outputs. Distinguish requested draws, completed samples and file count. The adapter defines completion. In workflows with required movie deliveries, retain verified originals from failed samples without counting them as completed. One movie remains one output regardless of embedded audio or extracted evidence. A program can complete without writing a file. Repeating a run preserves earlier outcomes. Record shared originals in place. Only reported associations establish provenance. Keep known late files visible outside scored evidence.

**L5 · Observe.** Ask for typed measurements or judgments independently about specified runs, samples or outputs, including subjects spanning changes. A later question produces no retroactive answer unless explicitly requested. Keep the full effective rubric, intended subjects, time, method, relevant model or measurement revision and results for each observation request. Zero, false and empty text are values. Distinguish unavailable evidence from an unanswered question. A failure affects only the work it prevents. Keep valid still answers in mixed runs and report unavailable operations on movies explicitly.

Expose the adapter’s parameterized methods through discovery. Resolve defaults into flat questions. Validate registered methods before accepting new or inherited work. Preserve unknown methods as unavailable evidence. Use the same definition matching for inspection and display.

A run can be scored as part of the same submission. Scoring creates an ordinary observation with its own outcome. Successful execution stands even if observation stops. An empty rubric requires no scoring. The default is the original rubric. Callers may supply a different rubric or skip scoring for both standalone execution and execution within a change. The run describes what happened. The observation records what was asked.

**L6 · Preserve and summarize evidence.** Later judgments add evidence without replacing prior answers. Let readers identify the exact answers used in a summary. Reduce explicitly selected answers using declared counts, fractions, medians and ranges. Show total, available and missing coverage. Repeated judgments of one subject never increase the sample count. Aggregation needs no service job, agent or stored mutable score.

Question names alone cannot establish equivalence. Expose full definitions, including wording, type, scope and applicable parameters, along with methods and data inputs. Consumers choose evidence for display or a conclusion. Loam supplies neither fitness nor an adoption recommendation.

**L7 · Own accepted work.** Change, Execute and Observe each have a readable record on acceptance, including while queued. Track actual start separately and expose progress and outcomes independently. A submitting process can exit. Work continues while the service is running. Make visible changes discoverable promptly so callers can refresh automatically. Coordinate conflicting writes while permitting unrelated changes in one or several projects to proceed. Provide constrained access to reasoning agents when requested by adapters. Bound work, expose applicable limits and report usage by operation and role where known. Distinguish unknown usage from zero.

Stop the requested work without interrupting unrelated work. Keep available results and explain where work stopped. An external render may finish later. Unexpected service loss carries no recovery guarantee for unfinished work. Completed records remain readable. Crash recovery, automatic replay and duplicate suppression are outside scope.

Give local observers an immediate view of current project work and recent transitions, then report changes as they happen. Relate each live item to the independent request that started it, including attached work after the request’s own record ends. Expose when the operation and its current stage began. Distinguish waiting for model capacity, execution capacity or the target queue from assigned work awaiting a model response.

Surface observed agent assignments, requests, skill and tool activity, corrections, validation, execution, scoring, stops and outcomes. Include available timings and usage. Generate updates mechanically, without model narration or private payloads. Keep recent history bounded. Losing observers or progress information must leave work, limits, evidence, stop behavior and offline inspection intact.

**L8 · Inspect offline.** A shared reader exposes structured facts about lineage, edits, runs, observations, failures and available files. Readers can traverse parent, child and reference relationships without interpreting private consumer records or adapter storage. Completed work and summaries remain accessible after moving the project, without the original inputs, models or execution environment. Further execution may require stable external inputs. Identify missing dependencies when needed. Keep credentials out of project evidence.

## Acceptance examples

- Two callers construct siblings from A. One supplies an invalid candidate. The other succeeds after a delegated correction. A is unchanged. Outcomes and reported usage remain attributable to each request, and both are visible in project history.
- Four samples are requested. The first produces an image and mask. A later sample fails. The workflow remains fixed and both files survive a scoring failure.
- A measurement returns zero, another four and a third is unavailable. The median is two with coverage two of three. Repeating a judgment leaves the earlier answer independently retrievable.
- Close the caller during execution. Inspect the result from another caller. Then stop the service and recompute a summary with the reader.
- With one builder slot and two changes, show only the assigned builder as working. The other is waiting for capacity. A correction stays under the original request.
- Observe scoring continuing after a run ends while a later Execute on the same change proceeds. Show two independent operations. Disconnect a reader and confirm both continue.

## Ownership

Loam records lineage and evidence. Adapters interpret artifacts and submitted settings. Callers own branch organization, workspace retirement, criteria inheritance, exploration decisions and presentation. A caller can restrict additional scoring to a leaf while Loam supports observations across changes.

- [Contract 1 · Project records and offline inspection](contracts/loam-project-and-inspection.md)
- [Contract 2 · Adapter capabilities](contracts/loam-adapter.md)
- [Contract 3 · Local service](contracts/loam-service.md)
