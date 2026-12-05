"""Build a self-contained macOS distribution for exif-turbo.

Produces:
    dist/exif-turbo.app                       — app bundle (GUI + CLI)
    dist/exif-turbo-<version>-macos.dmg       — distributable disk image

Requirements:
    pip install uv==0.13.10
    Xcode Command Line Tools (for iconutil and hdiutil)

Vec1 is signed before its digest is embedded. PyInstaller collects it as a
sealed resource, and the build verifies its signature and digest after signing.
Notarization and hardened-runtime loading must still be verified on macOS.

Usage:
    python scripts/build_macos.py
    python scripts/build_macos.py --sign "Developer ID Application: Your Name (TEAMID)"
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    init_file = REPO_ROOT / "src" / "exif_turbo" / "__init__.py"
    match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", init_file.read_text())
    if not match:
        fail(f"Could not read __version__ from {init_file}")
    return match.group(1)


def generate_icns() -> None:
    logo_png = REPO_ROOT / "src" / "exif_turbo" / "assets" / "logo.png"
    if not logo_png.exists():
        print("  No logo.png found — skipping .icns generation.")
        return

    from PIL import Image  # local import — only needed when generating

    sizes = [
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
        ("icon_512x512@2x.png", 1024),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "exif-turbo.iconset"
        iconset.mkdir()
        img = Image.open(logo_png).convert("RGBA")
        for name, size in sizes:
            img.resize((size, size), Image.LANCZOS).save(iconset / name, "PNG")

        assets = REPO_ROOT / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        run(["iconutil", "--convert", "icns", "--output", str(assets / "icon.icns"), str(iconset)])

    print("  icon.icns generated from logo.png.")


def compile_translations() -> None:
    print("  Compiling translation catalogs ...")
    pybabel = find_tool("pybabel", venv_subpath=".venv/bin/pybabel")
    locales_dir = REPO_ROOT / "src" / "exif_turbo" / "i18n" / "locales"
    for po in locales_dir.rglob("*.po"):
        mo = po.with_suffix(".mo")
        run([pybabel, "compile", "-i", str(po), "-o", str(mo)])
        print(f"    {mo}")
    print("  Translation catalogs compiled.")


def sign_item(path: Path, identity: str | None) -> None:
    if identity:
        run(
            [
                "codesign",
                "--force",
                "--options",
                "runtime",
                "--sign",
                identity,
                "--timestamp",
                str(path),
            ]
        )
    else:
        run(["codesign", "--force", "--sign", "-", str(path)])


def sign_bundle(app: Path, identity: str | None) -> None:
    print("  Signing app bundle ...")
    for pattern in ("*.dylib", "*.so"):
        for lib in app.rglob(pattern):
            # Vec1 was signed before hashing and must not be re-signed here.
            if lib == app / "Contents" / "Resources" / "exif_turbo" / "assets" / "native" / "vec1.dylib":
                continue
            sign_item(lib, identity)
    sign_item(app / "Contents" / "MacOS" / "exif-turbo", identity)
    sign_item(app, identity)
    print("  Code signing complete.")


def build_dmg(app: Path, version: str, arch_suffix: str = "") -> Path:
    suffix = f"-{arch_suffix}" if arch_suffix else ""
    dmg_name = f"exif-turbo-{version}-macos{suffix}.dmg"
    dmg_out = REPO_ROOT / "dist" / dmg_name

    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "dmg-staging"
        staging.mkdir()
        run(["cp", "-R", str(app), str(staging)])
        # Symlink to /Applications for drag-install
        (staging / "Applications").symlink_to("/Applications")

        license_source = REPO_ROOT / "build" / "license-staged"
        if not (license_source / "STAGING-COMPLETE").is_file():
            fail(f"Generated license bundle not found: {license_source}")
        shutil.copytree(license_source, staging / "Licenses")

        readme = staging / "README.txt"
        readme.write_text(
            f"""exif-turbo {version}

Drag exif-turbo.app into the Applications folder to install.

