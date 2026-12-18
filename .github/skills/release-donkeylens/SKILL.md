---
name: release-donkeylens
description: "Cut a new release: bump version, tag, and build Windows/macOS installers"
disable-model-invocation: true
argument-hint: "new version, e.g. 0.2.0"
---
Cut a new release of DonkeyLens.

## DonkeyLens 2.0.0 cutover

The rebrand already sets the version to `2.0.0`; build and verify it on the
rebrand branch rather than running `prepare-pr` to bump it again.

After separate approval to go live:

1. Rename the existing repository to `baddonkey/donkeylens`. Keep the old tags
   and releases. Verify redirects, update the local remote, and check CI,
   release automation, and links under the new slug.
2. With the verified rebrand merged into `main`, publish `v2.0.0` and attach the
   verified Windows, macOS, and Linux packages.
3. Tell users that DonkeyLens starts with a fresh database and settings. Add and
   scan existing folders again to recover custom tags, descriptions, and
   embedded-metadata exclusions from adjacent `.sidecar.json` files. Restore
   wanted files from the previous encrypted Recycle Bin before retiring it.

## Inputs

The user has provided (or will confirm) a release target: **$ARGUMENTS**

Accepted values:
- `patch`, `minor`, `major` (auto-increment from current `__version__`)
- explicit version `x.y.z`
- explicit triplet `major minor patch`

## Steps

1. **Verify working tree is clean**
   - Run `git status --short`. If there are uncommitted changes, ask the user to commit or stash first.

2. **Prepare release PR (Windows)**
   - Run the PR-prep stage with the provided release target:
     - `python scripts/release_windows.py $ARGUMENTS --stage prepare-pr`
   - This stage bumps version metadata, commits, pushes the current branch, and opens/reuses a PR to `main`.
   - It must not run on `main`.

3. **Stop and wait for merge**
   - Tell the user to merge the PR through the normal review process.
   - Do not push `main` directly.

4. **Publish after merge (Windows)**
   - After the PR is merged and local `main` is up to date, run:
     - `python scripts/release_windows.py <resolved-version> --stage publish`
   - Publish requires an explicit resolved version (`x.y.z` or `major minor patch`), not `patch/minor/major`.

5. **macOS/Linux asset updates (optional)**
   - macOS: `python scripts/update_macos_release.py` (or `--tag v<version>` if needed)
   - Linux: `python scripts/update_linux_release.py --tag v<version>`

6. **Summary**
   - Confirm PR URL, merged state, pushed tag, release URL, and uploaded artifacts.
