# Loam adapter contract

**Contract 2 · Agreed**

An adapter tells Loam how to work with one kind of executable artifact. Loam owns the request, construction loop, assignment of write locations, agent resources and records. The adapter owns domain interpretation and the actions that need it. A caller’s identity, tab, objective and search strategy never select adapter behavior.

This contract uses the records and outcomes in [Contract 1](loam-project-and-inspection.md) and the requirements in [Loam L1–L8](../PRD.md), [comfy-opt C1–C6](../../../comfy-opt/docs/PRD.md), [Trellis T3–T5](../../../trellis/docs/PRD.md) and [Optimus](../../../optimus/docs/PRD.md). The [service contract](loam-service.md) covers how clients review and submit work, receive progress and request a stop.

## 1. Calling an adapter

Loam discovers installed Python adapters through the `loam.adapters` entry point group. Each name identifies one domain adapter. Resolve the project’s named adapter explicitly and record the installed revision on each operation. Missing or ambiguous installations block new domain work. Offline inspection remains available.

The following are Python calls. Names express responsibilities. Calls that perform work or report results are awaitable. Values crossing into records use Contract 1. File arguments in calls are resolved locations. Loam translates them to project references for storage.

| Call | Result or effect |
| --- | --- |
| `describe()` | Identity, supported operations and declarations for review and validation |
| `equipment(settings)` | A plain list of resources configured for this project |
| `must_keep(requested, basis?)` | Protected control entries for the builder assignment, or an empty object |
| `check_request(kind, request, settings)` | Field-specific objections to an invalid submission before acceptance |
| `prepare(source, basis?)` | Captured executable, proposed controls, companions, warnings and unresolved fields |
| `editable_copy(artifact, companions, controls)` | An independently editable copy at the assigned destination, with any limitations |
| `apply_edits(candidate, edits, controls, changes?, basis?)` | Reconciled controls and diagnostics. Leave the working candidate unchanged on rejection and name the offending edit. |
| `validate(candidate, basis, controls)` | Checks performed, checks deferred and actionable diagnostics |
| `execute(assignment, report)` | One run’s submissions, samples, outputs, diagnostics and limitations |
| `observe(questions, subjects, report)` | Typed answers or reasons for unavailability as they become known |

Loam supplies each work call with the relevant project settings, read locations, any assigned write locations, applicable limits, remaining deadline and stop signal. Only accepted work can commission agents. Each invocation has its own context. Concurrent projects may use different servers. An adapter must never infer an active project, working directory, canvas or conversation from a previous invocation.

Installed adapters are trusted. Loam assigns locations and does not enforce filesystem permissions. The adapter must treat the named basis, references and inputs as read-only. The adapter may write only the assigned capture, workspace destination, working candidate, scratch or run files for that call. It may use configured external services within the assignment. Loam alone assigns public identities, publishes records, computes file deltas and coordinates conflicting writes. A report conveys facts to Loam. It cannot publish a change, schedule another project operation or select a successor.

`check_request` is a deterministic, side-effect-free call with no agent or network dependency. For create, update, change, execute and observe, return a list of `{field, message}` objections using dotted paths, or an empty list. A reviewed change includes the proposed `review_controls` alongside the submitted controls. Check required choices, references and control constraints. An unavailable execution dependency alone is never a reason to refuse.

### Values exchanged

Each work call receives `Context` in addition to the arguments above. Loam always supplies the resolved project directory as the required keyword `project_root`. `?` indicates an optional value. `Path` is a resolved local path, `Bindings` maps input names to paths or ordered lists of paths, and `Object` holds domain data. Diagnostic, Question, Subject, Value and the answer method follow Contract 1.

~~~text
Context = {project_root: Path, settings: Object, read_paths: [Path], write_paths: [Path],
           limits: Object, deadline: Time?, stop: StopSignal, agents: AgentFacility?,
           instruction: string?}
Basis = {artifact: Path, controls: Object}
Prepared = {artifact: Path?, inputs: Bindings, controls: Object,
            companions: [{role: string, path: Path, shared: boolean = false}],
            unresolved: [{field: string, message: string}], warnings: [string]}
