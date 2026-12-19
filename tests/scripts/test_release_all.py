from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

import pytest

from scripts.release_all import ReleaseAll


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (None, ""),
        ("stale", "does not identify the merged source tree"),
        ("missing", "Unexpected installers"),
        ("digest", "SHA-256 digests do not match"),
        ("target", "is not a draft pinned"),
    ],
)
def test_publish_ci_installers_requires_complete_verified_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None, message: str,
) -> None:
    # Arrange
    version = "2.0.2"
    merged = "a" * 40
    tree = "b" * 40
    package_files = {
        "packages-windows-2025": ["windows.msi"],
        "packages-macos-15": ["macos-arm64.dmg"],
        "packages-ubuntu-24.04": ["linux-amd64.deb", "linux-x86_64.rpm"],
        "packages-ubuntu-24.04-arm": ["linux-arm64.deb", "linux-aarch64.rpm"],
    }
    release_actions: list[str] = []
    reported_assets: list[str] = []
    uploaded: dict[str, bytes] = {}

    def gh(*args: str, capture: bool = True) -> str:
        if args[:2] == ("run", "download"):
            stage = Path(args[args.index("--dir") + 1])
            for name, suffixes in package_files.items():
                bundle = stage / name
                bundle.mkdir()
                (bundle / "build-tree.txt").write_text(tree, encoding="ascii")
                for suffix in suffixes:
                    (bundle / f"donkeylens-{version}-{suffix}").write_bytes(suffix.encode("ascii"))
            windows = stage / "packages-windows-2025"
            if failure == "stale":
                (windows / "build-tree.txt").write_text("c" * 40, encoding="ascii")
            elif failure == "missing":
                (windows / f"donkeylens-{version}-windows.msi").unlink()
            return ""
        if args[0] == "api":
            return merged if "/git/ref/tags/" in args[1] else ""
        assert args[0] == "release"
        operation = args[1]
        release_actions.append(operation)
        if operation == "create":
            assert "--draft" in args
            assert args[args.index("--target") + 1] == merged
        elif operation == "upload":
            for value in args[5:]:
                path = Path(value)
                uploaded[path.name] = path.read_bytes()
                digest = hashlib.sha256(uploaded[path.name]).hexdigest()
                if failure == "digest" and path.suffix == ".msi":
                    digest = "0" * 64
                reported_assets.append(f"{path.name}\tuploaded\tsha256:{digest}")
        elif operation == "view":
            target = "0" * 40 if failure == "target" else merged
            return "\n".join([f"true\t{target}", *reported_assets])
        elif operation == "edit":
            assert "--draft=false" in args and "--latest" in args
        return ""

    monkeypatch.setattr(ReleaseAll, "gh", staticmethod(gh))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    # Act / Assert
    if failure:
        with pytest.raises(RuntimeError, match=message):
            ReleaseAll.publish(version, merged, tree, "1234")
        assert "edit" not in release_actions
        if failure in ("stale", "missing"):
            assert "create" not in release_actions
    else:
        ReleaseAll.publish(version, merged, tree, "1234")
        assert release_actions[-1] == "edit"
        manifest = uploaded.pop("SHA256SUMS.txt").decode("ascii").splitlines()
        assert len(uploaded) == 6
        assert manifest == [
            f"{hashlib.sha256(payload).hexdigest()}  {name}"
            for name, payload in sorted(uploaded.items())
        ]


def test_publish_existing_tag_refuses_to_change_release(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    def gh(*args: str, capture: bool = True) -> str:
        assert args[0] == "api"
        return "refs/tags/v2.0.2" if "/matching-refs/" in args[1] else ""

    monkeypatch.setattr(ReleaseAll, "gh", staticmethod(gh))

    # Act / Assert
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        ReleaseAll.publish("2.0.2", "a" * 40, "b" * 40, "1234")
