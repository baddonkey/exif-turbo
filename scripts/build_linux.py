"""Build a self-contained Linux distribution for donkeylens.

Produces:
    dist/donkeylens-linux/                        — onedir bundle (GUI + CLI)
    dist/donkeylens-<version>-linux-amd64.deb     — Debian/Ubuntu package
    dist/donkeylens-<version>-linux-arm64.deb     — Debian/Ubuntu package
    dist/donkeylens-<version>-linux-x86_64.rpm    — RPM package (Fedora/RHEL/openSUSE)

Requirements:
    pip install uv==0.13.10
    cc                 — C compiler for the pinned Vec1 extension
    dpkg-deb   (apt install dpkg)      — for DEB
    rpmbuild   (apt install rpm)       — for RPM

Usage:
    python scripts/build_linux.py
    python scripts/build_linux.py --deb-only
    python scripts/build_linux.py --deb-only --deb-arch arm64
    python scripts/build_linux.py --rpm-only
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

try:
    from audit_release_artifact import audit_release_payload
    from build_vec1 import STAGE_ENV, staged_vec1, verify_staged_binary
    from release_environment import ensure_release_environment
    from smoke_release import smoke_release
except ModuleNotFoundError:
    from scripts.audit_release_artifact import audit_release_payload
    from scripts.build_vec1 import STAGE_ENV, staged_vec1, verify_staged_binary
    from scripts.release_environment import ensure_release_environment
    from scripts.smoke_release import smoke_release

REPO_ROOT = Path(__file__).resolve().parent.parent


def fail(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list[str], *, env: dict[str, str] | None = None) -> None:
    print(f"  $ {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=False)
    if result.returncode != 0:
        fail(f"Command failed ({result.returncode}): {' '.join(cmd)}")


def find_tool(name: str, venv_subpath: str | None = None) -> str:
    if venv_subpath:
        candidate = Path(sys.executable).parent / Path(venv_subpath).name
        if candidate.exists():
            return str(candidate)
        fail(f"Required locked-environment tool '{name}' not found: {candidate}")
    found = shutil.which(name)
    if found:
        return found
    fail(f"Required tool '{name}' not found. See script header for install instructions.")
    return ""  # unreachable


def read_version() -> str:
    init_file = REPO_ROOT / "src" / "donkeylens" / "__init__.py"
    match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", init_file.read_text())
    if not match:
        fail(f"Could not read __version__ from {init_file}")
    return match.group(1)


def compile_translations() -> None:
    print("  Compiling translation catalogs ...")
    pybabel = find_tool("pybabel", venv_subpath=".venv/bin/pybabel")
    locales_dir = REPO_ROOT / "src" / "donkeylens" / "i18n" / "locales"
    for po in locales_dir.rglob("*.po"):
        mo = po.with_suffix(".mo")
        run([pybabel, "compile", "-i", str(po), "-o", str(mo)])
        print(f"    {mo}")
    print("  Translation catalogs compiled.")


def deb_arch(target_arch: str | None = None) -> str:
    if target_arch is not None:
        return target_arch
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())


def rpm_arch() -> str:
    return platform.machine()


def _find_icon() -> Path | None:
    for candidate in (
        REPO_ROOT / "assets" / "icon.png",
        REPO_ROOT / "src" / "donkeylens" / "assets" / "logo.png",
    ):
        if candidate.exists():
            return candidate
    return None


def _write_desktop_file(path: Path, version: str) -> None:
    path.write_text(
        "[Desktop Entry]\n"
        "Name=DonkeyLens\n"
        "Comment=Fast EXIF full-text image search\n"
        "Exec=donkeylens\n"
        "Icon=donkeylens\n"
        "Terminal=false\n"
        "Type=Application\n"
        "Categories=Graphics;Viewer;\n"
        f"Version={version}\n"
    )


def _normalize_package_permissions(
    staging: Path, lib_dir: Path, executable_paths: set[Path]
) -> None:
    for path in staging.rglob("*"):
        if not path.is_file():
            continue
        with path.open("rb") as file:
            header = file.read(4)
        mode = path.stat().st_mode
        if path in executable_paths or (
            path.is_relative_to(lib_dir) and header.startswith(b"\x7fELF")
        ):
            path.chmod(mode | 0o111)
        else:
            path.chmod(mode & ~0o111)


def create_package_staging(bundle_dir: Path, version: str, staging: Path) -> bool:
    """Populate *staging* with the standard /usr layout. Returns True if an icon was installed."""
    lib_dir = staging / "usr" / "lib" / "donkeylens"
    bin_dir = staging / "usr" / "bin"
    apps_dir = staging / "usr" / "share" / "applications"
    icon_dir = staging / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps"
    metainfo_dir = staging / "usr" / "share" / "metainfo"
    doc_dir = staging / "usr" / "share" / "doc" / "donkeylens"

    for d in (lib_dir, bin_dir, apps_dir, icon_dir, metainfo_dir, doc_dir):
        d.mkdir(parents=True, exist_ok=True)

    shutil.copytree(bundle_dir, lib_dir, dirs_exist_ok=True)

    license_source = REPO_ROOT / "build" / "license-staged"
    if not (license_source / "STAGING-COMPLETE").is_file():
        fail(f"Generated license bundle not found: {license_source}")
    shutil.copytree(license_source, doc_dir, dirs_exist_ok=True)
    (doc_dir / "copyright").write_text(
        (license_source / "PROJECT-LICENSE.txt").read_text(encoding="utf-8")
        + "\n\nThird-party notices and exact license texts are installed in this directory.\n\n"
        + (license_source / "THIRD-PARTY-LICENSES.md").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    wrapper = bin_dir / "donkeylens"
    wrapper.write_text('#!/bin/sh\nexec /usr/lib/donkeylens/donkeylens "$@"\n')
    wrapper.chmod(0o755)

    _write_desktop_file(apps_dir / "donkeylens.desktop", version)

    metainfo_src = REPO_ROOT / "installer" / "com.donkeylens.app.metainfo.xml"
    if metainfo_src.exists():
        shutil.copy2(metainfo_src, metainfo_dir / "com.donkeylens.app.metainfo.xml")

    icon_src = _find_icon()
    if icon_src:
        shutil.copy2(icon_src, icon_dir / "donkeylens.png")
    _normalize_package_permissions(staging, lib_dir, {wrapper})
    return icon_src is not None


def build_deb(
    bundle_dir: Path,
    version: str,
    *,
    deb_arch_override: str | None = None,
) -> Path:
    arch = deb_arch(deb_arch_override)
    deb_out = REPO_ROOT / "dist" / f"donkeylens-{version}-linux-{arch}.deb"
    print(f"  Building DEB package ({arch}) ...")

    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "staging"
        has_icon = create_package_staging(bundle_dir, version, staging)
        audit_release_payload(staging, verify_native_hashes=False)

        installed_kb = (
            sum(f.stat().st_size for f in staging.rglob("*") if f.is_file()) // 1024
        )

        # System libraries required by Qt/WebEngine that are not bundled.
        _deb_depends = ", ".join([
            "libgl1",
            "libegl1",
            "libopengl0",
            "libnss3",
            "libxfixes3",
            "libxkbfile1",
            "libxkbcommon0",
            "libxkbcommon-x11-0",
            "libxcb-cursor0",
            "libxcb-icccm4",
            "libxcb-image0",
            "libxcb-keysyms1",
            "libxcb-render-util0",
            "libxcb-render0",
            "libxcb-shape0",
            "libxcb-shm0",
            "libxcb-util1",
            "libxcb-xkb1",
            "libxcb-glx0",
            "libgbm1",
            "libasound2t64 | libasound2",
            "libpulse0",
            "libtiff6 | libtiff5",
            "libatk1.0-0",
            "libatk-bridge2.0-0",
            "libcups2",
            "libxcomposite1",
            "libxdamage1",
            "libxrandr2",
            "libpango-1.0-0",
            "libminizip1t64 | libminizip1",
            "libsnappy1v5",
            "libwebpdemux2",
            "libwebpmux3",
            "liblcms2-2",
            "libopus0",
        ])

        debian_dir = staging / "DEBIAN"
        debian_dir.mkdir()
        (debian_dir / "control").write_text(
            f"Package: donkeylens\n"
            f"Version: {version}\n"
            f"Architecture: {arch}\n"
            f"Maintainer: donkeylens contributors\n"
            f"Installed-Size: {installed_kb}\n"
            f"Depends: {_deb_depends}\n"
            f"Description: Fast EXIF full-text image search\n"
            f" Cross-platform image EXIF metadata search and indexing tool.\n"
            f" Scans image folders, extracts EXIF metadata, stores it in a\n"
            f" SQLite index, and provides fast full-text search.\n"
        )

        run(["dpkg-deb", "--build", "--root-owner-group", str(staging), str(deb_out)])

    return deb_out


def build_rpm(bundle_dir: Path, version: str) -> Path:
    arch = rpm_arch()
    rpm_out = REPO_ROOT / "dist" / f"donkeylens-{version}-linux-{arch}.rpm"
    print(f"  Building RPM package ({arch}) ...")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for subdir in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS"):
            (tmp_path / subdir).mkdir()

        staging = tmp_path / "staging"
        has_icon = create_package_staging(bundle_dir, version, staging)
        audit_release_payload(staging, verify_native_hashes=False)

        icon_files_line = (
            "/usr/share/icons/hicolor/256x256/apps/donkeylens.png" if has_icon else ""
        )

        spec_content = textwrap.dedent(f"""\
            %global __strip /bin/true
            %global __brp_strip_lto /bin/true
            %global __brp_strip_static_archive /bin/true
            Name:           donkeylens
            Version:        {version}
            Release:        1
            Summary:        Fast EXIF full-text image search
            License:        MIT
            AutoReqProv:    no
            Obsoletes:      donkeylens < %{{version}}
            Requires:       mesa-libGL, mesa-libEGL, libglvnd-opengl
            Requires:       nss, libXfixes, libxkbfile, libxkbcommon, libxkbcommon-x11
            Requires:       xcb-util, xcb-util-wm, xcb-util-image, xcb-util-keysyms, xcb-util-renderutil, xcb-util-cursor
            Requires:       libxcb, mesa-libgbm, pango, alsa-lib, pulseaudio-libs, libtiff
            Requires:       atk, at-spi2-atk, cups-libs
            Requires:       libXcomposite, libXdamage, libXrandr, libxshmfence
            Requires:       snappy, libwebp, lcms2, opus

            %description
            Cross-platform image EXIF metadata search and indexing tool.
            Scans image folders, extracts EXIF metadata, stores it in a
            SQLite index, and provides fast full-text search.

            %install
            cp -a {staging}/usr %{{buildroot}}/

            %files
            %defattr(-,root,root,-)
            /usr/bin/donkeylens
            /usr/lib/donkeylens
            /usr/share/applications/donkeylens.desktop
            /usr/share/metainfo/com.donkeylens.app.metainfo.xml
            %license /usr/share/doc/donkeylens
            {icon_files_line}

            %changelog
        """)

        spec_file = tmp_path / "SPECS" / "donkeylens.spec"
        spec_file.write_text(spec_content)

        run([
            "rpmbuild", "-bb",
            "--define", f"_topdir {tmp_path}",
            "--define", "__check_files %{nil}",
            "--target", arch,
            str(spec_file),
        ])

        rpm_files = list((tmp_path / "RPMS").rglob("*.rpm"))
        if not rpm_files:
            fail("rpmbuild completed but no .rpm file was produced.")
        shutil.copy2(rpm_files[0], rpm_out)

    return rpm_out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--deb-only", action="store_true", help="Build only the DEB package."
    )
    group.add_argument(
        "--rpm-only", action="store_true", help="Build only the RPM package."
    )
    parser.add_argument(
        "--deb-arch",
        choices=("amd64", "arm64"),
        help="Override DEB architecture metadata (must match the build host).",
    )
    args = parser.parse_args()

    if args.deb_arch and args.rpm_only:
        fail("--deb-arch cannot be used with --rpm-only")
    if args.deb_arch and args.deb_arch != deb_arch():
        fail("--deb-arch must match the build host architecture")

    ensure_release_environment(Path(__file__))
    pyinstaller = find_tool("pyinstaller", venv_subpath=".venv/bin/pyinstaller")
    if not args.rpm_only:
        find_tool("dpkg-deb")
    if not args.deb_only:
        find_tool("rpmbuild")

    version = read_version()
    print(f"Building donkeylens {version} for Linux ...")

    compile_translations()

    artifacts: list[Path] = []

    with staged_vec1(REPO_ROOT / "build") as vec1_stage:
        env = os.environ.copy()
        env.pop(STAGE_ENV, None)
        env[STAGE_ENV] = str(vec1_stage)
        if not args.rpm_only:
            run([pyinstaller, "--noconfirm", "--clean", "donkeylens-deb.spec"], env=env)
            print("  PyInstaller DEB build complete.")
            deb_bundle = REPO_ROOT / "dist" / "donkeylens-deb"
            verify_staged_binary(
                vec1_stage, deb_bundle / "_internal" / "donkeylens" / "assets" / "native" / "vec1.so"
            )
            smoke_release(deb_bundle / "donkeylens")
            artifacts.append(deb_bundle)
            deb_out = build_deb(deb_bundle, version, deb_arch_override=args.deb_arch)
            artifacts.append(deb_out)

        if not args.deb_only:
            run([pyinstaller, "--noconfirm", "--clean", "donkeylens-rpm.spec"], env=env)
            print("  PyInstaller RPM build complete.")
            rpm_bundle = REPO_ROOT / "dist" / "donkeylens-rpm"
            verify_staged_binary(
                vec1_stage, rpm_bundle / "_internal" / "donkeylens" / "assets" / "native" / "vec1.so"
            )
            smoke_release(rpm_bundle / "donkeylens")
            artifacts.append(rpm_bundle)
            rpm_out = build_rpm(rpm_bundle, version)
            artifacts.append(rpm_out)

    print()
    print("Done! Artifacts:")
    for p in artifacts:
        print(f"  {p}")


if __name__ == "__main__":
    main()