Validation = {checked: [string], diagnostics: [Diagnostic], deferred: [string], warnings: [string]}

Assignment = {artifact: Path, controls: Object, inputs: Bindings, count: integer,
              first_number: integer, submitted_dir: Path, outputs_dir: Path,
              output_scope: string, prior_outputs: set[Path]}
execute reports
    progress(draw: integer, stage: ProgressStage, label: string? = null,
             value: integer? = null, maximum: integer? = null)
    submitted(draw: integer, evidence: Object)
    output(draw: integer, path: Path, media_type: string)
    late(draw: integer, path: Path)
    finished(draw: integer, outcome: "completed" | "failed",
             facts: Object, diagnostics: [Diagnostic])
execute returns {limitation: string?, diagnostic: Diagnostic?}

Evidence = {subject: Subject, facts: Object, files: [Path]}
observe receives [Question] and [Evidence] and reports
    answer(subject: Subject, question: string,
           result: {value: Value} | {unavailable: string}, method: Answer.method)

AgentAssignment = {role: string, instructions: string, files: [Path],
                   tools: [Tool], result_schema: Object, system_prompt: string?,
                   images: [(label: string, file: Path)]}
AgentFacility.commission(AgentAssignment) -> result matching result_schema
~~~

`stop` signals cancellation of this assignment. `Tool` is a selected tool available to the assignment. A missing prepared artifact requires a blocking explanation. Each deferred check names the check and why it could not run. Validation warnings describe known concerns, such as a bound loader without a path to any declared saver. Loam records them on the change without blocking acceptance or execution or requesting correction. Draw numbers begin at `first_number`. Loam binds draw diagnostics to sample IDs. Reserve the return diagnostic for a run-wide cause. The answer’s question is its local ID.

## 2. Discovery and equipment

`describe` works without contacting a running target. Describe each of the following in terms a caller can present and check.

- Adapter name and revision, artifact form, import sources, directory inclusion rules, editable copy support and exact edit format.
- Project settings, construction material, declared execution inputs, control types, variation policies, sampling capabilities and known constraints. Include required fields, allowed values, defaults, bounds and incompatible combinations where applicable.
- Measurements and question templates with names, scopes, types, units, bounds, choices, parameters and required evidence. Identify measurement revisions when available.
- Any domain limits. Loam supplies the applicable service and agent limits separately.

`equipment` returns entries with a name, short purpose, one payload (tool server configuration, SDK plugin directory, guidance text or named template files with new-workflow guidance) and an effect of `read`, `edit` or `queue`. These mean read only, edit an assigned working file or enqueue external work. Describe the actual exposed capabilities. A server exposing writes cannot be advertised as read only. Separate restricted configurations may appear as separate entries. Keep credentials out of public descriptions.

A `skill` value names a local SDK plugin directory with `skills/<name>/SKILL.md` files. For builders, Loam registers each local plugin with the SDK and enables its skills by qualified name (`plugin:skill`) through the native `Skill` tool. Use the plugin manifest name and the skill directory name. The `templates` map names local source files and `new_workflow` supplies introductory text. Include this text directly when starting from scratch. Exclude `new-workflow` from skill lookup for all assignments. An editing entry may supply `controls_schema`, a JSON Schema object for the changed controls in the structured builder result. The builder uses editing entries and read-only tool servers. Other read guidance stays with its consumers.

Consumers select entries directly. Studio can choose read-only node discovery, the builder can use editing guidance, and Optimus can use advice on sources of variation. No consumer needs another consumer’s installation or a mapping of roles to equipment. Live discovery of installed models and node definitions uses the configured project and explains missing access. Static declarations do not promise a particular resource is installed.

### Optional workflow inspection

Local callers use `loam.adapter.load(name)` for the same installed adapter discovery as the service. Check `isinstance(adapter, WorkflowEditor)` from that module before offering these read-only calls. Neither call writes a draft or commissions work.