Full documentation: https://github.com/baddonkey/exif-turbo
"""
        )

        run(
            [
                "hdiutil",
                "create",
                "-volname",
                f"exif-turbo {version}",
                "-srcfolder",
                str(staging),
                "-ov",
                "-format",
                "UDZO",
                "-fs",
                "HFS+",
                str(dmg_out),
            ]
        )

    return dmg_out


# Languages declared in CFBundleLocalizations in the .app Info.plist.
# Physical .lproj directories for each language must also exist inside the
# bundle — macOS requires both to correctly resolve native Cocoa menu strings.
_SUPPORTED_LANGS = ["en", "de", "fr", "it", "rm"]


def create_lproj_dirs(app: Path) -> None:
    """Create populated .lproj directories so macOS resolves native menu language.

    CFBundleLocalizations in Info.plist is not sufficient on its own; macOS
    also needs a physical ``<lang>.lproj`` directory containing at least one
    resource file (typically ``InfoPlist.strings``) to consider that
    localization available. Without a real file the directory is silently
    ignored and AppKit falls back to one of its own bundled languages
    (frequently Portuguese on multi-language systems) for the standard
    application menu (Quit, Hide, Services, …).
    """
    resources = app / "Contents" / "Resources"
    plist_strings = (
        'CFBundleDisplayName = "exif-turbo";\n'
        'CFBundleName = "exif-turbo";\n'
    )
    for lang in _SUPPORTED_LANGS:
        lproj = resources / f"{lang}.lproj"
        lproj.mkdir(exist_ok=True)
        (lproj / "InfoPlist.strings").write_text(plist_strings, encoding="utf-8")
    print(f"  Created .lproj dirs: {', '.join(l + '.lproj' for l in _SUPPORTED_LANGS)}")


ARCH_CONFIGS: dict[str, tuple[str, str]] = {
    "arm64": ("exif-turbo-macos-arm.spec", "arm64"),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sign",
        dest="sign_identity",
        default=None,
        help="Developer ID Application identity for codesign (omit for ad-hoc signing).",
    )
    parser.add_argument(
        "--arch",
        dest="arch",
        choices=list(ARCH_CONFIGS),
        default="arm64",
        help="Target architecture: arm64 (Apple Silicon).",
    )
    args = parser.parse_args()

    ensure_release_environment(Path(__file__))
    spec_file, arch_suffix = ARCH_CONFIGS[args.arch]

    version = read_version()
    print(f"Building exif-turbo {version} for macOS ({args.arch}) ...")

    generate_icns()
    compile_translations()

    pyinstaller = find_tool("pyinstaller", venv_subpath=".venv/bin/pyinstaller")
    with staged_vec1(REPO_ROOT / "build", sign_identity=args.sign_identity) as vec1_stage:
        env = os.environ.copy()
        env.pop(STAGE_ENV, None)
        env[STAGE_ENV] = str(vec1_stage)
        run([pyinstaller, "--noconfirm", "--clean", spec_file], env=env)
        print("  PyInstaller build complete.")

        app = REPO_ROOT / "dist" / "exif-turbo.app"
        binary = app / "Contents" / "Resources" / "exif_turbo" / "assets" / "native" / "vec1.dylib"
        verify_staged_binary(vec1_stage, binary)
        create_lproj_dirs(app)
        audit_release_payload(app, verify_native_hashes=False)
        sign_bundle(app, args.sign_identity)
        verify_staged_binary(vec1_stage, binary)
        run(["codesign", "--verify", "--strict", str(binary)])
        run(["codesign", "--verify", "--deep", "--strict", str(app)])
        audit_release_payload(app, verify_native_hashes=False)
        smoke_release(app / "Contents" / "MacOS" / "exif-turbo")
        dmg_out = build_dmg(app, version, arch_suffix)

    print()
    print("Done! Artifacts:")
    print("  dist/exif-turbo.app")
    print(f"  {dmg_out}")


if __name__ == "__main__":
    main()
