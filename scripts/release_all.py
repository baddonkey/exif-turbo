"""Publish DonkeyLens installers from GitHub Actions without building locally."""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = "baddonkey/donkeylens"
PACKAGES = {
    "packages-windows-2025": ("windows.msi",),
    "packages-macos-15": ("macos-arm64.dmg",),
    "packages-ubuntu-24.04": ("linux-amd64.deb", "linux-x86_64.rpm"),
    "packages-ubuntu-24.04-arm": ("linux-arm64.deb", "linux-aarch64.rpm"),
}
BUILD_TREE = "build-tree.txt"
CHECKSUMS = "SHA256SUMS.txt"


class ReleaseAll:
    @staticmethod
    def gh(*args: str, capture: bool = True) -> str:
        result = subprocess.run(
            ["gh", *args], check=True, capture_output=capture, encoding="utf-8",
        )
        return result.stdout.strip() if capture else ""

    @classmethod
    def successful_run(cls, workflow: str, commit: str, event: str) -> str:
        return cls.gh(
            "run", "list", "--repo", REPO, "--workflow", workflow,
            "--commit", commit, "--event", event, "--status", "success",
            "--limit", "1", "--json", "databaseId", "--jq", ".[0].databaseId // empty",
        )

    @classmethod
    def release_source(cls, pr: int, version: str, run_id: int | None) -> tuple[str, str, str]:
        merged, _, head = cls.gh(
            "pr", "view", str(pr), "--repo", REPO,
            "--json", "state,baseRefName,mergeCommit,headRefOid",
            "--jq", 'select(.state == "MERGED" and .baseRefName == "main") '
            '| [.mergeCommit.oid, .headRefOid] | @tsv',
        ).partition("\t")
        if not merged or not head:
            raise RuntimeError(f"PR #{pr} must be merged into main")
        project = cls.gh(
            "api", f"repos/{REPO}/contents/pyproject.toml?ref={merged}",
            "-H", "Accept: application/vnd.github.raw+json",
        )
        if tomllib.loads(project)["project"]["version"] != version:
            raise RuntimeError(f"Version {version} does not match pyproject.toml at {merged}")
        if not (
            cls.successful_run("quality.yml", head, "pull_request")
            or cls.successful_run("quality.yml", merged, "push")
        ):
            raise RuntimeError("No successful Quality run for the PR head or merged commit")
        run = str(run_id) if run_id is not None else cls.successful_run(
            "packages.yml", head, "pull_request",
        )
        if not run:
            raise RuntimeError("No successful Native Packages run; provide a successful run with --run")
        workflow_run = f"repos/{REPO}/actions/runs/{run}"
        if not cls.gh(
            "api", workflow_run, "--jq",
            'select(.path == ".github/workflows/packages.yml" and .conclusion == "success") | .id',
        ):
            raise RuntimeError(f"Run {run} is not a successful Native Packages run")
        available = set(cls.gh(
            "api", "--paginate", f"{workflow_run}/artifacts",
            "--jq", ".artifacts[] | select(.expired == false) | .name",
        ).splitlines())
        missing = PACKAGES.keys() - available
        if missing:
            raise RuntimeError(f"Missing or expired CI artifacts: {', '.join(sorted(missing))}")
        tree = cls.gh("api", f"repos/{REPO}/git/commits/{merged}", "--jq", ".tree.sha")
        if not re.fullmatch(r"[a-f0-9]{40}", tree):
            raise RuntimeError(f"Unable to verify the merged source tree for {merged}")
        return merged, tree, run

    @staticmethod
    def prepare_assets(stage: Path, version: str, tree: str) -> dict[Path, str]:
        installers: list[Path] = []
        for bundle, suffixes in PACKAGES.items():
            directory = stage / bundle
            provenance = directory / BUILD_TREE
            if not provenance.is_file() or provenance.read_text(encoding="ascii").strip() != tree:
                raise RuntimeError(f"{bundle} does not identify the merged source tree")
            expected = {f"donkeylens-{version}-{suffix}" for suffix in suffixes}
            actual = {file.name for file in directory.iterdir() if file != provenance}
            if expected != actual:
                raise RuntimeError(f"Unexpected installers in {bundle}: expected {', '.join(sorted(expected))}")
            for name in sorted(expected):
                path = directory / name
                if not path.is_file() or path.stat().st_size == 0:
                    raise RuntimeError(f"Invalid installer: {name}")
                installers.append(path)
        assets = {}
        for path in sorted(installers, key=lambda installer: installer.name):
            with path.open("rb") as installer:
                assets[path] = hashlib.file_digest(installer, "sha256").hexdigest()
        manifest = stage / CHECKSUMS
        checksums = "".join(f"{digest}  {path.name}\n" for path, digest in assets.items())
        manifest.write_bytes(checksums.encode("ascii"))
        assets[manifest] = hashlib.sha256(checksums.encode("ascii")).hexdigest()
        return assets

    @classmethod
    def verify_upload(cls, tag: str, merged: str, assets: dict[Path, str]) -> None:
        expected = sorted(f"{path.name}\tuploaded\tsha256:{digest}" for path, digest in assets.items())
        actual = cls.gh(
            "release", "view", tag, "--repo", REPO, "--json", "isDraft,targetCommitish,assets",
            "--jq", "([.isDraft, .targetCommitish] | @tsv), "
            "(.assets[] | [.name, .state, .digest] | @tsv)",
        ).splitlines()
        if actual[:1] != [f"true\t{merged}"]:
            raise RuntimeError(f"{tag} is not a draft pinned to {merged}")
        if sorted(actual[1:]) != expected:
            raise RuntimeError(f"Uploaded asset names, states or SHA-256 digests do not match for {tag}")

    @classmethod
    def publish(cls, version: str, merged: str, tree: str, run: str) -> None:
        tag = f"v{version}"
        tags = cls.gh(
            "api", f"repos/{REPO}/git/matching-refs/tags/{tag}", "--jq", ".[].ref",
        ).splitlines()
        releases = cls.gh(
            "api", "--paginate", f"repos/{REPO}/releases?per_page=100", "--jq", ".[].tag_name",
        ).splitlines()
        if f"refs/tags/{tag}" in tags or tag in releases:
            raise RuntimeError(f"{tag} already has a tag or release (possibly a draft); refusing to overwrite it")
        with TemporaryDirectory(prefix="donkeylens-release-") as directory:
            stage = Path(directory)
            print(f"Downloading run {run}; this may take several minutes.", flush=True)
            cls.gh("run", "download", run, "--repo", REPO, "--pattern", "packages-*",
                   "--dir", directory, capture=False)
            assets = cls.prepare_assets(stage, version, tree)
            cls.gh(
                "release", "create", tag, "--repo", REPO, "--draft", "--target", merged,
                "--title", f"DonkeyLens {version}", "--generate-notes", capture=False,
            )
            cls.gh("release", "upload", tag, "--repo", REPO, *map(str, assets), capture=False)
            cls.verify_upload(tag, merged, assets)
            cls.gh("release", "edit", tag, "--repo", REPO, "--draft=false", "--latest", capture=False)
            tagged_commit = cls.gh("api", f"repos/{REPO}/git/ref/tags/{tag}", "--jq", ".object.sha")
            if tagged_commit != merged:
                raise RuntimeError(f"Published {tag} does not point to {merged}")

    @classmethod
    def main(cls) -> int:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("version", help="Release version, e.g. 2.0.2")
        parser.add_argument("--pr", required=True, type=int, help="Merged release PR number")
        parser.add_argument("--run", type=int, help="Override the Native Packages workflow run ID")
        parser.add_argument("--publish", action="store_true", help="Download, verify, and publish the installers")
        args = parser.parse_args()
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
            parser.error("version must use MAJOR.MINOR.PATCH")
        try:
            merged, tree, run = cls.release_source(args.pr, args.version, args.run)
            print(f"DonkeyLens {args.version}: PR #{args.pr}, commit {merged}, package run {run}", flush=True)
            if args.publish:
                cls.publish(args.version, merged, tree, run)
            else:
                print("Preview only: no files downloaded or releases changed. Add --publish to proceed.")
        except subprocess.CalledProcessError as error:
            print(f"Release failed: {error.stderr.strip() if error.stderr else error}", file=sys.stderr)
            return 1
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Release failed: {error}", file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(ReleaseAll.main())
