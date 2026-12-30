# Expected readings for Contract 1

Open [comfy](comfy/project.json) and [program](program/project.json) as separate projects. All records, timings and failures are synthetic. The examples use identical acceptance and start times. Queued work can have a later or null start. The small synthetic PNGs carry the example submitted graphs in their metadata. No ComfyUI render or model call was made. The program requires no package installation and writes no files. Its recorded timings are examples, not benchmarks.

## ComfyUI · Retry versus Execute

| Lookup | Expected result |
| --- | --- |
| Roots | [C](comfy/changes/C/change.json) is an imported 8-pixel-wide workflow with no run. |
| Children of C | E, D in newest-first order. Both have C as parent. |
| Submission for [D](comfy/changes/D/change.json) | Exact width 12 against C. C remains its parent. D retains an artifact and is eligible as a basis for repair. The [candidate failure](comfy/changes/D/runs/rD/run.json) remains visible. |
| Lineage of [E](comfy/changes/E/change.json) | E → C. E is an edited retry at width 16. Its diff starts at 8, never 12. |
| Runs of E | [r2](comfy/changes/E/runs/r2/run.json) and [rE](comfy/changes/E/runs/rE/run.json). Infrastructure blocked rE before a sample started. E completed. Executing it later needed no new change. |
| Files of r2 | One requested, one completed sample s2, one recorded [output f2](comfy/changes/E/runs/r2/outputs/card_00001_.png). Its graph matches E. |
| Observations of E | o3 and o2. Neither rD nor rE supplied output subjects, so neither has an observation. [o3](comfy/observations/o3.json) stopped with f2 intended and unanswered. [o2](comfy/observations/o2.json) still supplies a2, width 16. |
| Latest width of f2 | a2. The median over that selection is 16 px with coverage 1 of 1. |

For a file-presence check, use a disposable copy. Move f2 outside the run directory. The output remains recorded, its file becomes missing and a2 still reads 16. Returning the file under a different name makes it unrecorded. It never becomes another sample.

## ComfyUI · Delegation and seeded draws

[F](comfy/changes/F/change.json) follows E → C. The builder corrected an invalid output slot during validation. The correction shows that single edit. The final diff covers everything added to E. Builder output token count is unknown. The [layout](comfy/changes/F/companions/layout.json) belongs to the change.

This example uses an explicit project-relative `submitted.graph` and per-draw overrides. For a recorded `submitted.file` instead, use [SubmittedFile](../loam-project-and-inspection.md#6-reader-guarantees).

Apply each [rF](comfy/changes/F/runs/rF/run.json) override by JSON Pointer to a fresh copy of [F’s graph](comfy/changes/F/artifact/workflow.json). Compare with the PNG prompt metadata where present. The [controls](comfy/changes/F/controls.json) keep node 3 at 7 while node 4 advances.

| Sample | Seeds | Recorded outputs | Result |
| --- | --- | --- | --- |
| sF1 | 7, 40 | image1, mask1 | Completes F while rF continues |
| sF2 | 7, 41 | image2 | Completed with mask write failure |
| sF3 | 7, 42 | None | Failed after submission |

Three requested draws yield two completed samples and three files. [oF](comfy/observations/oF.json) has six answers. For `colored`, select aF1, aF3 and aF5. Two of three **files** have colored grain. The mask contributes false. Coverage is 3 of 3. The three text answers stand separately. The reference to f2 supplies context without making f2 a subject.

## Program · An output file is optional

[P](program/changes/P/change.json) is a complete candidate with a directory artifact and no construction run. [r1](program/changes/P/runs/r1/run.json) completes s1 and s2. [r2](program/changes/P/runs/r2/run.json) completes s3. All three have exit status zero and no output files. The ID r2 in the other project poses no conflict.

[Observation o1](program/observations/o1.json) selects all three samples across the two runs. Summarize its time question with the intended subjects s1, s2, s3 and answer IDs a1, a2, a3. The selected values are 0 ms, 4 ms and unavailable. The contributing IDs are a1 and a2. Total is 3, available 2, missing 1. Count is 2, median 2 ms and range 4 ms.

[Observation o2](program/observations/o2.json) measures s1 again. The latest available selection now contains a4 and a2. The historical selection remains valid. Selecting a1 and a4 together for the same summary must fail because both describe s1. Selecting only s3 and a3 returns count 0 and null median.

[Return to the contract](../loam-project-and-inspection.md)
