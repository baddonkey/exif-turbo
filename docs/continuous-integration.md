# Pull Request Quality Checks

The `Quality` workflow runs on pull requests, pushes to `main`, and manual
dispatch. It uses read-only repository permissions and cancels superseded runs
on the same PR. Tests run against Windows 2025 and Ubuntu 24.04 with Python
3.11 and 3.13, plus macOS 15 ARM64 with Python 3.13. These jobs validate tested
combinations; they are not certification of every Python version or distribution.

## Required Check

Configure branch protection or a repository ruleset to require **Required
Quality** before merging. That stable check succeeds only when every test-matrix
job and **Static Quality** succeed; failed, canceled, or skipped prerequisite
jobs fail the aggregate. Adding the workflow does not itself configure branch
protection. Ruleset changes require repository-administrator approval.

## Test Execution

CI synchronizes the committed dependency lock with uv 0.13.10 into the repository
`.venv`, using the `dev` extra. Linux installs Qt runtime libraries and uses Xvfb;
the other systems use their native desktop sessions. ExifTool is installed and
verified on every platform, preventing its missing-tool modal from intercepting
UI test input. The repository selects Qt rendering per platform; CI does not
force Qt's software scene graph on Linux or macOS. CI runs focused AI safety
checks followed by the complete `scripts/run_tests_logged.py` runner in the
foreground. The runner isolates each UI test file, writes subprocess output to
files rather than pipes, and enforces 120-second per-test and 900-second per-group
timeouts. Jobs have a separate 35-minute wall-clock limit. Native crashes fail
CI without automatic retries.

`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, and `DONKEYLENS_TEST_OFFLINE` are enabled
in test jobs. The last activates an autouse pytest fixture that rejects Python
socket connections before network access. AI tests must still mock model loading,
including cached weights: offline mode is not a substitute for mocks. This guard
does not sandbox subprocesses or native libraries; tests must not launch network
clients or native downloads. Dependencies are installed before test execution
and may use the network.

All run folders, summaries, JUnit reports, and crash/timeout logs are uploaded
even when tests fail. Artifacts are retained for 14 days. Inspect the failing
job's artifact rather than treating a missing report as a passing test group.

## Static Baselines

The Windows/Python 3.13 static job checks all Python under `src/` and `scripts/`
and all application QML. Python syntax errors and fatal QML parse diagnostics
always fail, including during baseline updates. Pyright 1.1.414 runs in basic
mode with Python 3.11 syntax/type compatibility and the active interpreter's
locked dependency stubs. The local SQLCipher stub describes the SQLite DB-API
surface used by the app; it does not change the runtime driver. Qt's installed
`qmllint` uses structured JSON output.

Existing diagnostics are explicitly recorded in `.github/quality/baseline.json`.
The gate compares counts by tool, file, rule, severity, and message, not line
numbers. New messages and increases in identical diagnostics fail; fixes pass.
Replacing an old error with a different one still fails. Removing and introducing
an identical message within the same file may offset counts; this is a debt
baseline, not proof of strict type safety or runtime correctness. Existing Qt
context-property warnings remain covered by runtime UI tests.

Run locally using the same locked dependencies as CI:

```powershell
uv sync --locked --no-default-groups --extra dev --python 3.13 --no-managed-python
.\.venv\Scripts\python.exe scripts/check_quality.py
```

Do not silently update the baseline to make a failing PR pass. When intentionally
changing checker versions or reviewed diagnostic debt, regenerate it with
`scripts/check_quality.py --update-baseline`, explain the changes in the PR, and
review the diff. The checker version is pinned; Qt and dependency versions come
from `uv.lock`. Raw JSON and a summary are uploaded as the `static-quality`
artifact and generated locally under the ignored `logs/quality/` directory.

## Performance

Large-memory AI benchmarks are intentionally excluded from shared-runner merge
gates. Run the reproducible commands in `docs/ai-performance.md` on an adequately
provisioned machine and attach measurements to performance-focused changes.

## Native Installer Builds

The `Native Packages` workflow runs on relevant pull-request changes and manual
dispatch. It builds Windows x64 MSI, Linux x86_64 and ARM64 DEB/RPM, and macOS
Apple Silicon DMG on native runners with the committed dependency lock. It
uploads installers as 14-day workflow artifacts; it does not publish releases,
create tags, change versions, or commit files.

After merging a release PR, reuse those installers instead of rebuilding
locally. Run from a checkout containing the release helper, with Python 3.11+,
an authenticated GitHub CLI (`gh auth login`) with release-write permission, and
enough temporary disk space for the downloads:

```powershell
python scripts\release_all.py 2.0.2 --pr 200
python scripts\release_all.py 2.0.2 --pr 200 --publish
```

Replace the example version and PR number. The first command checks CI and lists
the selected run without downloading or publishing anything. The second downloads
all six installers, checks that each bundle records the exact merged source
tree, and uploads them and `SHA256SUMS.txt` to a new draft. It verifies all
GitHub asset digests before marking the release as latest. It never replaces
existing releases or tags. If an upload or verification fails, inspect the
unpublished draft before deleting it or completing it manually.

If the PR artifacts expired, lack source-tree metadata, or do not match the
merge, dispatch `Native Packages` against a ref pointing to the release commit.
Once the build succeeds, add `--run <workflow-run-id>` to use those artifacts.

All builds require the pinned Vec1 extension. Unsupported targets fail rather
than silently shipping without AI search. The extension is compiled twice,
checked for reproducibility, and verified against its embedded SHA-256 after
packaging. On macOS it is signed before hashing and excluded from subsequent
re-signing.

The frozen executable runs an offline smoke check before installer creation:
HTTPS certificate availability, real local text tokenization and a small XLM-R
model forward pass, encrypted Vec1 insertion, database reopening, and filtered
search. This check creates only temporary synthetic data and never downloads
model weights or tokenizer assets.
`certifi` is an explicit runtime dependency so isolated builds include the
certificate bundle rather than relying on a developer environment's packages.
Windows also runs it against the administratively extracted MSI payload.
Failures, missing reports, and timeouts stop the build. The timeout is 120
seconds, or 600 seconds on Linux ARM64 to allow for emulated builds.

On Windows, installing a rebuilt MSI with the same product version replaces
earlier builds instead of installing alongside them. Windows Installer cannot
order builds that share the same first three version components, so use a new
version for each published release.

Build locally on the matching platform:

```powershell
.\.venv\Scripts\python.exe scripts\build_windows.py
```

```sh
python scripts/build_linux.py                 # DEB and RPM
python scripts/build_macos.py --arch arm64     # ad-hoc signed DMG
python scripts/build_macos.py --arch arm64 --sign "Developer ID Application: Your Name (TEAMID)"
```

Windows needs Visual Studio C++ x64 Build Tools, WiX 6 with its UI extension,
and 7-Zip. Linux needs a C compiler, `dpkg-deb`, and `rpmbuild`; macOS needs
Xcode Command Line Tools. Builds download verified native sources and staging
materials and need adequate free disk space. ExifTool and media tools are
bundled only in the MSI; Unix users install external tools separately.

The Linux packages declare system OpenGL and EGL libraries as dependencies.
On a Windows host, `python scripts\build_deb.py` and
`python scripts\build_rpm.py` build in Linux Podman containers rather than
running `build_linux.py` directly on Windows.

The workflow's macOS DMG is ad-hoc signed, not notarized. Developer ID signing,
Apple notarization, Gatekeeper installation, MSI upgrade/uninstall behavior,
and distribution-specific Linux installation remain release acceptance checks;
a successful build alone does not certify them.