- `await scalar_fields(settings, graph, controls)` returns a list of reliable scalar fields and an optional explanation of missing information. Use installed node definitions and the artifact's bindings. Each field names `node`, `class_type`, `field`, JSON Pointer `path`, current `value`, `type` (integer, number, text or boolean), nullable `min` and `max`, and string `choices`. Exact edits still undergo normal mechanical validation.
- `lock_controls(graph, controls, submitted)` takes the graph submitted for the selected sample, the workflow's effective controls and the sample's recorded `submitted` object. Return complete controls fixing each stochastic source to its submitted value. Preserve frozen constraints and integer precision. Raise `ValueError` on insufficient or inconsistent evidence. Callers resolve effective data inputs separately, applying the run's overrides to the change's inputs.

An adapter may independently provide `WorkflowInspector` from `loam.adapter`. Check `isinstance(adapter, WorkflowInspector)` before calling `await inspect_workflow(settings, graph, controls, inputs)`. The caller supplies the project settings, parsed workflow object, effective controls and a mapping from input names to display filenames (one string or an ordered list per input). For an execution, overlay its overrides before taking filenames. Never pass private paths as display names.

Return a compact text summary for the reader of this workflow. Distinguish a declared input from its use in the graph and current resource evidence from unavailable information. Filenames are labels and cannot establish file availability. This read-only snapshot conveys no instruction, validates no request and grants no authority. Use `await loam.adapter.workflow_summary(adapter, settings, graph, controls, inputs)` to bound the read. It returns no summary if inspection fails or is unsupported, leaving the workflow available. Cancellation propagates.

### Authoring catalog

