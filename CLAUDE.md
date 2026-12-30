# Loam
Use docs/PRD.md and docs/contracts/loam-*.md as authorities.
Loam owns project operations, local service, offline reading and evidence.
Adapters own domain behavior. Studio and Optimus own their private records.
No dependency on sibling projects. No migrations, global active project or adoption.
Keep credentials and local paths out of commits. Trust installed components.
Use uv sync and uv run loam-serve on loopback.
Check with uv run ruff check src and uv run mypy src.
Exercise important behavior with focused checks in disposable projects.
Work locally. Never push, create PRs or edit remote issues.

Follow the shared [code](../trellis-program/docs/CODE_STANDARDS.md),
[documentation](../trellis-program/docs/DOC_STANDARDS.md) and
[test](../trellis-program/docs/TEST_STANDARDS.md) standards. Isolated workers
use the program docs directory supplied in their assignment.
Read [architecture](docs/architecture.md) before changing record lifecycles.
