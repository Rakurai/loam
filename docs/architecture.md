# Loam implementation

The [PRD](PRD.md) governs project operations. The [reader](contracts/loam-project-and-inspection.md) reads ordinary records offline. It requires no service or domain adapter. A snapshot lazily indexes records and answer ownership for a single projection. Refresh clears the indexes. Records can change between first reads of different files. This is a view of live data without transaction isolation.

The [service](contracts/loam-service.md) accepts work on one event loop. Shared structural and semantic checks live in `loam.validation`. Other callers may use `validate_inputs`, `validate_limits`, `validate_rubric` and `usable_basis` with an error list. The [adapter](contracts/loam-adapter.md) supplies domain checks. Review handles survive refusal or failed staging. The engine writes the accepted record before exposing activity and consuming the review.

Each job owns its deadline, scoped stop signals and capacity accounting. A terminal write failure keeps the computed result in memory and the activity visible for publication retry. Closing the process loses that retry. The engine never replays the operation.

Work constructs the candidate and handles bounded builder correction. Each attempt records usage once on the change. A correction retains the preceding objection and candidate delta. A run report holds submissions until the first output or draw outcome establishes a sample. The first success fixes the change. Subsequent draws and scoring may continue. Stopping an execution leaves scoring active for retained subjects. Expiry ends attached work as well. Output scope derives from the canonical project directory and change ID, so moving or copying a project changes that scope.

Logs identify operation IDs, causes, duration and unexpected failure sites without private exception arguments. Private SDK transcripts stay in the project. See the [setup instructions](../README.md) for configuration.
