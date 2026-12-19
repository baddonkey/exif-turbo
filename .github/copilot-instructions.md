# Copilot Instructions — donkeylens

## Project Overview

Cross-platform image EXIF metadata search and indexing tool with CLI and
PySide6 GUI. Scans image folders, extracts EXIF metadata, stores it in a
SQLite index, and provides fast full-text search over that data.
See [README.md](../README.md) for the full overview.

Consult the relevant specification when changing project behavior:

- [Project Specification](../docs/specs/project-spec.md)
- [Image Sets Specification](../docs/specs/sets-spec.md)
- [Custom Tagging Specification](../docs/specs/tagging-spec.md)

## Tech Stack

- Python 3.11+
- PySide6 + QML (Qt Quick / Material style)
- Type hints everywhere, mypy-strict compatible
- Dependency management: pip with `pyproject.toml`
- Testing: pytest
- Distribution: standalone binary via PyInstaller

## Project Structure

```
src/donkeylens/
├── data/                          # Repository layer — SQLite access
│   ├── _connection.py             # Shared SQLCipher connection helper
│   ├── image_index_repository.py
│   └── indexed_folder_repository.py
├── indexing/                      # Indexing domain
│   ├── image_finder.py            # File system scanning
│   ├── image_utils.py             # Image utilities
│   ├── indexer_service.py         # Indexing orchestration
│   ├── exif_metadata_extractor.py
│   └── metadata_extractor.py
├── models/                        # Domain types
│   ├── indexed_folder.py
│   ├── indexed_image.py
│   └── search_result.py
├── ui/                            # PySide6 + QML adapter
│   ├── app_main.py
│   ├── qml/                       # QML views
│   ├── models/                    # Qt list models exposed to QML
│   ├── providers/                 # QQuickImageProviders
│   ├── view_models/               # AppController & friends
│   └── workers/                   # Background QThread workers
├── utils/
│   ├── thumb_cache.py
│   └── thumb_crypto.py
├── i18n/                          # gettext translator + .po/.mo catalogs
├── config.py                      # App configuration
└── app.py                         # GUI entry point
tests/                             # Mirrors src/ structure
```

## Build & Run

```bash
pip install -e .                                        # Install in dev mode
donkeylens                                              # Launch GUI
donkeylens --db animals                                 # Launch with named database
```

## Testing

Activate the venv and run pytest from the project root:

```bash
pytest              # Run all tests
pytest -x           # Stop on first failure
pytest --tb=short   # Shorter tracebacks
```

### Running the full suite reliably (agent notes)

**Agents: use the `/run-tests` prompt** ([run-tests.prompt.md](prompts/run-tests.prompt.md)).
It starts `scripts/run_tests_logged.py --detach` and then repeats the 8-second
`--wait` until the last line is `RUN-STATUS: PASSED|FAILED|RUNNER_DEAD`. The agent
terminal returns early from commands running longer than ~10 s, so never run the
full suite as one blocking terminal command. Each run is written to
`logs/test-runs/<stamp>/` (`summary.txt` lists failed tests and crashed or
timed-out groups).

The full suite loads QtWebEngine, torch, and Vec1 native libraries. Two hard-won
rules keep runs from hanging or crashing:

1. **Never capture the suite's stdout through a pipe.** QtWebEngine leaves a
   native GPU/vsync thread (`QDxgiVSyncService`) alive at process exit. If a
   parent reads the child's stdout via an OS pipe (`subprocess.run(...,
   capture_output=True)` or a shell `|`), that leaked thread keeps the pipe's
   write end open and the parent blocks **forever** on EOF — even though pytest
   already finished. Redirect to a **file** instead (`stdout=<file>`), which has
   no EOF-deadlock. Set `PYTHONUNBUFFERED=1` so output isn't lost when
   `tests/conftest.py` calls `os._exit()` at session finish.
2. **Always run with `pytest-timeout` armed** so a wedged test self-aborts with
   a stack dump instead of hanging. The default `timeout = 120` /
   `timeout_method = "thread"` lives in `[tool.pytest.ini_options]`.


**AI tests must never download the CLIP model.** `AiIndexerService` tests mock
the model by patching the module globals
`donkeylens.indexing.ai_indexer_service._cached_model` /
`_cached_preprocess`, or by setting `service._model` (honored by
`_ensure_model_loaded`). A test that triggers the real ~605 MB download will
fill the disk (each run writes to a fresh temp dir) and cause the very
crashes/hangs above. If tests start hanging, **check free disk space first**.

## Conventions

- Follow the standards defined in the `senior-python-engineer` agent for
  design, testing, and code style.
- Use `src/` layout with a top-level package.
- Separate domain logic from infrastructure (ports & adapters / hexagonal style).
- Keep modules small and focused — one concept per module.
- Name tests descriptively: `test_<unit>_<scenario>_<expected>`.

## Agent Reference

| Agent | Purpose |
|-------|---------|
| [senior-python-engineer](.github/agents/senior-python-engineer.md) | Default coding agent — senior IC style, opinionated on design, testing, and Python standards |
| [code-reviewer](.github/agents/code-reviewer.agent.md) | Read-only code review — SOLID, tests, types, coupling |
| [documentation](.github/agents/documentation.agent.md) | User manual, README, release notes, and documentation artifacts including the PDF |

## Customizations

| Type | Name | Purpose |
|------|------|---------|
| Instruction | `testing-conventions` | Auto-applied to `tests/**` — naming, AAA structure, fixture patterns |
| Instruction | `documentation-workflow` | Auto-applied to `docs/user-manual.*` — consult the documentation agent and regenerate the PDF |

## Agent Behaviour Rules

- **Only commit or push when the user explicitly asks for it in the prompt.**
  Do not commit, stage, or push as a side-effect of any other task.