`describe().methods` is a list of declarations. Each has a stable `name`, concise `description`, `scope`, required `evidence` description, `parameters` and `outputs`. Parameters are objects with a name, type (text, number, integer, boolean, choices or reference), required flag and optional default. Choices are distinct nonempty strings. A reference identifies a file. Outputs are [Question](loam-project-and-inspection.md#5-observations-and-summaries) templates. Their IDs name outputs within the method. Include type, scope, units and any bounds.

Direct outputs map by unique measurement name. Unnamed judgments map by type and whether choices are declared. Distinguish any further templates with distinct measurement names. Parameters named text, min, max and choices populate those Question fields. Other parameters go in Question.parameters. Resolve defaults before grouping or submitting. Editors group by method and effective parameters only while authoring. Each selected output becomes one flat question with its own local ID and zero or more compatible summaries. No group identifiers persist.

### Optional media inspection

An installed adapter may implement `MediaInspector`. The caller authorizes the path before use. Both methods are asynchronous, bounded, read-only and cancellable. No offline reader depends on them.

- `inspect_media(path)` returns immutable `MediaFacts` with kind (image, video or unknown), media_type, optional width, height, duration_seconds, codec, has_audio and frame_count. Report frame_count only when full validation counted the decoded video frames. Leave it unknown on partial inspection or sampling. Report a MediaIssue and reason for unsupported media (`unsupported`), missing decoder (`decoder`), invalid content (`corrupt`) or exceeded limits (`limit`). Distinguish temporary capacity exhaustion (`busy`), cancellation (`cancelled`) and unavailable file access (`unavailable`). Callers can retry a transient failure. Inspection alone establishes neither browser playback nor full stream validity.
- `media_frame(path, time_seconds)` takes a finite clip-relative time and returns one bounded still as `MediaFrame` with content bytes, media_type, actual clip-relative time_seconds, stream pts and rational time_base string. Raise `MediaFrameError(issue, reason)`, a ValueError with a typed issue and actionable message, for an unavailable frame. Keep requested time and source identity with the returned facts. Derived frames have no output or sample identity. Studio owns authorization and cumulative reply budgets.

## 3. Review and manual editing

`prepare` reads the specified file, directory, save or preview into an independent capture. When importing a directory, resolve each selected member inside it with `loam.paths.project_path` before reading it. For a child, Loam passes the parent’s artifact and effective controls as `basis`. Omit it for a root. Retain the policy of each unchanged source. Ask for confirmation only for new, changed or ambiguous sources. A preview supplies actual seed values even when the policy comes from the parent. An advanced seed alone does not change the source’s identity.

Return the executable file or tree, relevant input associations, proposed controls, companions by role, and field-specific warnings or blockers. Identify what is known and what still needs confirmation. Use no inference or execution. Loam compares the captured executable with the selected basis. No change exists yet.

A caller can resolve choices, supply a summary and review the result. If a choice changes the executable, show the resulting candidate and diff before approval. On approval Loam retains the reviewed material and final choices. Validation checks that same material. Never repeat conversion or reopen a mutable source to reconstruct the approved request. A deliberate refresh prepares a new capture. Import retains an independent root without a run.

`editable_copy` takes the retained artifact, available companions and effective controls of an ended change, including a failed one with a useful edit. Write a new editable representation for the operator. Preserve execution semantics and reuse layout where possible. Report a lossy or impossible conversion. `ctx.inputs` binds the change's construction inputs overlaid with the inputs of its initial `submission.execution`, when present, so the copy can restore media associations. Later runs never contribute. For an unusable input, raise `ValueError` with an operator-safe diagnostic. Loam refuses an existing destination and leaves it untouched. Never overwrite the source or treat a saved workspace as managed evidence. Trellis owns the workspace, its parent, rubric, preview directory and publication decision.

### ComfyUI

Use formatted API JSON as the executable. Accept API JSON, ordinary saves and previews with sufficient graph evidence. Resolve bypasses, reroutes, primitives and linked values or identify the affected nodes and unresolved inputs. Preserve useful layout separately. For a preview, use its recorded graph and actual seeds, explain any unknown variation policy and return the selected image as a `reference_image` companion. Set shared only for a reference_image that is a stable original under the open project. Snapshot executable and layout into capture storage. Require explicit import before using media outside shared roots. Missing graph evidence blocks preview publication. Later canvas changes have no bearing on the capture. For reopening, combine executable values and links with compatible layout. Stale layout cannot override executable values.

## 4. Constructing one change

`must_keep` is a synchronous, read-only call. Return the protected subset of the controls using the same rules as edit application and validation. Loam identifies these choices as protected in the initial assignment. For ComfyUI, include explicit randomness rows and all requested or inherited frozen paths.

Loam establishes a private working copy of the parent or a fresh destination. References provide context and may supply a working copy without changing the parent. Loam preserves the request separately from the working files.

| Source | Who writes the candidate |
| --- | --- |
| Import or complete candidate | Loam installs the reviewed capture unchanged. |
| Exact edits | The adapter applies the declared edit format in order against the working copy. Reject unsupported or inapplicable edits without exposing a partial application as the requested result. |
| Instruction | Loam commissions a builder with the instruction, context, basis, references, inputs, requested controls and selected adapter equipment. The builder submits a `summary`. Both ordered `ops` and changed `controls` are optional. Omission means no edits of that kind. When starting from scratch it can select a named template or reference with `start_from(name)`. An edit may start from a named reference. The assignment lists short reference names and titles. `read_reference(name)` returns the compact workflow without changing the candidate or controls. Loam attaches verified stills labelled by input name. Keep movie bindings visible by name without forwarding movie bytes or inferred frames. A correction summary describes the whole change. |

1. Loam applies a submitted edit through `apply_edits` and validates the candidate and effective controls before execution. Pass the same parent basis, including effective controls, to both application and validation. Omit the basis for a new workflow. For exact edits omit the changes argument. The adapter checks the supplied controls without reconciling them. For delegated work pass the current controls and an object of changes, possibly empty. The adapter reconciles the controls against the edited candidate and returns `(controls, diagnostics)`. On rejection return the original controls and preserve the previous file. A fresh model attempt restores both the candidate and controls, including absence of a candidate. A correction keeps applied edits and resumes the same session with the defects. Allow at most three submissions per validation sequence within the configured correction and work limits. Check the actual editable surface. Return independent objections together, with location, cause and any check requiring a live resource or execution.
2. With no execution requested, successful validation completes construction. Otherwise Loam calls `execute` for the requested count. A usable first sample fixes the artifact and counts toward that total.
3. Only an instruction permits correction. If validation or execution establishes a candidate defect before any completed sample, Loam may resume the same builder assignment within its limits. Return the objections, preserve context and validate each revision. An unavailable dependency, stop, exhausted allowance, unknown failure or poor score cannot authorize edits.
4. While correction remains possible, keep execution evidence attributable to the candidate. If the builder changes it, Loam records the superseded attempt in ordered correction history with its cause, timing and correction delta. Usage is recorded on the change. Its files never enter the gallery. If retained, its execution becomes the construction run, even on failure. Never render the first sample again to establish a public run.

Loam keeps the final diff against the actual parent and any useful failed edit. Apply the [construction outcome table](loam-project-and-inspection.md#which-outcome-belongs-where) to the retained candidate.

Validation fails only on an established artifact defect. Perform all available checks. Defer blocked checks and list them in the change diagnostic details. Classify the underlying cause even if an upstream validator returns `valid: false`. A required missing model, node, media file or decoder is a `dependency`. An unreachable ComfyUI instance is `infrastructure`. Neither alone establishes a defect. For delegated validation, `Context.instruction` carries the original instruction so a specifically required missing model stays a dependency. A builder’s free choice of an unavailable model remains a correctable defect. Keep dependency diagnostics even alongside a defect, and send only the defects for correction.

With an artifact and no known defect, complete construction and preserve the diagnostic. If the same blocker prevents requested execution, record a failed run and let the change point to its diagnostic, including deferred checks. The operator can Execute that change after restoring the resource. If the builder could not produce an artifact at all, construction fails without a run.

### ComfyUI editing and controls

comfy-opt accepts RFC 6902 JSON Patch against API JSON. For example, [D](examples/comfy/changes/D/change.json) requests `[{"op":"replace","path":"/1/inputs/width","value":12}]`. A delegated builder uses structured patches, templates and node inspection. Address randomness by workflow path. Treat a requested randomness entry as explicit when its row differs from the parent’s effective entry at that path or there is no matching parent entry. An unchanged inherited entry may be edited. Freeze an inherited value to lock it. Preserve explicit choices and frozen values. Keep media bindings unless the builder rebinds an existing loader to another compatible supplied input. Default new sources to fixed and remove obsolete entries.

The control document describes randomness sources and their roles, targets, allowed policies and settings, frozen values and declared data inputs. Common constraints may come from the adapter declaration. Keep actual choices with the candidate. An import or publication requires review of unresolved sources. For an exact edit the supplied controls must fit the result. The adapter reconciles delegated control changes as nodes change, honoring explicit choices. Report a conflict if a shared source cannot vary independently of a locked value. A widget name alone cannot establish a source’s meaning.

Resolve file associations by shared project path, including annotated results. Retain legacy still-only `controls.images` and its first-item list handling. For movie and mixed graphs use `controls.slots` containing MediaSlot records (node, widget, kind, binding) and `controls.savers` containing MediaSaver records (node, kind, minimum). Node IDs are strings. Kinds are image or video. Each slot binds one file. Reject conflicting maps, incompatible shared bindings and wrong kinds. Native LoadVideo uses file and LoadImage uses image. A basename alone cannot identify a file. If loaders for the same binding conflict, return no executable. The caller must resolve the conflict before approval. Identify unavailable inputs and require explicit import of external or legacy files before binding. Changes to configuration or variation policy require a new change. A catalogue of editable optimizer parameters is outside this contract.

## 5. Agent access

Loam uses the same commissioning facility for its builder and for assignments requested by an adapter. Supply a role label, instructions, relevant inputs, permitted tools and expected result. The role is an accounting label chosen by the requester. Loam has no fixed role registry. Loam selects configured models, handles credentials, bounds concurrent access and time, propagates stop and records usage once against the owning operation. Unknown counts stay unknown. A waiting renderer needs no active model slot.

Favor tools that inspect only relevant material and write results mechanically. The builder submits structured edits, control changes and a concise summary. Loam applies the edits to the working copy through the adapter and validates the result. Assignments may include ordered still image labels and local text files. SDK Read is confined to assigned text. Loam attaches each label and image in order before the questions. The standard judge uses no tools and returns answers keyed to the requested pairs. Neither assignment needs to generate a project record. Preparation, editable copy, exact application, validation and ComfyUI rendering require no agent. Studio’s own conversation remains independent.

## 6. Execute and report

### Optional live detail

Await `progress` with the assigned draw number. `ProgressStage` is one of `submitting`, `accepted`, `queued`, `executing`, `executed`, `cache`, `node`, `step`, `error`, `unavailable`, `retrieving`. Use safe display facts only. For comfy-opt the target reports queued, executing, executed, cache, node, step and error. The adapter reports the remaining stages. Only report acceptance after confirmation. A submission record may describe a failed attempt. Leaving a queue alone cannot establish execution.

Each stage except step is a transition, clearing the prior reading. Identify a node by class and identifier, for example `progress(1, "node", "KSampler · node 5")`. Follow with `progress(1, "step", "KSampler · node 5", 18, 30)` to replace the node-local reading without adding history or restarting its clock. A second KSampler has its own node identifier and start. If visibility is lost, report `progress(1, "unavailable")` and continue normal checks and retrieval.

Progress is best effort. Drop failures without delaying or interrupting work. It has no bearing on deadlines, queue accounting, diagnostics, submission, output or finished evidence. Never include private inputs, tool payloads or raw errors.

### Required evidence

Loam supplies a fixed candidate, effective controls, bound data inputs, requested count, starting draw number, isolated submission directory and optional isolated output location. An isolated writer creates outputs_dir on demand. A shared writer may save directly into the project's additive media store. Report the absolute path of each verified regular file inside project_root. Check prior_outputs for this change, including superseded draws and known late files. Never report any of those files again. Use the same call for construction and later Execute. The adapter owns domain scheduling within that run. Loam owns the count already recorded for the change.

`output_scope` is opaque, stable across executions of one change in its project directory and distinct across changes and project copies. Route managed outputs by this scope. Never derive change identity from assigned file paths. Report submitted settings even for a cached repeat. Report neither files nor completion for a wholly cached repeat. For a mixed draw, report only fresh files and explain cached branches in the limitation.

Until one sample completes, submit only one draw at a time. A candidate defect before that point ends the call immediately after reporting the failure, leaving the remaining draws unqueued. Loam decides whether correction is allowed. After the first completion, attempt every remaining draw despite individual failures, subject to stop, limits, a sampling limitation or a blocker that prevents further execution.

- Identify each attempted draw consistently within the assignment. Report what was sent even on failure. A shared graph with per-draw overrides is sufficient. Preserve material transformations and known substitutions. Loam maps local draw and file handles to stable IDs.
- Report files as available with their owning draw, assigned path and media type. Report each sample’s completion or failure immediately with facts and any diagnostics. Preserve partial results. Loam must be able to finalize construction while the call continues.
- Finish with the known limitations and any remaining cause. A cached repeat without a new realization contributes no sample. Explain a shortfall. Loam derives counts and terminal outcomes. Stop submitting promptly on cancellation and target only this assignment. Use `late` for exact validated paths known during bounded settlement after Stop. A draw with only late files retains its submission and stop cause without a sample. Omit `finished` and `output` for that draw. A file arriving after closure remains unrecorded.

comfy-opt uses the project’s native ComfyUI API to submit the reviewed graph with permitted overrides, track its prompt ID, validate fresh output paths in place, collect structured results and cancel that job. Never interrupt unrelated work or clear a shared queue. If targeted cancellation is unavailable, stop local collection and report that the external job may finish.

For ComfyUI one queued prompt represents one draw. A batch of four files or an image and mask from that prompt still yield one sample. Still-only completion requires at least one usable assigned output. In a movie workflow require one unambiguous verified movie per SaveVideo and at least one verified still per SaveImage. Record required routes with the submitted graph. Report only verified original deliveries as outputs. Record measured MediaFacts by project-relative path in `facts.media`, producers in `facts.producers` and objections by saver. A poster cannot fulfill a movie delivery. Unless wholly cached, fail a draw missing any required fresh delivery, including a partially cached draw. Keep every genuine survivor on the failed sample. Report rejected branches alongside surviving files. Honor fixed, randomized and incrementing sources. Increment from the declared start using the change’s draw sequence across runs. When only one realization is possible, explain the limitation without silently unlocking a seed. Record submitted values and routing. No audit of ComfyUI internals is required.

## 7. Observe and report

Loam resolves the effective rubric and subjects under [Contract 1](loam-project-and-inspection.md#5-observations-and-summaries). Call `observe` with the requested questions and selected subjects, including their facts, relevant files and resolved question material. A request can span runs and changes. Loam may call `observe` several times for one observation as samples finish. Pass each applicable pair once and wait for the run to end before asking run questions. Start the record at the first applicable retained subject even if judging starts later. Skip empty work. No execution or builder is needed to observe existing subjects.

The adapter performs measurements directly. For judgments it selects relevant files, questions and domain instructions and can call Loam’s standard judge. Return independent answers. The adapter may share computation and group calls. A missing reference affects only its question. Account for all outputs including masks. Return unavailable with a reason for movie subjects on still-only questions. Never forward movies or automatically sampled frames to a judge. Keep reference material separate from subjects. Supply references and rating anchors. Loam handles model access, typed result collection, bounds, choices and unavailable reasons. Report answers as they arrive, keyed by subject and local question, with method settings and actual model or measurement revision. Loam assigns answer IDs and times and checks each result against the definition.

Preserve zero, false and empty text. Report a specific unavailable reason for an attempted pair lacking a usable answer. Unattempted pairs remain unanswered on interruption. A corrupt file cannot discard sibling answers. Observation never changes execution status. Loam’s reader performs summaries over explicit answer IDs. Consumers make comparisons and decisions.

## 8. Failures

Refuse malformed requests at the affected field before acceptance. Once accepted, use Contract 1 diagnostics. Include a useful message, affected subject when known and domain details such as node, input or path. A rejection while applying a well-formed patch to an incompatible basis is a recorded candidate failure. The rejected change has `artifact: null` and `controls: null`. Neither the parent copy nor a partially applied patch becomes its artifact.

| Category | Example and response |
| --- | --- |
| `candidate` | Invalid link or unavailable model freely selected by the builder. Eligible for bounded delegated correction before success. |
| `dependency` | Missing inherited, operator-required or exactly specified model, node or image. Preserve the choice and identify what to restore. |
| `infrastructure` | Target unreachable or out of memory. Report the failure without changing the artifact. |
| `limit` | Deadline or allowance reached. End work and retain available results. |
| `stop` | Explicit stop. End the targeted work and retain available results. |
| `other` | Cause uncertain. Preserve evidence and avoid assigning blame to the artifact. |

Record a sampling limitation in `Run.limitation` and an unavailable answer on its pair. Never duplicate the same failure across the sample, run and change.

## 9. Review walks

- [ComfyUI](examples/README.md) exercises preparation, exact edits, a failed run and a later Execute. F adds delegated correction. Check that the first draw fixes F, the second preserves a file despite a branch failure, and the third still records submitted seeds. Six judged answers cover three files.
- [Program](examples/program/) declares a source tree and entry point. Preparation copies the declared files and editable copy returns a working tree. An exact edit could use a file patch. A builder can submit a source patch and correct a syntax error after validation. One process invocation can complete with an exit status and no files. Observe measures elapsed time from sample facts and gives a reason where timing is missing. Only the retained candidate, executions and measurements are illustrated on disk.
- For a manual round trip, open F with its layout, render a preview, then change the canvas. Prepare the earlier preview and approve the captured candidate. A fresh execution uses the reviewed controls. Its reference image survives workspace removal and contributes no score.
