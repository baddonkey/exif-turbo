# DonkeyLens

Find photos by their metadata or by describing what they show. DonkeyLens is a
local-first desktop app for searching and browsing large photo and video
collections on Windows, macOS, and Linux.

[Download the latest release](https://github.com/baddonkey/donkeylens/releases) ·
[Read the User Manual](docs/user-manual.md)

[![Watch the DonkeyLens walkthrough: full-screen search, metadata, AI search, and Browse](docs/screenshots/donkeylens-demo-poster.png)](docs/screenshots/donkeylens-demo.mp4)

*The demo and poster include photographs by © Giles Laurent, licensed CC BY-SA 4.0; see [screenshot attribution](docs/screenshots/README.md).*

## What it does

- **Search metadata:** Search EXIF, IPTC, XMP, and other embedded metadata with full-text and [structured tag, description, date, format, and folder filters](docs/user-manual.md#6-searching).
- **Search by image meaning:** Find photos by visual content with local AI search after its model is available. See [AI search](docs/user-manual.md#6-searching).
- **Upgrading AI search:** Run **AI Full Scan** for each indexed folder to rebuild older AI indexes. Original images and metadata are unchanged.
- **Browse and inspect:** Browse [indexed folders](docs/user-manual.md#7-browsing-by-folder), preview media, and inspect [metadata and EXIF tags](docs/user-manual.md#9-viewing-metadata-and-exif-tags).
- **Group with Image Sets:** Collect image references, filter Search by set, and optionally reapply saved filters. See [Image Sets](docs/user-manual.md#8-image-sets).
- **Review duplicates:** Scan selected indexed folders for exact, likely, or local-AI visual matches, review each file, and move only the reviewed choices to the Recycle Bin. See [Finding duplicates](docs/user-manual.md#11-finding-duplicates).
- **Recover removed media:** Restore selected or batched removals from the [Recycle Bin](docs/user-manual.md#12-recycle-bin), with filename/folder choices and optional automatic retention.
- **Tag and export derivatives:** Add searchable custom tags and descriptions in sidecars, then create configurable derivative copies with format, resize, metadata, and embedded-tag/description controls. See [Custom Tags and Derivatives](docs/user-manual.md#13-custom-tags-and-derivatives).
- **Keep the index local:** Password-protected databases encrypt the index and supported thumbnail, preview, and AI caches at rest.
- **Handle varied libraries:** Index common photo, RAW, and video formats; the interface is available in five languages.

## Install

Download the installer for your platform from [GitHub Releases](https://github.com/baddonkey/donkeylens/releases):

- **Windows:** MSI installer; ExifTool is included.
- **macOS:** Apple silicon DMG; install ExifTool separately.
- **Linux:** Debian/Ubuntu DEB or Fedora/openSUSE RPM; install ExifTool separately.

See the [User Manual](docs/user-manual.md#2-installation) for setup and first-run instructions.

**Starting with 2.0.0:** DonkeyLens uses a fresh database and settings. Add and
scan your photo folders again to pick up adjacent `.sidecar.json` files and
recover your custom tags, descriptions, and embedded-metadata exclusions.

## MCP interface

The optional MCP server runs inside the desktop app. The User Manual's
[MCP Interface guide](docs/user-manual.md#mcp-interface) covers setup, selected
images, set pagination, batch tag and description updates, and derivative
exclusions.

## Privacy

Indexing and search run locally. Password protection covers the database and
supported caches, not original media, exports, tagging sidecars, settings,
diagnostic output, or data in application memory. See [What the password
protects](docs/user-manual.md#what-the-password-protects) for the full scope.
The Recycle Bin is recovery storage, not a backup. Its original image and
sidecar files are stored outside the SQLCipher database and are not encrypted
by the database password. Back up the database and Recycle Bin storage
separately, and keep separate copies of original media where recovery matters.

## More information

- [User Manual](docs/user-manual.md)
- [AI performance measurements](docs/ai-performance.md)
- [CI quality checks](docs/continuous-integration.md)
- [Native installer builds](docs/continuous-integration.md#native-installer-builds)
- [License](LICENSE) and [third-party software notices](THIRD-PARTY-LICENSES.md)

Sample-photo sources and licenses are listed in the [attribution manifest](tests/sample-data/ATTRIBUTION.md).
