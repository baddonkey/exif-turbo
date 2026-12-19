# DonkeyLens User Manual

**DonkeyLens** lets you scan image folders, build a searchable index of all EXIF
metadata, and instantly find any photo by camera model, lens, date, location, or any
other tag — across thousands of images. Video files (MP4, MOV, AVI, MKV, WMV,
M4V, MTS, M2TS, 3GP, WebM, FLV) are indexed alongside still images, with
thumbnails and previews extracted from the embedded thumbnail or a frame at
1/3 of the duration.

**Starting with 2.0.0:** DonkeyLens does not transfer your previous database or
settings. Add your photo folders and scan them again. Keep each `.sidecar.json`
beside its original file, with matching filenames, to recover custom tags,
descriptions, and embedded-metadata exclusions. Restore any files you still
want from your previous app's encrypted Recycle Bin before retiring it.

---

## Table of Contents

1. [Requirements](#1-requirements)
2. [Installation](#2-installation)
3. [First Launch — Unlocking the Database](#3-first-launch--unlocking-the-database)
4. [Indexed Folders — Managing Your Library](#4-indexed-folders--managing-your-library)
5. [Indexing Progress](#5-indexing-progress)
6. [Searching](#6-searching)
7. [Browsing by Folder](#7-browsing-by-folder)
8. [Image Sets](#8-image-sets)
9. [Viewing Metadata and EXIF Tags](#9-viewing-metadata-and-exif-tags)
10. [Marking Images & Bulk Actions](#10-marking-images--bulk-actions)
11. [Finding Duplicates](#11-finding-duplicates)
12. [Recycle Bin](#12-recycle-bin)
13. [Custom Tags and Derivatives](#13-custom-tags-and-derivatives)
14. [Settings](#14-settings)
15. [Keyboard Shortcuts](#15-keyboard-shortcuts)
16. [FAQ](#16-faq)

---

## 1. Requirements

### ExifTool

DonkeyLens requires **ExifTool** on your `PATH` to extract metadata from images.

| Platform | Install |
|----------|---------|
| **Windows (MSI)** | ExifTool is **bundled with the MSI installer** — no separate download needed. A system-wide `exiftool.exe` on your `PATH` takes priority if present. |
| **Windows (source)** | Download the standalone `.exe` from [exiftool.org](https://exiftool.org/), rename to `exiftool.exe`, place in a folder on your `PATH` |
| **macOS** | `brew install exiftool` (if Homebrew is not installed yet: `/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"`) |
| **Linux** | `sudo apt install libimage-exiftool-perl` |

---

## 2. Installation

### Windows installer (recommended)

Download `donkeylens-<version>-windows.msi` from the
[Releases page](https://github.com/baddonkey/donkeylens/releases).
The installer adds an entry to **Start Menu** and puts `donkeylens` on your `PATH`.
ExifTool is **included in the MSI** — you do not need to download it separately.
If you already have ExifTool installed system-wide, that version takes priority.

The feature-selection screen lists these components individually. FFmpeg and
ImageMagick are separate entries, not grouped under derivative tooling:

| Component | Purpose | Default |
|-----------|---------|---------|
| **DonkeyLens** | The application | Selected |
| **ExifTool (bundled, recommended)** | Reading and writing image metadata | Selected |
| **FFmpeg** | Extracting video frames for derivative export; includes FFprobe and shared libraries | Selected |
| **ImageMagick** | Converting and encoding derivative images | Selected |

You can deselect FFmpeg and ImageMagick independently. Converted image exports
need ImageMagick; video-frame exports also need FFmpeg. Original, byte-for-byte
copies do not use either converter. Installed system tools on `PATH` take
priority over bundled copies. The bundled tools are not added to the system
`PATH`.

Each selected tool includes its license and third-party notices. ImageMagick
also includes its upstream software bill of materials; FFmpeg includes matching
source, build scripts, configuration details, and checksums. These materials
are installed in `media-tools\licenses\` under the application directory, with
additional upstream notices alongside each tool. The application's `licenses`
folder includes the complete
[third-party package and license inventory](../THIRD-PARTY-LICENSES.md).

### macOS installer

Download `donkeylens-<version>-macos-arm64.dmg` for Apple silicon from the
Releases page, open it, and drag **donkeylens.app** into your **Applications**
folder.

### Linux package

Download `donkeylens-<version>-linux-amd64.deb` or
`donkeylens-<version>-linux-arm64.deb` (Debian/Ubuntu), or
`donkeylens-<version>-linux-x86_64.rpm` (Fedora/openSUSE), from the Releases page
and install it with your package manager:

```bash
# Debian / Ubuntu
sudo apt install ./donkeylens-<version>-linux-amd64.deb

# Fedora / openSUSE
sudo dnf install ./donkeylens-<version>-linux-x86_64.rpm
```

The package installs the application to `/usr/lib/donkeylens/`, registers a
desktop launcher, and provides the `/usr/bin/donkeylens` command.

### From source

```bash
pip install -e .
```

For an editable checkout, build the verified Vec1 native binary before using AI
features:

```powershell
python scripts\stage_vec1_development.py
```

On Linux or macOS, use `python scripts/stage_vec1_development.py` instead.
This requires a native C compiler and downloads pinned, checksum-verified source
files. Non-editable Python installations do not currently include the extension,
so their AI features are unavailable; metadata search remains available.

### Command-line options

```
donkeylens [--db NAME] [--version]
```

| Option | Description |
|--------|-------------|
| `--db NAME` | Open (or create) a named database instead of the default one. The database is always stored in `~/.donkeylens/data/<NAME>/<NAME>.db`. Useful for keeping separate libraries — e.g. `donkeylens --db work` and `donkeylens --db holidays`. |
| `--version` | Print the installed DonkeyLens version and exit. |

If `--db` is omitted, the default database `~/.donkeylens/data/index/index.db` is used.

---

## 3. First Launch — Unlocking the Database

When you start DonkeyLens you are greeted by the **lock screen**:

![Lock screen](screenshots/01_lock_screen.png)

### First-time setup — creating a new database

If this is the first time you have launched DonkeyLens (or you are using a new
named database), the lock screen shows a **New passphrase** field, a
**Confirm passphrase** field, and a **Create Database** button. Choose a strong
passphrase of at least 12 characters that mixes letters, numbers, and symbols —
it encrypts your entire image index and **cannot be recovered if lost**.

### What the password protects

For password-protected databases, encryption at rest covers the SQLCipher
database (indexed metadata, image paths, and cached tags), thumbnail and preview
caches, and the AI index (vectors, image-path mappings, and model metadata).
This does not encrypt the original images or videos, adjacent tagging sidecars,
exported metadata, saved previews, copied originals, or tagged derivatives.
Image and sidecar copies held in the Recycle Bin are encrypted with a key that
is stored inside the database, so they are protected by the database password.
Settings files and diagnostic output are not encrypted and may reveal paths or
other activity details. Clipboard contents are also outside this protection.

Vec1 AI vectors are stored in the database and are re-encrypted with it when
you change its password. Back up the database and its associated data and key
files together. File names, sizes, and timestamps may remain visible to someone
who can inspect the storage directory.

Older versions could migrate plaintext FAISS files (`ai_index.faiss`,
`ai_id_map.json`, and `ai_index_meta.json`) into an encrypted snapshot,
`ai_index.faiss.enc`, with a separate key in `ai_index.faiss.keys/.thumb_key`.
This version no longer uses or maintains those files, and does not rekey them
when the database password changes. Keep the matching key directory and old
password with any encrypted legacy snapshot you back up. Plaintext legacy files,
older backups, filesystem snapshots, and recoverable disk blocks may still
contain unencrypted data; deleting files is not secure erasure.

While the app is unlocked, decrypted data exists in process memory. Closing the
app stops workers and releases its password/key references, but Python and native
libraries cannot guarantee secure memory erasure. Encryption does not protect
against a compromised operating system, malware, screen capture, or swap/crash
dumps. Explicitly enabled passwordless development databases and their caches
are not encrypted.

### Opening an existing database

Enter your password in the **Password** field and click **Unlock** (or press
**Enter**). The same password is required every time you open the app.

Once unlocked, the **Search** tab opens and any previously indexed images are
immediately available.

> **ExifTool not found:** If ExifTool is not installed or not on your `PATH`
> at the time of unlock, a **"ExifTool not found"** dialog appears automatically.
> It explains that indexing is disabled and provides a link to
> [exiftool.org](https://exiftool.org/). Install ExifTool and restart the app
> to enable indexing. You can still search and browse existing index data while
> ExifTool is missing.

### Help menu

The **Help** menu in the menu bar provides access to this user manual, the
third-party open-source licence list, and the **About** dialog, which shows the
application version, a brief description of the application, and the licence (MIT).

---

## 4. Indexed Folders — Managing Your Library

Click the **Indexed Folders** tab to manage which directories are scanned.

![Indexed Folders tab in Basic mode](screenshots/06_indexed_folders_basic.png)

*Screenshot contains no third-party photographs.*

### Adding a folder

1. Click **Add Folder** in the **Managed Folders** header bar at the top of the
   tab.
2. Pick the directory in the file browser dialog.
3. The folder is immediately queued for scanning — its status changes to **QUEUED**
   then **SCANNING** once the worker starts.

The header bar provides a **Basic / Expert** mode selector. **Basic** is the
default and keeps each folder row focused on the two complete workflows most
people need. **Expert** exposes each operation separately. The selected mode
applies to the Indexed Folders view only.

The header **Scan** and **Full Scan** buttons run the corresponding complete
workflow for every enabled folder, one folder at a time. The row buttons with
the same labels apply only to that folder.

### Starting an index scan

In Basic mode, click **Scan** next to a folder to incrementally re-index it,
refresh its sidecar tags, build missing previews, and index new or changed images
for AI search when **AI Features** are enabled. The folder status changes to **SCANNING** and the
progress panel appears in the bottom-right corner of the tab.

Use **Full Scan** to force every file to be re-processed, refresh sidecar tags,
clear and rebuild previews, and rebuild AI data when enabled. This is useful
after updating ExifTool or if you suspect any derived data is out of date.

When rescanning a single folder, only the records belonging to that folder are
updated or removed. Images indexed from other folders are not affected.

### Folder statuses

Each folder row shows a coloured status badge, an image-count badge
(e.g. "42 images") once it has been indexed, and — if previews have been
rendered — a preview-cache badge ("✓ 42/42 previews"). The preview badge is
**green** when every image in the folder has a cached preview and **amber**
when only some do; hover it to see the exact ratio.

| Status | Meaning |
|--------|---------|
| **NEW** | Added but never scanned |
| **QUEUED** | Waiting in the scan queue |
| **SCANNING** | Currently being indexed |
| **INDEXED** | Last scan completed successfully |
| **MISSING** | Folder path no longer exists on disk |
| **ERROR** | Last scan ended with an error |
| **DISABLED** | Excluded from search results |

### Disabling / enabling a folder

Toggle the **Enabled** switch to exclude a folder from search results without
deleting it or its index data. Hovering the switch shows the tooltip *"Folder
is included in search results"* (when on) or *"Folder is excluded from search
results"* (when off).

### Expert actions

Switch to **Expert** to expose the individual operations on each row:

![Indexed Folders tab in Expert mode](screenshots/06_indexed_folders_expert.png)

*Screenshot contains no third-party photographs.*

| Button | Action |
|--------|--------|
| **Scan** | Incrementally re-index this folder (only files whose modification time changed). |
| **Full Scan** | Force re-extract EXIF for every file in this folder. |
| **Refresh Tags** | Force re-read sidecar files for this folder's indexed images without re-extracting EXIF or rebuilding previews. Newly added and changed sidecars update cached custom tags and descriptions, including search text; deleted sidecars remove both from the cache. Malformed sidecars are left untouched and reported as errors. The operation appears in the persistent activity panel and can be canceled there. |
| **Build Previews** | Render preview-cache JPEGs for every image in this folder. While the build is running on this folder the same button reads **Cancel Previews**. Disabled while another folder's preview build is in progress. |
| **AI-Scan** | Build missing CLIP vector embeddings for this folder only (incremental semantic-index build). While running, the same button reads **Cancel AI-Scan**. Visible only when AI features are enabled in Settings. |
| **AI Full Scan** | Rebuild every CLIP vector embedding for this folder from scratch. While running, the same button reads **Cancel AI Full Scan**. Visible only when AI features are enabled. |
| **Clear Previews** | Delete all cached previews for this folder. Hidden (kept invisible for layout alignment) when nothing is cached. A confirmation dialog asks *"Delete N cached preview(s) for \"<folder>\"? Thumbnails are unaffected."* |
| **Remove** | Remove the folder and delete all its indexed images. A **Remove Folder** confirmation dialog asks before deletion. The original files on disk are not touched. The removal then runs on a background worker behind the modal **bulk-op progress overlay** (see [section 10](#10-marking-images--bulk-actions)), which reports each sub-step — *"Clearing preview cache…"* (cancelable, with an `X / Y` count) followed by *"Deleting index entries…"*. |

---

## 5. Indexing Progress

The bottom of the **Indexed Folders** tab contains five persistent activity
columns: **Indexing**, **Thumbnails**, **Refresh Tags**, **Previews**, and
**AI-Scan**. Each
column shows its own operation independently. When a column is idle, its bar
is empty and its status reads **Idle**.

- **"Indexing folder N of M"** / **"Indexing"** — file-indexing phase. Shown
  while the indexer is processing folders from the queue.
- **"Thumbnails"** — thumbnail-cache phase, started automatically
  after indexing finishes.
- **"Refresh Tags"** — sidecar-tag refresh phase, started directly in Expert
  mode or after indexing in a Basic workflow. It runs in this activity column
  without opening the modal bulk-operation overlay.
- **"Previews"** — preview-cache phase, started by the **Build
  Previews** button on a folder row.
- **"AI-Scan"** — CLIP image-vector phase, started directly in Expert mode or
  as the final phase of a Basic workflow when AI features are enabled.

Each active column contains:

- **Progress bar** — indeterminate while the total is still being computed,
  then a percentage once it is known.
- **Count label** — **"Scanning for images…"** at the start of indexing
  discovery; **"N indexed, scanning…"** while indexing has started but the
  total file count is not yet known; **"Preparing…"** for the thumbnail and preview
  phases before the total is known; then `n / total files` (indexing) or
  `n / total images` (thumbnails and previews).
- **Current file** — name of the file being processed.
- **Cancel button** — stops that operation. While an indexing or thumbnail
  cancel is in flight the label changes to **"Canceling…"** and the button is
  disabled until the worker has stopped.

While AI scanning is active, the affected folder row also shows a spinner and
an **AI-Scan** or **AI Full Scan** badge. Its normal folder status returns when
the operation stops.

Across **all tabs**, folder-operation messages in the **status bar** begin with
the indexed folder name. While indexing, refreshing tags, building thumbnails
or previews, or running AI-Scan, that folder name pulses in the accent colour
so the active folder remains visible even when you are working in Search or
Browse. There is no separate activity dot or redundant **Indexing…** label. The
status bar also shows brief event messages to its right (such as "Indexed 42
images" after a scan completes).

### Self-healing cache cleanup

At the end of every successful folder index run, DonkeyLens runs a quick
garbage-collection pass over the thumbnail and preview cache directories.
Any cached file whose source image is no longer present in the index (because
the file was deleted, moved, or renamed since the last scan) is removed. The
status bar shows **“Cleaning up cache…”** while the sweep runs. This keeps the
cache compact and self-heals across crashes or external file deletions, so
you never need to manually clear the cache directory.

### Pause and resume

If you close the application while indexing is in progress, the current folder
is saved as **QUEUED**. The next time you open DonkeyLens and unlock the
database the scan queue is automatically restored and indexing resumes where
it left off.

---

## 6. Searching

The **Search** tab is the main way to find photos:

![Search — all images](screenshots/02_search_all.png)

*Photo: [Wild Alpine Ibex](https://commons.wikimedia.org/wiki/File:002_Wild_Alpine_Ibex_Swiss_Alps_and_Creux_du_Van_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

### Running a search

Type any word or phrase into the **Search EXIF metadata…** bar and press
**Enter** (or click **Search**). DonkeyLens performs a full-text search across
every metadata field — camera make and model, lens name, date, GPS coordinates,
keywords, copyright, and more.

Press **Enter** with an empty search bar to show all indexed images.

A **`?`** button at the right edge of the search field shows a syntax
cheat-sheet when hovered. It includes full-text and structured search examples.
You do not need to click it — the tooltip appears automatically on hover.

When the search field contains text a **`×`** button appears to its left.
Clicking it clears the field and immediately shows all images (equivalent to
pressing **Enter** with an empty bar).

While a search is running, a semi-transparent grey overlay dims the entire UI
and the cursor changes to a busy indicator. The overlay clears automatically
when results are ready.

### AI semantic search

**AI Features** are enabled by default on supported platforms, unless previously
turned off in **Settings**. When enabled, the search bar shows an
**EXIF / AI / Hybrid** toggle. Switch to **AI** mode to search by meaning instead of
exact metadata terms.

![Search tab in AI mode](screenshots/09_ai_search_mode.png)

*Photo: [Chateau de Chillon and Dents du Midi](https://commons.wikimedia.org/wiki/File:001_Chateau_de_Chillon_and_Dents_du_Midi_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

In AI mode:

1. Enter a natural-language query such as *"golden eagle over mountain lake"*.
2. Press **Enter** (or click **Search**) to run CLIP semantic retrieval.
3. Choose a precision level:
  - **Fine**: strictest matches (score >= 0.22)
  - **Normal**: balanced default (score >= 0.20)
  - **Broad**: most permissive (score >= 0.18)

AI search requires CLIP vectors to exist for the target images.
Basic folder scans build them automatically when AI features are enabled.
To index for AI search without rescanning metadata, use **AI-Scan** or
**AI Full Scan** in **Expert** mode. The first scan that needs the AI model may
download it. GPU acceleration and optional runtimes such as CUDA remain
opt-in. AI-Scan uses each image's cached preview when one
exists. Otherwise it reads the original, rendering RAW photos from their
embedded preview and videos from a representative frame. RAW photos and videos
that an earlier version skipped get their AI data the next time **AI-Scan**
runs for their folder.

AI vector indexes are tied to the model that created them. If the application
reports missing or incompatible AI index metadata after an upgrade, run
**AI Full Scan** before using AI search.

Vec1 is the only AI backend. If you have an older FAISS AI index, run **AI
Full Scan** for every indexed folder to rebuild the AI index from the originals;
see [Rebuilding an older AI index](#rebuilding-an-older-ai-index).

Packaged native Vec1 loading is being added for Windows, Linux, and macOS on
Apple silicon; those artifacts have not yet been validated. For editable
checkouts, see [From source](#from-source) for the developer staging command
being added. AI features may be unavailable in source installs until the
extension and source-run loading support are ready.

Note for macOS Intel users: AI features are unavailable on macOS Intel (x86_64)
targets and are shown disabled in **Settings**. This is due to PyTorch support
for Python 3.13+ on that platform.

### Search by image

Use a photo instead of a text description to find visually similar photos in
your local AI index.

1. On the **Search** tab, switch to **AI** and select the camera button
   (**Search by image**). Choose one still image, drop it onto the popover or
   query field, or paste an image or one local image file with **Ctrl+V**
   (**Command+V** on macOS). Pasting plain text into the text field still edits it.
2. To use the selected photo instead, choose **Use preview** in the popover
   or **Find similar** next to **Copy** in Preview. **Find similar** switches
   from EXIF or Hybrid search to AI without overwriting that mode's text.
   In **Browse**, it uses the selected photo and opens the **Search** tab.
   **Find similar** also works for RAW photos (CR2, NEF, ARW, DNG, …) and
   videos, which are compared using a representative frame.
3. The search starts immediately. Selecting a match only changes its preview
   and metadata; the reference thumbnail stays fixed. Choose **Find similar**
   again to search from that match. The indexed source itself is excluded when
   known, but separate copies can appear.
4. Press **Enter** in the query field or choose **Search** to repeat the search.
   Change precision or filters to refine it. Choose **Cancel** during a search
   to keep the previous query and results. The remove button restores your AI
   text draft without running it. **Esc** closes the camera popover and returns
   focus to the camera.

![Search by image camera popover with file and preview actions](screenshots/20_search_by_image_input.png)

*Photos: © [Giles Laurent](https://gileslaurent.com), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).*

![An image reference and its ranked results in the Search tab](screenshots/21_search_by_image_results.png)

*Photos: © [Giles Laurent](https://gileslaurent.com), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).*

Search by image never imports or uploads your reference. It uses the local AI
index and respects the active folder, set, date, and other search filters.
If the AI index is empty, use **AI-Scan** in **Indexed Folders**. If it was
built with an incompatible model, use **AI Full Scan** for the affected folders.
If there are no matches, try **Broad** or widen the filters.

**Photos on disconnected drives.** For photos that are already indexed,
Search by image uses the stored AI data and the cached thumbnail or preview,
so **Find similar** still works when the photo's drive is not connected. The
original file is only read when nothing usable is cached or the file has
changed since indexing. If the drive is disconnected and nothing is cached,
the search asks you to connect the drive and try again.

**Partial matches.** While an image reference is active, the **Partial**
button appears next to its name. Turn it on to also find photos that match
part of the reference — for example, a close-up of one person from a group
shot. Each of the reference's four corner views (70% of each side) is
compared with the other photos' full images, and every photo keeps its best
score. The precision controls apply as usual. Partial matches can add loosely
related results and make the search slower, so the option is off by default.

**Image precision.** The cutoffs are separate from the ones for text. A
similarity score measures closeness under the model; it is not a probability.
These cutoffs were checked with the bundled sample photos using the
multilingual OpenCLIP model, taking the best score across each candidate's
full view and four corner views:

| Precision | Minimum cosine similarity | Recompressed/resized copies | Tight crops | Other views of the bearded vulture |
| --- | ---: | ---: | ---: | ---: |
| Fine | 0.88 | 2/2 | 0/2 | 1/4 |
| Normal (default) | 0.82 | 2/2 | 2/2 | 4/4 |
| Broad | 0.75 | 2/2 | 2/2 | 4/4 |

The references were Chillon Castle (fixture `001`) and a bearded vulture
(`010a`). Copies were resized to 640 × 480 or cropped to the upper-left 70%
of each axis, then saved as JPEG at quality 70. The other vulture views were
`010c`, `010d`, `010e`, and `011`. Broad returned the similar-looking Gruyères
castle (0.785), not another view of Chillon. Two golden eagle photographs
scored 0.859–0.874 against the vulture, so both appeared at Normal but not Fine.
The tested unrelated scenes scored at most 0.692 and did not appear. This
small fixture is a calibration check, not a guarantee about different collections.

### Hybrid search

Choose **Hybrid** to search metadata and image content together. For example,
`red deer in snow` returns metadata matches or visually similar images. Results
matching both are combined into one ranked list. Use **Relevance** for the
default ranking, or select another sort order.

To require both metadata and a visual match, use a single `ai:="..."` clause,
for example `Canon ai:="red deer in snow"` or
`tags:="wildlife" ai:="forest"`. Folder, format, date, set, marked-only, and
structured metadata filters remain restrictions. An empty query shows all
images in scope. The **Fine**, **Normal**, and **Broad** controls set the same
visual similarity thresholds as AI search.

Hybrid searches with visual text require an available AI index. If it is
missing or empty, the search reports an error rather than silently dropping
the visual condition. At most 2,000 visual candidates are displayed after
filters; metadata matches are retained in discovery searches. When a limit
applies, the result count shows both the displayed and total matches. Timeline
counts include all matching images before that limit and ignore the selected
date range. Hybrid searches are limited to one million images in scope.

### Filtering by format

When results contain more than one file format, a row of format chips appears
below the search bar. Click a chip to show only that format:

```
All   CR2 · 1459   JPG · 563   TIF · 113   PNG · 2
```

Click **All** to return to unfiltered results.

### Filtering by folder

When you have two or more indexed folders enabled, a **Folder(s)** dropdown
appears in the RESULTS header bar, to the left of the **Sort** control. It is
hidden when only one folder is indexed.

The button label reflects the current filter state:

| Label | Meaning |
|-------|---------|
| **All folders** | No folder filter — results span all enabled folders |
| _Folder name_ | Exactly one folder is selected |
| **N folders** | N individual folders are selected |

Click **Folder(s)** to open the selection popup. Tick **All folders** to clear
any active filter; tick one or more folder names to restrict results to those
folders only. Multiple folders can be selected simultaneously. Hovering over a
folder name shows its full path as a tooltip.

> **Drive roots on Windows** — when an entire drive (e.g. `C:\`) is added as
> an indexed folder it appears in the dropdown with a friendly label such as
> **"OS (C:)"** (volume name + drive letter), rather than a blank entry.

![Folder filter popup](screenshots/07_folder_filter.png)

*Photo: [Chateau de Chillon and Dents du Midi](https://commons.wikimedia.org/wiki/File:001_Chateau_de_Chillon_and_Dents_du_Midi_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

### The selection chip

Whenever at least one image is marked (or the marked-only filter is active), a
**selection chip** appears in the RESULTS header bar next to the **Folder(s)**
dropdown. It shows the current marked count:

| Label | Meaning |
|-------|---------|
| `☑ N` | Every marked image is in the current results |
| `☑ here/total` | Only some marked images match the current filters (e.g. `☑ 12/87`) |

Click the chip to toggle the **marked-only filter** — the tooltip switches
between *"Show only selected images"* and *"Show all results"*. While the
filter is active the chip stays highlighted so you always know which view
you are looking at.

### Sorting results

Use the **Sort** dropdown at the top-right of the results panel:

| Option | Description |
|--------|-------------|
| Date taken ↓ | EXIF capture date, newest first (default) |
| Date taken ↑ | EXIF capture date, oldest first |
| Name A→Z | Filename ascending |
| Name Z→A | Filename descending |
| Path A→Z | Full path ascending |
| Path Z→A | Full path descending |
| Largest | File size, largest first |
| Smallest | File size, smallest first |

**Date taken ↓/↑** sorts by the capture timestamp stored during indexing.
DonkeyLens resolves this timestamp from a prioritised chain: primary EXIF
fields (`DateTimeOriginal`, `CreateDate`) are tried first; if none are present,
XMP, IPTC, and QuickTime creation fields are consulted; as a last resort the
file-system creation time (macOS/Windows) or modification time (Linux) is used.
Infrastructure metadata such as ICC colour-profile dates is never used.
Images with no resolvable date appear at the end of the list in both directions.

The chosen sort order is remembered per database and restored automatically
the next time you open the application.

### Filtering by capture year

Whenever at least one indexed image has a known capture date a **year histogram**
appears below the format chips in the Search tab. Each bar represents one
calendar year; its height is proportional to the number of matching images taken
in that year relative to the busiest year. A small spinner appears in this area
while the timeline counts are loading or refreshing.

For non-empty AI queries, the active folder, format, and capture-date filters
determine eligibility before the 2,000-image display limit is applied. Images
from other years cannot crowd out eligible matches. Results remain ordered by
semantic similarity, with multiple views pooled into one result per image.
The AI timeline counts all threshold-qualified images in the active folder and
format scope, independently of the selected dates and display limit. An empty
AI query continues to show all images in scope, subject to the active filters.

| Action | Effect |
|--------|--------|
| **Click a bar** | Filter results to images captured in that year |
| **Shift-click a different bar** | Extend the selection to cover the range between the two bars |
| **Click the active bar again** | Clear the year filter |
| **× chip** (right side of histogram) | Clear the year filter |

A tooltip on each bar shows the year and image count. When a filter is already
active, hovering a bar that is not the sole selected year shows "Shift-click to
extend range".

Images that have no resolvable capture date are excluded from results while a
year filter is active.

### Loading more results

Results are loaded in batches as you scroll. When you reach the bottom of the
result list the next batch is fetched automatically. The total match count is
shown next to the **RESULTS** badge in the panel header.

### Opening images from results

**Single-click** a result card to select it and load the preview and metadata
panels. Each card lists the camera, date, dimensions, exposure, and file size,
plus the file's **SHA-256** content fingerprint when one is stored. The same
details appear on the file cards in the Browse tab. Fingerprints are recorded
when a file is indexed; rescanning a folder fills them in for files indexed
before fingerprints existed, without re-reading unchanged metadata.

**Double-click** a result card to open the file or folder in your system's
default application:
- Double-clicking the **thumbnail** (left side of the card) opens the image
  in your default image viewer.
- Double-clicking the **info area** (right side of the card) opens the parent
  folder in the system file manager. On Windows, Explorer opens with the file
  highlighted; on macOS and Linux the parent folder is opened.

If the original file cannot be reached — for example when the folder that
contains it is not currently mounted or attached — nothing is opened and a
**red warning** appears in the status bar at the bottom of the window naming
the indexed folder you need to (re)attach or mount, e.g. *"Original data
source not attached: D:\Photos — attach or mount this folder to open files."*

### Search examples

| Query | What it finds |
|-------|---------------|
| `Canon EOS R5` | All images shot with a Canon EOS R5 |
| `"golden eagle"` | Images with that exact phrase in indexed text |
| `Switzerland 2024` | Images containing both terms in indexed text |
| `Canon OR Nikon` | Images containing either camera make |
| `Fuji*` | Images with a token beginning with `Fuji` |

### Advanced query syntax

The search box accepts the full **SQLite FTS5** query language:

| Syntax | Example | What it does |
|--------|---------|--------------|
| `term` | `Canon` | Keyword anywhere in metadata |
| `"exact phrase"` | `"red deer"` | Terms must appear adjacent and in order |
| `term1 AND term2` | `Canon AND 50mm` | Both terms must be present |
| `term1 OR term2` | `Canon OR Nikon` | Either term must be present |
| `term1 NOT term2` | `"red deer" NOT captive` | Phrase present, excluded term absent |
| `prefix*` | `Fuji*` | Matches any token starting with the prefix |

Multiple terms without an operator (`Canon 50mm`) are treated as an implicit AND.

ExifTool stores metadata with group-prefixed keys such as `GPS:GPSLatitude` or
`ExifIFD:FocalLength`. You can type these directly in the search box — the colon
is treated as a word separator, so `GPS:GPSLatitude` becomes an implicit AND
of `GPS` and `GPSLatitude`.

### Exact tag, description, and text filters

Use structured filters when you need exact tag membership or want to search
non-tag text separately from tags:

| Syntax | Example | What it finds |
|--------|---------|---------------|
| `tags:=` | `tags:="red deer, landscape"` | Images with both exact effective tags |
| `embedded-tags:=` | `embedded-tags:="landscape"` | Images with that non-excluded embedded keyword |
| `custom-tags:=` | `custom-tags:="summer holiday"` | Images with that custom sidecar tag |
| `description:=` | `description:="sunset"` | Descriptions containing `sunset` anywhere |
| `text:=` | `text:="golden eagle"` | Images with that phrase in non-tag text |
| `text-not:=` | `text-not:="captive"` | Excludes the phrase from non-tag text |

Tag values are matched case-insensitively as complete values, not as words or
substrings. Multiple values are comma-separated and all must be present. The
default `tags:=` filter searches the effective collection: embedded keywords
not excluded for that image, plus custom sidecar tags. Excluding all embedded
keywords does not exclude custom tags.

Tag values are matched case-insensitively as complete values, not as words or
substrings. Commas separate multiple tags, and every listed value must be
present. The default `tags:=` filter searches the effective collection:
embedded keywords not excluded for that image, plus custom sidecar tags.
Excluding all embedded keywords does not exclude custom tags.

Description filters perform case-insensitive substring matching across both
embedded and custom descriptions. Unlike exact tags, they can match inside a
word; for example, `description:="sun"` can match *sunset*.

`text:=` and `text-not:=` use FTS phrase matching on filenames, non-keyword
embedded metadata, and custom descriptions. Embedded IPTC/XMP keyword values
and custom sidecar tags are excluded from this text collection. These operators
match phrases, not arbitrary substrings.

### Combining expressions and filters

The ordinary full-text expression can use the FTS operators above. Structured
filters can also be joined with uppercase `AND` or `OR`; adjacent structured
filters without an operator default to AND. AND has precedence over OR. The
ordinary full-text expression, when present, is ANDed with the complete
structured-filter expression. For example:

| Query | Meaning |
|-------|---------|
| `(Canon OR Nikon) tags:="wildlife"` | Canon or Nikon images that have the exact effective tag `wildlife` |
| `"red deer" NOT captive tags:="wildlife, landscape"` | The phrase without `captive`, plus both exact effective tags |
| `tags:="red deer" AND description:="golden"` | The exact tag and a description containing `golden` |
| `tags:="cat, playing" OR text:="green"` | Both exact tags, or the phrase `green` in non-tag text |
| `tags:="red deer" text:="alpine lake" text-not:="zoo"` | The exact tag, the phrase in non-tag text, and no `zoo` phrase in non-tag text |

When filters are separated by spaces, they already mean AND; writing `AND`
between structured filters is optional. OR can join different structured
filters, but commas inside a tag filter always require every listed tag. For
example, `tags:="cat" OR tags:="playing"` matches either exact tag, while
`tags:="cat, playing"` requires both.

---

## 7. Browsing by Folder

The **Browse** tab lets you navigate your library by folder hierarchy:

![Browse tab](screenshots/05_browse_tab.png)

*Photos: [Wild Alpine Ibex](https://commons.wikimedia.org/wiki/File:002_Wild_Alpine_Ibex_Swiss_Alps_and_Creux_du_Van_Photo_by_Giles_Laurent.jpg) and [Wild Golden Eagle](https://commons.wikimedia.org/wiki/File:015_Wild_Golden_Eagle_in_flight_at_Pfyn-Finges_(Switzerland)_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

The left panel shows all indexed folders as an indented list — sub-folders are
indented under their parent. Each entry shows the folder name and a count of
images inside it. Click any folder to show only its images in the centre panel.
Click the highlighted folder again to deselect it and show all images.

The same thumbnail list and preview pane appear as in Search. **Single-click**
an image to select it and load the preview. The preview supports the same
zoom and pan gestures as in Search (scroll wheel, touchpad scroll, touchpad
pinch-to-zoom, drag-to-pan, double-tap to reset — see
[Zooming and panning](#zooming-and-panning)). **Double-click** an image to open
it in your system's default viewer. (Unlike the Search tab, double-clicking in
Browse always opens the image — there is no folder-open shortcut.)

The Browse tab shows the same **METADATA** and **EXIF TAGS** panels as the
Search tab, including the GPS location bar. They appear in a split view below
the image list and preview panel. The inline **Ctrl+F** find bar works on the
Browse tab too — click **Find** in the METADATA panel header (or press
**Ctrl+F** when the Browse tab is active) to search within the metadata text.

The Browse tab preview pane has the same toolbar pill buttons as the Search tab:

- **Copy** — copies the currently displayed preview image to the system
  clipboard. A brief toast notification confirms the action.
- **Save Preview As** (white ⤓) — opens a **Save File** dialog to save the
  preview as JPEG or PNG.
- **Save Original As** (orange ⤓) — copies the original source file
  byte-for-byte to a destination you choose.
- **Show Original / Show Preview** toggle — switches between the cached preview
  (green dot) and the full-resolution source file (orange dot). Only shown when
  the selected image has a cached preview.

While a full-resolution original is loading, a **"Loading original…"** spinner
overlay appears over the preview area (only when **Show Original** is active).

### Navigating the Browse image list

The image list takes keyboard focus as soon as a folder is selected. You can
move through images without touching the mouse:

| Key | Action |
|-----|--------|
| `↓` | Select the next image |
| `↑` | Select the previous image |
| `Page Down` | Jump one page forward |
| `Page Up` | Jump one page backward |

A permanently visible vertical scrollbar (12 px) is always shown on the right
edge of the list so you can drag it or click to jump to any position without
first hovering the right edge.

### Search-tab filter state is preserved

The Browse tab has its own independent navigation context. When you switch from
Search to Browse and back, your active Search query, format chip, date range,
sort order, extension filter, and folder filters are all restored exactly as
you left them — Browse navigation never affects the Search state.

Switching back to the **Search** tab restores the search state exactly as you
left it. Any image previously selected while browsing is not automatically
highlighted in Search.

### Jumping between Search and Browse

Each result card in the **Search** tab has a **Browse →** pill button in its
bottom-right corner (to the left of the selection checkbox). Clicking it:

1. Switches to the **Browse** tab.
2. Navigates to the folder that contains that image.
3. Scrolls the Browse image list to that exact image and selects it.

The Browse tab image list header has a **← Search** back button. Clicking it
returns to the **Search** tab and restores the exact scroll position and
previously-selected image — no need to re-enter the search query.

---

## 8. Image Sets

Image Sets are named collections of references to images in the current
database. They do not copy, move, or modify image files. Membership stays fixed
across searches and restarts until you change it or explicitly reapply the set's
optional saved filter.

![Sets tab with named collections and image members](screenshots/10_sets_overview.png)

*Photo: [Wild Red Deer Switzerland](https://commons.wikimedia.org/wiki/File:014_Wild_Red_Deer_Switzerland_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

### Create and manage sets

Open the **Sets** tab. Click **+** to create an empty set, then select it to
view its members. Set names must be unique within the database, ignoring letter
case. Use **Rename** or **Delete** on a set row to manage it. Deleting a set
removes only its name, saved filter, and memberships; images, sidecars, and tags
are not changed.

Use the **Add** scope to add the selected image, marked images, all current
Search results, or every image in the current Browse folder. Search-result and
folder operations include the complete scope, not only rows currently loaded or
visible. After an AI search, **Current results** uses the exact AI result list,
not a metadata search for the same words. Visiting Browse before opening Sets
preserves that Search scope; use **Browse folder** to add the browsed folder
instead. An empty AI result list adds no images.
Click **Remove** on a member row to remove that image from the set;
removing it does not delete the image from the database or disk. Repeating an
add or remove is safe. Removing an image from the index also removes its set
memberships.

### Search by set

The **Set** filter in the Search toolbar controls which set members appear:

- **Ignore** applies no set filter, so Search can return any indexed image.
- **All sets** returns images belonging to at least one set.
- A named set returns only that set's members.

Changing the Search filter never changes set membership. Returning to Search
from Browse restores the previous set filter with the rest of the Search state.
If that set was deleted in the meantime, the filter returns to **Ignore**, and
**Current results** on the Sets tab also ignores the deleted set.

Click the **Open in Search filtered to this set** button on a member row to
jump to Search, select that set, and select the image so its preview and details
load. The jump leaves AI mode and clears the current query and other Search
filters so they cannot hide the selected member. It does not change set
membership. The member row remains highlighted when you return to Sets.

### Saved filters

A set can store one optional filter. Choose **Save current Search** to save the
current Search conditions, or **Edit filter** to build conditions directly.
The editor supports indexed text, folders, file type, capture date, marked
state, and named metadata fields. Combine conditions with nested **All** and
**Any** groups. A saved filter is not applied automatically and does not change
membership until you choose **Add matches** or **Replace members**.

- **Add matches** adds matching images and keeps existing members.
- **Replace members** makes membership equal to the filter matches. Confirm if
  the filter matches no images before the set is emptied.

Reapplying checks the whole active database, independent of Search filters and
pagination. Long operations show progress and can be canceled; changes already
completed are not rolled back.

### Saved Hybrid views

After running a Hybrid search, select a set and choose **Save view** to save
the search text, precision, sort order, and filters. Choose **Restore view** to
return to that search. This view is separate from the set's saved membership
filter: restoring it does not change set members, and **Add matches** or
**Replace members** still use the saved membership filter.

![Set filter editor](screenshots/11_set_filter_editor.png)

*Photo: [Wild Red Deer Switzerland](https://commons.wikimedia.org/wiki/File:014_Wild_Red_Deer_Switzerland_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Visible in the background; screenshot composite licensed CC BY-SA 4.0.*

### Actions and tagging in Sets

On the **Sets** tab, the **Action** menu targets the selected set, independent
of Search filters. Current-results derivative generation uses all set members;
marked-image actions use only marked members of that set. JSON export uses
marked set members when any are marked, otherwise all members. Mark images from
Search or Browse before using a marked-image action in Sets.

![Action menu scoped to a selected image set](screenshots/14_set_action_menu.png)

*Photo: [Wild Red Deer Switzerland](https://commons.wikimedia.org/wiki/File:014_Wild_Red_Deer_Switzerland_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

The tagging drawer and **Copy tags and descriptions** panel are also available
in Sets. Select a member first; double-clicking a member selects it and opens
the tagging drawer. See [Custom Tags and Derivatives](#13-custom-tags-and-derivatives)
for single-image tagging, set copy targets, and derivative actions.

---

## 9. Viewing Metadata and EXIF Tags

Selecting any image in the result list populates three panels:

![Search results with detail panels](screenshots/04_search_milky_way.png)

*Photo: [Vertical panorama of the Milky Way during Perseids](https://commons.wikimedia.org/wiki/File:035_Vertical_panorama_of_the_Milky_Way_during_Perseids_seen_from_Oeschinensee_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

### Preview

The right pane shows a full-resolution preview of the selected image scaled to
fit the available space. For RAW files (CR2, CR3, NEF, ARW, DNG, etc.) the
embedded preview JPEG is used. A cached thumbnail is shown immediately as a
low-resolution placeholder while the full image is loading; the full image fades
in once it has been decoded.

#### Show Preview / Show Original

When the selected image has a cached preview JPEG, a small pill toggle appears
at the right edge of the **PREVIEW** header bar. The label tells you what
clicking it will do:

- **Show Original** (with a green dot) — you are currently looking at the
  cached preview; click to load the full-resolution source file.
- **Show Preview** (with an orange dot) — you are currently looking at the
  full-resolution source; click to switch back to the cached preview.

The pill is useful for RAW files: the cached preview decodes instantly and is
sufficient for most viewing, but switching to **Show Original** loads the
full-resolution image when you want to zoom in for detail. The toggle is hidden
when no cached preview is available for the selected image.

While a full-resolution original is loading, a small **"Loading original…"**
overlay with a spinner appears over the preview area so you know the image is
being decoded (large RAW files may take a few seconds).

> The **Show Preview / Show Original** toggle is available in both the
> **Search** and **Browse** tabs.

#### Copying the preview image

You can copy the currently displayed preview image to the system clipboard in
two ways:

- Click the **Copy** pill button in the **PREVIEW** header bar toolbar
  (the leftmost of the pill buttons).
- **Right-click** anywhere on the preview image and choose
  **Copy Image to Clipboard** from the context menu.

Both actions are available in the **Search** and **Browse** tabs. A brief
toast notification at the bottom of the window confirms that the image has
been placed on the clipboard. If rendering fails for any reason, the file
path is copied as plain text instead.

#### Saving the preview image

A **Save Preview As** button (white ⤓) appears in the **PREVIEW** header bar
toolbar — the second pill from the left — when an image is selected. Clicking
it opens a native **Save File** dialog with the filename pre-filled as
`<stem>_preview.jpg`, where `<stem>` is the original file's base name without
its extension. The available save formats are:

- **JPEG** (`.jpg` / `.jpeg`)
- **PNG** (`.png`)

The saved image is the currently displayed preview. If the **Show Original**
toggle is active, the high-resolution source is used; otherwise the cached
preview JPEG is saved.

A brief toast notification **"Preview saved"** confirms the export.

You can also trigger this action by right-clicking anywhere on the preview
image and choosing **Save Preview As…** from the context menu.

#### Saving the original file

A **Save Original As** button (orange ⤓) appears in the **PREVIEW** header bar
toolbar — the third pill from the left — when an image is selected. Clicking
it opens a native **Save File** dialog with the original filename pre-filled as
the suggested name. The source file is copied byte-for-byte to the chosen
destination — no re-encoding takes place.

A brief toast notification **"Original saved"** confirms the copy.

You can also trigger this action by right-clicking anywhere on the preview
image and choosing **Save Original As…** from the context menu.

#### Recreate Thumbnail / Recreate Preview

The preview context menu (right-click on the preview image) also offers two
rebuild actions, useful when a cached thumbnail or preview ever looks wrong
(for example a video frame that was extracted before the rotation fix):

- **Recreate Thumbnail** — deletes the cached thumbnail for the selected
  image (including any `.skip` sentinel that previously marked it as
  unthumbnailable) and re-queues thumbnail generation. The thumbnail in the
  left-hand result grid refreshes automatically as soon as the new file is
  written — you do not need to switch images or restart the app.
- **Recreate Preview** — deletes the cached preview JPEG for the selected
  image. The preview pane re-renders the image immediately on next display.

Both actions only affect the selected image; other cached thumbnails and
previews are left untouched.

#### Zooming and panning

The preview supports cursor-anchored zoom and drag-to-pan:

| Input | Action |
|-------|--------|
| **Ctrl + scroll wheel** (mouse) | Zoom in / out, anchored to the cursor position |
| **Ctrl + two-finger scroll** (touchpad) | Zoom in / out, anchored to the cursor position |
| **Touchpad — pinch** | Zoom in / out, anchored to the pinch centroid |
| **Click and drag** / **two-finger drag** | Pan the zoomed image in any direction |
| **Plain scroll wheel / two-finger scroll** | Pan vertically when zoomed in |
| **Double-click** / **double-tap** | Reset zoom to fit |

Zoom is capped at **16×**. A badge in the bottom-right corner of the preview shows
the current zoom level when it is above 1×. Changing the preview source, including
selecting a new image or switching between preview and original, resets the zoom
to fit.

### Metadata panel (bottom-left)

Displays the metadata for the selected image as formatted, indented JSON. Click
the **Find** button in the panel header (or press **Ctrl+F**) to open an inline
search bar and find any tag value. Press **F3** (or click the ▼ / ▲ arrows) to
jump through all matches. Search terms from the main search bar are highlighted
automatically.

When the file's SHA-256 content fingerprint is stored (computed during
indexing), it appears as a
**File:SHA256** entry at the top. If the file on disk has been modified since
the fingerprint was recorded, the entry is marked
**(file changed since hashing)**. The same panel is shown in the Browse tab.

#### GPS location bar

When the selected image contains GPS coordinates in its EXIF metadata, a thin
bar appears directly below the **Find** bar. It shows a 🗺 icon, a
**"GPS location —"** label, and three links you can click to view the location
on a map:

| Link | Service |
|------|---------|
| **OpenStreetMap** | Opens the coordinates on [OpenStreetMap](https://www.openstreetmap.org) at zoom level 14 |
| **Google Maps** | Opens the coordinates in [Google Maps](https://www.google.com/maps) |
| **GeoHack** | Opens the [Wikimedia GeoHack](https://geohack.toolforge.org) coordinate hub — lists nearby Wikipedia articles and dozens of map services |

The bar is hidden when the selected image has no GPS data, or when nothing is
selected. Hovering over a link shows the full URL in a tooltip.

![GPS location bar](screenshots/08_gps_location_bar.png)

*Photo: [Xenakis UPIC system computer unit](https://commons.wikimedia.org/wiki/File:Xenakis_UPIC_system_computer_unit_2.jpg) by 1904.CC (Manuel Schmalstieg), [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/), via Wikimedia Commons. Scaled/cropped in the UI; attribution is voluntary.*

### EXIF Tags panel (bottom-right)

Displays the same metadata as a clean two-column list, sorted alphabetically.
Hover over a truncated tag or value to see the full text in a tooltip.

You can drag the divider between the two bottom panels to adjust the split.
By default they start at **50 % / 50 %**.

---

## 10. Marking Images & Bulk Actions

Every result card has a **checkbox** in its bottom-right corner. Tick it to
*mark* that image — marks persist across searches, tab switches, and app
restarts (the state is stored in the encrypted database). The same checkbox
is present on the cards in the **Browse** tab, so you can mark images while
browsing as well as while searching. Marked images are the input for the
bulk actions in the **Action** menu.

The menu bar exposes two menus dedicated to marking and bulk actions.

### Select menu

| Action | What it does |
|--------|--------------|
| **Select All** | Marks every image matching the current filters (search query, format chip, folder filter, marked-only toggle). Runs on a background thread in batches so the UI stays responsive. |
| **Deselect All** | Unmarks every image matching the current filters. |
| **Invert Selection** | Flips the marked state of every image matching the current filters. |
| **Select Images Without Thumbnail** | Marks every matching image whose thumbnail has not been cached on disk yet. Images the thumbnailer has permanently given up on (oversized files or decoder errors, recorded as a `.skip` sentinel) are also marked, so you can act on them — for example by exporting the metadata or deleting the offending files. Like the other Select actions, it respects the active search query, format chip, folder filter, and marked-only toggle. |

All four actions show the **bulk-op progress overlay** with a live `X / Y`
counter and a **Cancel** button.

The same modal overlay is also reused for the two long-running maintenance
actions — **Remove Folder** (Indexed Folders tab) and **Reset Database**
(Settings tab). For those, the overlay adds a sub-step detail line describing
the current phase, and for phases that must not be interrupted (such as the
database vacuum during a reset) it hides the **Cancel** button and shows a
*"This step cannot be canceled…"* notice instead.

### Action menu

On Search and Browse, the Action menu uses the marked images or the complete
current result scope, as described below. On Sets, it is restricted to the
selected set: marked-image actions use only marked members, and current-results
actions use all set members.

| Action | What it does |
|--------|--------------|
| **Export Metadata as JSON…** | Writes the EXIF metadata of every marked image to a JSON file you choose via a Save dialog. The export honours the current **Sort** order (date taken, filename, path, or size). When nothing is marked, it exports all current results. On Sets, it exports marked members when present, otherwise all members of the selected set. The on-disk layout is controlled by **Settings → JSON Export Formatting** (see *Settings*). |
| **Generate Tagged Derivatives for Current Results…** | Opens the derivative export dialog for every image matching the current Search filters, including unloaded pages. On Sets, it processes every member of the selected set. |
| **Generate Tagged Derivatives for Marked Images…** | Opens the derivative export dialog for marked images. On Sets, only marked members of the selected set are used. Disabled when the current scope has no marked images. |
| **Move Marked Images to Recycle Bin…** | Moves marked image files and their tagging sidecars to the Recycle Bin and removes the originals from the index. In Search and Browse, the scope is the current marked set; on Sets, only marked members of the selected set are targeted. The action asks you to type the marked count before it is enabled. |

Long-running actions show progress and support cancellation. Completed
derivatives remain in the target folder. Completed moves remain in the
Recycle Bin; incomplete entries are tracked for review or retry.

#### Confirming a move to the Recycle Bin

The confirmation dialog requires an extra step:

1. The dialog states how many marked image files and sidecars will be moved.
2. A text field asks you to **type the exact count** into the confirmation box.
3. The **Yes** button stays disabled until the typed number matches the count.
4. **Cancel** (or closing the dialog) aborts without moving anything.

The move is staged and verified before each original and sidecar is removed.
After it completes, use **Undo** or open the **Recycle Bin** tab to review and
restore the batch. Undo restores entries to their original paths.

### Tip — auto-sized menus

The Select and Action menu popups are sized to fit their longest item, so
dynamic labels such as *"Move Marked Images to Recycle Bin… (1234 selected)"*
are always shown in full and never truncated.

---

## 11. Finding Duplicates

The **Duplicates** tab scans image files in enabled indexed folders. It does
not modify originals during the scan or review. The scan is limited to folders
you select; a scan scope cannot include a disabled or unknown folder.

Choose which detection methods to use:

- **Exact** compares complete SHA-256 file fingerprints and finds byte-identical
  image and video files. Indexing stores a file's fingerprint whenever it reads
  a new or changed file. Exact scans use only stored, up-to-date fingerprints;
  they do not read originals to compute missing hashes. Files with missing or
  outdated fingerprints are skipped and reported. Rescan their indexed folders
  to create current fingerprints.
- **Likely** uses perceptual-image matching for still images that appear similar
  after resizing/encoding differences. It uses an up-to-date cached preview
  (see **Build Previews**), or the cached thumbnail if the preview is unavailable.
  It never decodes the original for matching. Files without either cached image
  are skipped and reported. Like Exact matching, it needs current stored content
  fingerprints so review decisions can be checked safely.
  Choose **Likely precision**: **Super Strict** allows at most one differing
  perceptual-hash bit (maximum distance 1), **Strict** allows up to 4,
  **Balanced** keeps the previous default (8), and
  **Broad** allows more differences (12) but may include unrelated images.
  This setting is also available in Settings and is independent of Visual precision.
- **Visual (local AI)** compares stored AI image vectors. Enable local AI
  indexing first. Visual scanning excludes videos and reports how much of the
  selected still-image scope has stored AI vectors. Choose a minimum similarity:

  | Precision level | Minimum similarity |
  |----------|----:|
  | Nearly identical | 0.9999 |
  | Nearly identical | 0.999 |
  | Nearly identical | 0.99 |
  | Extremely close match | 0.98 |
  | Nearly identical | 0.97 |
  | Very close match | 0.96 |
  | Very close match | 0.94 |
  | Close match | 0.92 |
  | Close match (default) | 0.90 |
  | Broader match | 0.85 |
  | Broader match | 0.80 |
  | Loose match | 0.70 |

  The number is a similarity cutoff, **not a probability**. Higher cutoffs are
  stricter; lower cutoffs may include more edits or crops but also unrelated
  images. These levels are experimental and not calibrated against a
  representative photo library.
  The strictest options, **0.999** and **0.9999**, can reduce false matches
  but may miss genuine duplicates. They still compare AI vectors, not page
  text or pixels; different manuscript pages can appear similar to the AI.

  **Nearest-neighbor candidates** sets how many distinct candidate images to
  consider per image before applying the cutoff. Choose a whole number from
  1 to 1,000; the default is 5. A match can also be found when the other image
  is searched, so an image can have more than that many matches, and groups
  have no size cap. Candidate search is approximate and can miss matches.
  A low candidate count can omit strong matches in large groups; increase it
  when finding more matches matters.
  The AI index is trained automatically in the background when needed; you can
  cancel the scan during training. Only a whole index with fewer than 128
  vectors uses an exact search instead.

The methods can be used together. A pair already found by Exact is not repeated
under the other methods. Duplicate-like results are not proof that two files
should be discarded; edge cases, edits, crops, burst sequences, and different
versions can be flagged or missed.

### Reviewing a result

The toolbar at the top holds the scope selection (**Folders** or **Sets**),
**Scan selected folders** or **Scan selected sets**, **Refresh**,
**Reset review**, **Apply reviewed** and **Open Recycle Bin**. Below it, the
scan options are always shown: the detection methods, the visual precision,
**Nearest-neighbor candidates**,
the preferred exact keeper and **Save scope as default**. The
result list is on the left; the selected match's images are compared side by
side on the right, with thumbnails above the previews and each image's actions
anchored at the bottom of its pane.

![Duplicates tab showing a three-image group, thumbnails above the previews, and a blue Scan button](screenshots/17_duplicates_overview.png)
*Photos: © [Giles Laurent](https://gileslaurent.com), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)*

1. Choose whether to scan by **Folders** or by **Sets**, select one or more
   folders or sets, then click **Scan selected folders** or
   **Scan selected sets**.
2. Wait for the scan. The window is locked while it runs: short scans only
   show a busy cursor; if the scan takes longer than 3 seconds, a progress
   window shows the current step (for example *Step 2 of 3 — Comparing similar
   images…*), how many files have been processed, the elapsed time, an
   estimate of the time left in the current step when available, and a **Cancel**
   button. During detection, it also shows the non-exact matches, similar groups,
   exact groups and unique files found so far. These counts are provisional:
   newly found matches can join groups, so the group count can decrease.
   Before matching starts, the window shows preparation steps such as *Checking
   file sizes…* or *Loading AI image vectors…*. Canceling keeps matches already
   accepted. If the AI index
   changes during a Visual scan, the scan fails instead of using mixed index
   versions; scan again after indexing finishes.
3. Filter the results above the list by match type or **Pending only**. The
   line below the filters shows how many exact and similar groups are listed.
   Large result lists load more cards automatically as you scroll down.
4. Select a group. While the result list has focus, use **Up** and **Down** to
   move between groups. The image on the left is the **Reference** and is always
   kept. It stays on the left while you compare the other images.
5. Select another image from the thumbnails above the comparison. Click
   **Keep** or **Move to bin** under that image. Each choice affects only that
   file, not the other files in the group. The next undecided image is shown
   automatically when available.
6. To use a different reference, show that image on the right and click
   **Use as reference**. The new reference is kept. The previous reference
   remains kept unless you explicitly select it and choose **Move to bin**.
7. **Keep all** keeps every file in the group; **Skip** leaves the group out of
   removal. Completing, keeping all, or skipping a group selects the next
   eligible group when available.
8. **Nothing has moved yet.** Click **Apply reviewed**, check the complete
   list of paths to move and the files being kept, then confirm. Canceling the
   confirmation leaves all files in place.
   When applying finishes, successfully applied groups are removed from the
   result list without rescanning. Failed or unfinished groups remain visible.

**Example: three images, keep one.** With A as the reference, compare B and
choose **Move to bin**, then compare C and choose **Move to bin**. A stays kept
throughout. If C is worth keeping too, choose **Keep** for C instead. There is
no additional group-wide removal action. Confirm only if the selected files
really are unwanted copies; different document pages should usually be kept.

To start over, click **Reset review** and confirm. Every group in the current
review returns to pending: all **Keep**, **Move to bin**, **Keep all** and
**Skip** decisions are cleared and pinned references revert to the suggested
reference. The reference is still shown as kept; the other images become
undecided. No files are moved or deleted.

The scope selection is independent of Search. The **Folders** / **Sets**
choice is shown when the database has image sets; without sets, scans always
use folders. With **Folders**, only images in the selected folders are
compared, and **All folders** removes the restriction. With **Sets**, only
images that belong to at least one selected set are compared, wherever they
are stored, and **All sets** compares every image that belongs to any set.
Choose **Save scope as default** to reuse the scope choice and selection when
the app next opens. Scanning with a different selection does not
change the default.

Exact groups remain separate. Likely (perceptual) and Visual (local AI)
matches that share files are combined into one group. Every image in that
group is compared against the same kept reference, even if the scan did not
record a direct match between those two particular files. Original match
scores are preserved and are shown only for the actual comparison they describe.
Older pair-by-pair decisions must be reviewed in this grouped workflow;
they are not automatically applied. Previously replaced decisions are never
reactivated when a later scan changes a group's membership.

Each card shows a representative thumbnail, filename and path; date, dimensions
and file size also appear when available. Exact cards show the file count and
review status. Similar-group cards also show their file count and review status.
The match-type and pending filters limit which cards are listed, not which
files belong to a group.

For groups with more than two images, a thumbnail strip appears above the
side-by-side comparison. Click a thumbnail to compare that image with the
reference. Use **More files** when shown to load another page. Each thumbnail
shows its own choice. The action buttons stay at the bottom of each image pane.

> **Similar-looking images are not necessarily duplicates.** Check each image
> before choosing **Move to bin**, especially scanned documents with different
> pages.

For a selected AI match, the evidence shows its exact similarity score, the
image views that produced it, and the AI model profile and index revision.
Evidence may be unavailable for older reviews or while it is pending.

The reference and comparison previews use the same controls as Search: **Ctrl +
scroll wheel** or a pinch to zoom, drag to pan, and double-click or double-tap
to reset. Zoom is limited to **16×**. **Link zoom and pan** is checked by
default, so zooming or panning either preview moves both to the same part of
the image; uncheck it to zoom and pan them independently. If the two images
differ in shape or resolution, both previews centre on the same relative point
of the picture as closely as their edges allow. Checking it again
aligns the comparison with the reference. Changing a preview's source resets
its zoom to fit; when the previews are linked, both reset.

Under each image are its file name, folder, dimensions, size, sidecar presence
and sets.

Reference changes and individual choices are saved immediately in the encrypted
database; there is no separate save step. When you open the tab after unlocking, the latest review is
loaded automatically with your decisions. **Refresh** re-checks the files of
that review against the disk and marks groups whose files have changed as
stale. The check relies on the stored fingerprints, so unchanged files are not
re-read.

If an image or adjacent sidecar changes after a review, the group is marked
stale and must be rescanned before it can be applied. If a folder is offline,
it is reported and is not silently treated as an empty duplicate result.

Scan and removal errors, unavailable folders, and skipped detection methods
are saved to a text report instead of filling the bottom of the screen.
Click **Open error report** to review the details in your operating system's
default text editor. If saving or opening the report fails, a short error
message appears on the screen; saving failures also log the original details.

Reports are retained in the **reports** subfolder of the database's private
data directory. They are plain-text files and may contain image paths.
Delete them manually when no longer needed. Starting another operation clears
the link, but does not delete earlier reports.

### Applying the review

Click **Apply reviewed**, in the toolbar at the top, to open a confirmation summary listing each file
selected for removal, the group keepers, sidecar status, and byte count.
Confirming moves only the **Move to bin** choices from completed reviews.
Each applied group must have at least one keeper and no undecided choices;
pending and skipped groups are not applied.

![Apply reviewed confirmation listing the files to move, keepers, sidecars, and byte counts](screenshots/19_duplicates_apply_reviewed.png)
*Photos: © [Giles Laurent](https://gileslaurent.com), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)*

The application rechecks file and sidecar fingerprints immediately before
moving them and requires a keeper to remain available. If the same file is
marked for the Recycle Bin in multiple groups, or marked in one group and kept
in another, the affected groups are not moved. The status names the first
problem; **Open error report** lists the full paths. To move a file, mark it
in only one group and **Skip** any other reviewed group that conflicts with
that choice, then click **Apply reviewed** again. Completed removals are stored
as entries in the Recycle Bin.

Set **Retention for future removals** under **Settings > Recycle Bin**:
7, 30, or 90 days, or **Until emptied manually** for no automatic expiry.
This shared setting applies to all subsequently removed duplicates and marked
images in the current database, not to other databases. Existing bin entries
keep their expiry dates. An existing retention choice is preserved when upgrading.

The scan suggests a reference for each group without selecting any file for
removal. A file in the preferred keeper folder wins for exact copies;
otherwise the image with the highest resolution is suggested, and among
images of equal resolution a filename without a copy marker such as
"- Copy", "Kopie" or "(1)" is preferred. A rescan updates the reference of a
pending group as long as you have not pinned a reference or decided any of its
files.

---

## 12. Recycle Bin

The **Recycle Bin** holds image and tagging-sidecar files removed from
duplicate review or from **Move Marked Images to Recycle Bin**. It is separate
from any operating-system Trash. Open it from the Duplicates tab or from the
tab bar.

### Privacy and backup limitations

The bin is recovery storage, not a backup. The Recycle Bin entry list and
checksums are stored in the encrypted SQLCipher database. Held image and
sidecar files are stored outside the database, encrypted (AES-GCM) with a
random key that lives inside the database. For a password-protected database
they can only be read after unlocking it; changing the database password
re-protects the key without rewriting the held files. Previews are decrypted
in memory and never written to disk. Copies held by an older version are
encrypted in place by the next maintenance run.

Recycle storage is kept alongside the database data for the current database,
in a hashed `recycle-bin-*` directory. Backing up the database alone does not
back up held media; deleting or moving the associated storage breaks recovery.
Back up the database, associated cache/key/data files, Recycle Bin storage,
and the original folders according to your own backup policy. If media recovery
is important, keep a separate, independent backup rather than relying on this
feature. If relocating a database, keep its filename and preserve the same
database/data-directory layout. Renaming a database or changing that layout
changes the expected storage location and does not automatically migrate the bin.

### Reviewing entries

The Recycle Bin uses the same layout as the Search tab: a list of entry
cards on the left, a draggable vertical divider, and a large preview on the
right. Each card shows a thumbnail, the filename, the original path, the
source (**Duplicate review** for files binned by **Apply reviewed**, or
**Moved manually** for files binned by **Move Marked Images to Recycle Bin…**),
removal time, expiry time (or
**Until emptied manually**), file size, and any state/error. Search by
filename or original folder, or filter by source. Large bins load further
entries automatically as you scroll. The count below the toolbar shows the
total number of items, or the matching count out of the total when filters hide
entries. It includes entries that have not yet been loaded into the list.

When the tab opens, the first entry is selected and previewed; click a card to
preview another. Select entries with the checkbox in the bottom-right corner
of each card; **Clear selection** unchecks all of them, including entries
hidden by the current filter. The preview uses the same controls as Search:
**Ctrl + scroll wheel** or a pinch to zoom, drag to pan, and double-click or
double-tap to reset. Zoom is limited to **16×** and resets to fit when the
preview source changes.

Before removing an original, DonkeyLens stages and verifies a copy of the
image and any `.sidecar.json` tagging sidecar in Recycle Bin storage. The
stored copies remain there until restored or permanently emptied.

### Restoring files

Use **Restore selected** to return checked entries to their original paths.
Each card also has its own action pills, right-aligned next to the checkbox:
**Restore** returns that entry to its original path, **Restore with a new
name** chooses a complete destination filename, and **Choose restore folder**
restores under the chosen folder using the original filename.

Restoration never overwrites an occupied image or sidecar path. If the
destination is unavailable or conflicts with existing files, the entry reports
an error and remains available for retry. Retrying can resume incomplete
restores or retries for marked-image removals. Duplicate removals stopped
before completion are best returned to duplicate review and retried there.
When hard links are unavailable, staging and restoration use an atomic
no-overwrite rename where the operating system and filesystem support it.
If neither method is available, the operation fails without overwriting an
existing file; the entry remains tracked for review and recovery.

After a successful restore, DonkeyLens reindexes a destination inside an
enabled indexed folder and tries to preserve its saved set memberships. A
restore outside indexed folders is reported separately and is not added to the
index. Restoring to a new filename also updates the held sidecar's stored
source filename.

After a removal batch completes, **Undo** in the status/action area restores
that batch to its original paths. **View in Recycle Bin** selects the same
batch for review. An undo can restore only entries that still belong to the
completed batch.

### Emptying and automatic retention

To permanently delete only some entries, check them and click **Delete
selected permanently (n)**. The button is enabled only while at least one
entry is checked. The confirmation shows how many entries will be deleted and
their stored logical byte size, and notes any checked entries that are hidden
by the current search/filter (they are included). Entries with an interrupted
operation are skipped; use **Retry** on them first. To confirm, type the
number of entries shown. This operation cannot be undone; unchecked entries
stay in the Recycle Bin.

**Empty Recycle Bin** asks for confirmation and permanently deletes every
tracked entry, including entries outside the current search/filter. The
confirmation shows the entry count and stored logical byte size. This operation
cannot be undone. DonkeyLens does not measure how much physical disk space
is freed; logical stored sizes may differ from actual disk allocation.

Entries retain 7, 30, or 90 days depending on the duplicate setting when they
are moved. **Manual** creates entries with no expiry. For databases unlocked
normally, maintenance reconciles interrupted states and checks expirations on
startup and periodically while unlocked. Expiry never runs permanently in a
closed app. Expired entries are purged only when their stored originals and
storage are available; unavailable original folders and incomplete operations
may defer expiry or report an error.

Cancelled operations and filesystem failures can leave entries in staging,
prepared, restoring, purging, or error states. Such an entry shows a **Retry**
pill on its card instead of the restore pills. **Retry** finishes the
interrupted operation: it completes an interrupted marked-image removal,
finishes a restore to its recorded destination, or completes a permanent
deletion. Interrupted duplicate removals show no **Retry** pill; return to
duplicate review to retry them there.
An empty result of maintenance is not evidence that all external copies have
been securely erased; normal file deletion can leave recoverable disk blocks.

---

## 13. Custom Tags and Derivatives

**Custom Tags** are enabled by default unless turned off in Settings for that
database. Open the drawer from Search, Browse, or Sets with the tag button or **Ctrl+T**. Add
your own labels, append or replace a custom description, reuse remembered labels,
and control which embedded keywords
are included in derivative copies. There are no vocabulary lookups or AI tag
suggestions. AI image search and AI-Scan are separate features.

In Settings, **Auto-Repair Tags for Derivatives** is enabled by default and can
be changed per database. It repairs a known malformed JPEG XMP header before
writing derivative metadata. **Write Description to EXIF XPComment** is also
enabled by default; turn it off to write the final derivative description only
to XMP.

### Sidecars and search

The first tagging change for `photo.jpg` creates `photo.jpg.sidecar.json` beside
the image. Sidecars are deterministic UTF-8 JSON and the authoritative store for
custom tags, descriptions, and derivative exclusions. They are plain text: SQLCipher database
encryption does **not** encrypt them, so they inherit the source folder's
permissions and backup policy. Tagging never changes the original image's bytes
or timestamp.

Custom labels are copied into the encrypted database's reusable tag catalog and
FTS5 cache. Custom descriptions are also cached and searchable using the normal
EXIF query box and syntax. Folder scans and
**Refresh Tags** synchronize new, changed, and deleted sidecars without
re-extracting EXIF. Malformed sidecars are reported and left untouched.

When importing older sidecars, DonkeyLens can clear obsolete controlled-vocabulary
tags, such as Wikidata entries. Custom tags, embedded-metadata exclusions,
unknown sidecar fields, and original images are preserved.

Move or rename a sidecar together with its image. DonkeyLens does not infer an
external rename. Removing an image or indexed folder clears only database
cache rows; it does not delete a sidecar. Deleting a sidecar removes its custom
tags and custom description from FTS after the next synchronization.

### Tagging drawer

From the **Search**, **Browse**, or **Sets** tab, click the tag button at the upper
right or press **Ctrl+T**. In Sets, select an image in the member list first, or
double-click a member to select it and open tagging. This does not change the
focused Search image. The non-modal drawer has two independently scrollable
columns: **Existing image tags** followed by **Custom tags** on the left;
**Existing embedded description** followed by **Custom description** on the right.
**Final derivative tags** and **Final derivative description** remain visible
side by side at the bottom, below both scrollable columns.
When the Search or Browse image list has focus, arrow keys continue to select
images and update the preview, metadata, and tagging panel while it is open.

![Tagging drawer showing custom tags and derivative previews](screenshots/12_tagging_drawer.png)

*Photo: [Wild Red Deer Switzerland](https://commons.wikimedia.org/wiki/File:014_Wild_Red_Deer_Switzerland_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

It contains these controls:

- **Existing image keywords** lists keywords already embedded in the original
  image's XMP or IPTC metadata. Select individual tags to exclude them from
  derivatives, or select **Ignore all existing tags**. These choices are saved
  in the image sidecar. They never change the source image.
- **Custom tags** accepts a new label with **Enter** or **Add**. Previously used
  labels are remembered for the current database and appear as suggestions;
  click one to reuse the same spelling. Removing a custom tag from an image
  does not remove it from the remembered list. Custom tags do not require AI.
- **Tags on current image** lists custom tags assigned to the focused image. Use
  the remove button to remove a tag from that image; the remembered suggestion
  remains available.
- **Existing embedded description** groups the original description and its
  **Ignore embedded description** switch. **Custom description** is a separate
  section below **Custom tags**, with one editor showing text saved in the
  sidecar and a **Save** button. Embedded text includes EXIF
  ImageDescription (including `IFD0:ImageDescription`), IPTC captions, XMP
  descriptions and language variants, and supported PNG/QuickTime descriptions.
  Carriage-return line breaks are displayed as separate lines. The
  **Ignore embedded description** switch strikes out embedded text as a preview
  of its exclusion from exported copies; it remains visible for inspection.
  An empty custom editor means that no sidecar description was saved.
  Long embedded descriptions and custom descriptions have their
  own vertical scrollbars so the entire text stays accessible.
  The custom description is edited using a multiline
  draft. **Save** replaces the entire custom description; saving empty text
  clears it. **Enter** saves, while **Shift+Enter** inserts a newline.
  Text is never saved automatically on focus loss. The MCP interface retains
  explicit append and replace modes.
  Unsaved drafts are protected when the selected image changes; an external or
  MCP update does not silently overwrite a draft. Custom descriptions are
  separate from embedded EXIF/IPTC/XMP descriptions, which remain untouched.
- **Ignore embedded description** saves an independent sidecar flag. When
  enabled, exported copies have their embedded XMP/IPTC/EXIF, PNG, and QuickTime
  description fields removed and verified, even if no custom description is
  supplied. Originals and source metadata search stay unchanged. Custom text and
  unsaved description drafts are not cleared. Disable the switch to retain
  embedded descriptions in subsequent exports. Copy Tags does not copy this
  flag. If removal fails, the exporter reports an error and does not finalize
  that copy.
- **Final derivative keywords** previews the deduplicated custom tags and
  included embedded keywords that a derivative will receive.
  MCP clients can control these exclusions with
  `set_image_embedded_tag_excluded(image_id, path, tag, excluded)` for one keyword
  or `set_image_all_embedded_tags_excluded(image_id, path, excluded)` for all
  embedded keywords. Use `excluded=False` to restore inclusion. Individual
  exclusions remain saved when ignore-all is toggled; restoring one keyword
  does not override ignore-all. Both settings are returned in MCP image reads
  and set-image listings. Originals and custom tags remain untouched.
- **Final derivative description**, at the bottom beside the keyword preview,
  shows the included embedded description followed by the saved custom
  description, separated by one blank line. Ignoring the embedded description
  leaves only custom text; with neither, the preview shows an empty-state
  message. Unsaved drafts are not included. The preview is scrollable.
  When custom text is present, export clears old embedded description fields
  and writes/verifies the combined text in XMP-dc Description on the copy.
  With no custom text, embedded descriptions are retained unchanged unless
  ignored. Original files are never modified.
### Copy panel

Click the **multiple-tags icon** beside the tagging icon in Search, Browse, or
Sets to open **Copy tags and descriptions**. This separate non-modal panel
replaces the tagging drawer while open; the original tagging drawer remains
editable when reopened.

The copy panel shows the selected source's **Custom tags** and saved **Custom
description** as read-only previews on the left, with copy controls on the
right. **Final derivative tags** and **Final derivative description** remain
read-only at the bottom. Unsaved description drafts are neither displayed as
saved text nor copied. These previews follow the selected image. To edit the
source, switch back to the normal tagging drawer.

![Copy tags and descriptions panel](screenshots/13_copy_tags_and_descriptions.png)

*Photo: [Wild Red Deer Switzerland](https://commons.wikimedia.org/wiki/File:014_Wild_Red_Deer_Switzerland_Photo_by_Giles_Laurent.jpg), © [Giles Laurent](https://gileslaurent.com), License [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Scaled/cropped in the UI; screenshot composite licensed CC BY-SA 4.0.*

- **Copy Tags** copies custom tags and embedded-keyword exclusions to **Marked
  images**, **Current search results** (including unloaded pages), or **Current
  folder** while browsing. Individual exclusions transfer only when the same
  embedded keyword exists on the target. **Add** merges tags and exclusions;
  **Replace** substitutes the target's custom tags and exclusion settings and
  requires confirmation. The focused source image is always excluded.
  Progress and cancellation are available while the copy runs.
  On Sets, the default targets are the current set and its marked members.
  Every named set is also available as a destination from Search, Browse, or
  Sets. Choosing another set copies only to that destination's members,
  regardless of current Search filters. The focused source image is excluded
  even if it belongs to the destination set.
  Copy Tags does not copy custom descriptions.
- **Copy Description**, below Copy Tags in the copy panel, copies the saved custom description
  using the same target choices. **Add** appends it as a new paragraph, separated
  by one blank line; it is disabled when the source description is empty.
  **Replace** overwrites each target's custom description, or clears it when
  the source is empty. Replacement and clearing require confirmation.
  Embedded descriptions, ignore settings, tags, and unsaved drafts are not
  copied. The source image is excluded. Progress, cancellation, and per-image
  error reporting work like Copy Tags; completed writes remain if canceled.

Derivative generation starts from the **Action** menu. The final derivative
sections at the bottom are read-only previews.

### Marks and bulk scopes

Custom-tag add and remove edit only the focused image. The copy panel's **Copy
Tags** action can use the persistent marked set as a bulk target, while marks
also remain available as a derivative scope. Press
**Space** to toggle the focused image's mark, then choose **Marked images** in
Copy Tags or use **Action → Generate Tagged Derivatives for Marked Images…**.

### Derivative export flavours

Use **Action → Generate Tagged Derivatives for Current Results…** to process
the complete current result set, including pages not yet loaded into the view,
or **Action → Generate Tagged Derivatives for Marked Images…** to process the
marked set. The dialog lets you choose an output directory, preserve source
subfolders, and select one or more configured flavours. Its default selections
come from the **Derivative Export** tab. **Select Default**, **Select All**, and
**Select None** affect only the current dialog. Per-flavour metadata overrides
are also temporary and reset to the saved flavour value when the dialog is
opened again. The chosen output root must be outside every indexed source root.

![Derivative export dialog showing the output directory, selected flavours, metadata modes, and filename preview](screenshots/16_derivative_export_dialog.png)

The preview shows the names and settings that will be used before export begins.

Flavour presets are stored with the active database settings. Each preset has
its own format, filename suffix, resize limit, encoder options, metadata mode,
and default-selection flag. The initial suggestions are Original (as is), Web
JPEG, Web PNG, Full Resolution PNG, Thumbnail PNG, and Archive TIFF. Multiple
flavours may use the same output format.

![Derivative Export settings with Web JPEG selected and its suffix, format, and resize options visible](screenshots/15_derivative_export_settings.png)

The selected Web JPEG preset uses the `_web-jpeg` suffix, JPEG format, a 2,048-pixel longest-edge limit, and no upscaling.

**Original (as is)** copies the source bytes without re-encoding or metadata
writes, keeps the original extension, and may add a destination filename
suffix. Converted flavours support JPEG quality, PNG compression, TIFF None,
LZW or ZIP compression, and aspect-preserving size limits without upscaling by
default. A video converted to an image produces one representative frame; the
Original flavour copies the complete video unchanged.

Each converted flavour uses one of three metadata modes:

- **None** strips removable metadata, including embedded profiles and DPI.
  Required format/container fields remain.
- **Original** preserves compatible source metadata and does not add DonkeyLens
  tags or descriptions.
- **Custom** applies the existing embedded keyword and description merge,
  custom tags, and per-image exclusions.

The exporter:

- preserves relative source folders when that option is selected;
- adds collision-safe top-level labels when marks span multiple indexed roots;
- skips existing destination files without overwriting and reports failures per
  source and flavour;
- stages outputs before finalization and leaves source files unchanged;
- uses ImageMagick for converted images and FFmpeg for video-frame extraction;
- uses the Original flavour for byte-for-byte copies, bypassing the metadata
  writer;
- merges existing embedded keywords with custom tags,
  removes case-insensitive duplicates, and writes the result to **XMP Subject**
  and **IPTC Keywords** for Custom metadata outputs;
- reads the copied file immediately before writing so non-excluded keywords
  changed since the last index scan are preserved, then verifies both fields
  with ExifTool;
- writes the final derivative description to **XMP Description** and, when the
  setting is enabled, **EXIF XPComment**, and also writes it to **IPTC Caption**;
- preserves the full caption in IPTC even when it exceeds the 2,000-byte IPTC-IIM
  limit; such over-limit IPTC values may not be supported by every metadata reader;
- combines distinct embedded XMP descriptions and IPTC captions into one source
  description, avoids duplicating identical values, and honors the per-image
  embedded-description exclusion;
- keeps the converted output if keyword or description metadata cannot be
  written or verified; those derivatives may have incomplete metadata, and
  details, including the source, flavour, and destination, are saved in a
  `derivative-export-errors*.json` report in the output root;
- reports file-copy, conversion, and finalization failures, and removes their
  incomplete temporary copies;
- never copies sidecars into the derivative tree.

Originals are explicitly forbidden as metadata-write targets. Some metadata
fields cannot be preserved across formats, and not every source can be decoded
by every installed encoder. Such limitations are reported per output. The
source remains unchanged.

### Lifecycle and reset

Disabling tagging hides the workbench but does not delete sidecars or custom
tags. Closing the app requests cancellation of running workers; completed
sidecar writes remain in place.

**Reset Database** clears indexed images, marks, indexed folders, and thumbnail
and preview caches. It deliberately does not traverse source folders to delete
adjacent sidecars. Re-add and scan folders to synchronize sidecars, and use
**AI Full Scan** to rebuild the AI index.

---

## 14. Settings

Click the **Settings** tab to configure application behaviour.

### Duplicates

These settings are saved for the current database and shared with the
**Duplicates** tab. Changing them does not rescan images or move files.

- **Default scope** — shows whether scans default to all folders, selected
  folders, all sets, or selected sets. Click **Configure default scope…** to
  open Duplicates, choose **Folders** or **Sets** and your selection, then click
  **Save scope as default**. Simply scanning a different selection does not
  replace the saved default. **All sets** means images belonging to any set,
  not every indexed image.
- **Exact copies**, **Likely versions**, and **Visual matches (local AI)** —
  choose one or more detection methods. Exact and Likely are enabled by
  default; Visual is off. Visual needs stored local AI image vectors.
- The precision dropdown beside **Likely versions** controls perceptual-image
  matching: **Super Strict** allows a maximum hash distance of **1**,
  **Strict** **4**, **Balanced** **8** (the default), and **Broad** **12**.
  Lower values are stricter. This is separate from the Visual similarity cutoff.
- The Visual precision dropdown sets the minimum AI similarity, from
  **Nearly identical (0.9999)** to **Loose match (0.70)**. The default is
  **Close match (0.90)**. A higher number is stricter; it is not a probability.
- **Nearest-neighbor candidates** — the number of distinct candidate images
  considered per image before applying the Visual cutoff: **1–1,000**,
  default **5**. Larger values can find more matches in large groups; they
  do not limit group size. This control is enabled when Visual is selected.
- **Preferred exact keeper folder:** — suggests a reference from that folder
  for exact copies. **None** leaves the usual reference selection in place.
  This preference does not automatically select any file for removal.

See [Finding Duplicates](#11-finding-duplicates) for detection requirements and
the review and confirmation steps.

### Recycle Bin

**Retention for future removals:** is shared by duplicate removals and
**Move Marked Images to Recycle Bin** in this database. Choose **7 days**,
**30 days** (the default), **90 days**, or **Until emptied manually**.
Changes are saved immediately; existing bin entries keep their expiry dates.
Other databases are unaffected, and an existing retention choice is preserved
when upgrading.

This section also shows the bin's total item count. **Open Recycle Bin** opens
its contents; **Check stored size** calculates the logical size of held files.

![Duplicates settings with Super Strict precision and shared Recycle Bin retention](screenshots/18_duplicates_settings.png)
*Photos: © [Giles Laurent](https://gileslaurent.com), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)*

### Custom Tagging

The custom-tagging switch enables or disables the tagging drawer for this
database. It does not affect AI image search or AI-Scan. Previously used custom
labels remain available as suggestions while tagging is enabled.

### Rebuilding an older AI index

Vec1 is the sole AI backend; old FAISS vectors are not migrated. Your originals
and indexed metadata remain in place. Old FAISS files are left untouched and
are no longer maintained or rekeyed, including after a password change.

1. Back up the metadata database and its associated data and key files together.
   Ensure your original images are available.
2. Enable **AI Features** in **Settings**, then open **Indexed Folders** and
   select **Expert** mode.
3. Run **AI Full Scan** for every indexed folder to rebuild its AI vectors from
   the originals. Until the scans finish, AI search will not have vectors for
   all your images.

There is no backend switching or rollback. Older app versions cannot read the
new Vec1 changes. The database does not encrypt original photos or videos, or
files you export; secure those separately if needed.

### MCP Interface

The optional MCP server runs inside the desktop application and is disabled by
default. In **Settings → MCP Interface**, enable **Enable MCP server for this
database**. The default host is `127.0.0.1` and the default port is `8765`. When
the server is running, copy the displayed endpoint into an MCP client configured
for Streamable HTTP. The default endpoint is `http://127.0.0.1:8765/mcp`.

Keep the loopback host unless you intentionally need access from another device.
Changing the host may expose the interface to other machines that can reach the
computer; the MCP endpoint does not have a separate login. The server operates
on the currently open, unlocked database and stops with the desktop app. MCP
write tools also require **Custom Tags** to be enabled.

MCP clients can inspect the selected image, list sets, read paginated set
members, and apply custom tags or descriptions to indexed images. They can also
set embedded-keyword and description exclusions for derivative exports. MCP
does not create, rename, delete, or change set membership. Batch updates use
image IDs and paths from the active database and report per-image outcomes.

#### Read the current selection or a set

`get_selected_image` returns the image selected in the tagging drawer, including
its image ID, path, custom tags, custom description, metadata, and an available
JPEG preview. In Search or Browse it follows that tab's selection. In Sets, a
set member must be selected; it does not fall back to an unrelated Search or
Browse selection. Set `include_preview=False` to omit the inline preview.

Use `list_image_sets` to get set IDs, names, member counts, and saved-filter
availability. Then read a set in pages:

```python
list_image_sets()
get_image_set_images(set_id=1, include_previews=True)
```

Each page includes image IDs and paths, metadata, custom tags, descriptions,
and preview resource URIs. Inline previews default to 5 images and are limited
to 5. Without inline previews, pages default to 25 and can contain up to 50
images. Pass `next_offset` as `offset` to fetch the next page; stop when it is
`null`.

#### Update tags and descriptions

`add_custom_tags` adds tags to the image selected in the tagging drawer. It
does not update every member of an active set. For explicit targets, use
`set_custom_tags_batch` with `image_id`, `path`, `tags`, and optional `mode`
(`append` by default, or `replace`):

```python
set_custom_tags_batch(updates=[
  {"image_id": 42, "path": "/photos/alpine-lake.jpg",
   "tags": ["alpine lake", "summer"], "mode": "append"},
])
```

Tag batches accept up to 100 images. Each result reports success or error and,
on success, the resulting custom tags. Use matching image IDs and paths from
`get_selected_image` or `get_image_set_images`; both must identify the same
image in the active, unlocked database. Successful tag updates are recorded at
INFO level with the image ID, path, mode, and requested and resulting tags.

Use `set_image_description` to append or replace one image's custom description.
The mode is required; append adds a paragraph separated by a blank line, while
replace substitutes the full description. An empty append is rejected and an
empty replacement clears the custom description. For example:

```python
set_image_description(
  image_id=42,
  path="/photos/alpine-lake.jpg",
  description="Photographed shortly before sunset.",
  mode="append",
)
```

`set_image_descriptions_batch` applies the same operations to up to 100 images.
Each update must include `image_id`, `path`, `description`, and explicit `mode`;
results report per-image success or error, the resulting description, and a
`changed` flag. Custom descriptions are stored in adjacent sidecars and the
search index. MCP writes never modify original image bytes or embedded metadata.

#### Control derivative exclusions

These tools change sidecar settings for exported copies only; source image
metadata and ordinary metadata search remain unchanged. Tag-exclusion tools
require a matching indexed image ID/path, an unlocked database, and **Custom
Tags** enabled. Individual embedded-keyword exclusions are case-insensitive
and remain saved when ignore-all is toggled. Restoring one keyword does not
override ignore-all; clear the all-keywords flag separately.

```python
set_image_embedded_tag_excluded(
  image_id=42, path="/photos/alpine-lake.jpg", tag="Family", excluded=True
)
set_image_all_embedded_tags_excluded(
  image_id=42, path="/photos/alpine-lake.jpg", excluded=True
)
set_image_description_excluded(
  image_id=42, path="/photos/alpine-lake.jpg", excluded=True
)
```

Set `excluded=False` to restore inclusion. Tag-exclusion results include
`excluded_embedded_tags`, `exclude_all_embedded_tags`, and `changed`; description
exclusion results include `exclude_embedded_description` and `changed`. These
settings are also returned by selected-image reads and set-image listings.
Ignoring an embedded description does not clear custom description text.

### Worker Threads

Controls the number of parallel threads used for indexing and thumbnail
generation. Higher values speed up processing on multi-core machines but use
more CPU and memory. The default is half the number of detected CPU threads.

### Preview Cache Size

Long-edge resolution used by the preview-cache builder. Larger values give
sharper detail when zooming but take more disk space and longer to render.
Choose a value (in pixels) from the dropdown — the change applies to
subsequently built previews; existing cached previews are unaffected until
you rebuild them via **Build Previews** on a folder row.

### libvips Allowed Extensions

Controls which file extensions may use the native libvips fallback for images
that are unusually large or cannot be decoded correctly by Pillow. The default
list covers JPEG, PNG, TIFF, WebP, and GIF. Add an extension such as `.bmp` only
when you need libvips support for that format; remove an extension to prevent
that format from reaching libvips. Normal Pillow decoding remains available.

Changes apply immediately and are stored per database. Operations that libvips
marks as untrusted remain blocked regardless of this list; adding an extension
does not weaken that mandatory protection.

### Indexing Blacklist

A list of file and folder name patterns to skip during indexing. Supports
wildcards: `*` matches any sequence of characters, `?` matches a single
character. Patterns are matched against individual file or folder names, not
full paths.

Examples: `@eaDir`, `*.tmp`, `Thumbs.db`

Changes to the blacklist take effect on the next rescan.

### JSON Export Formatting

Controls how the **Export Metadata as JSON…** action writes its output.

- **Pretty-print (indented) JSON** — off by default, which keeps the historical
  compact layout (the export is a JSON array with each record serialised on its
  own line). Turn it on to indent every record for easier human reading.
- **Indent style** — when pretty-printing is on, choose **Spaces** or **Tabs**.
- **Indent size** — when the style is **Spaces**, choose how many spaces make up
  one indentation level (2, 4, or 8).

Whatever the format, the file is always valid JSON that round-trips back to the
same records. The setting is stored per database and applies to the next export.

### Theme

Choose between **system** (follows OS dark/light mode), **light**, or **dark**.
The theme changes immediately.

### Language

Select the application display language from the dropdown. A restart is
required for that change to take full effect.

### ExifTool

Click **Check** to verify that ExifTool is installed and available on your
`PATH`. A colour-coded badge appears next to the button:

- **Green dot + "Found — ExifTool \<version\>"** — ExifTool was found and
  the version is shown.
- **Red dot + "Not found"** — ExifTool is missing. A download link
  ([exiftool.org](https://exiftool.org/)) and a restart hint are shown below
  the badge.

The badge is also populated automatically each time you unlock the database,
so you do not need to click **Check** after every launch.

### Change Password

Click **Change Password…** to re-encrypt the SQLCipher database under a new
password. The dialog asks for:

- **Current password** — must match the password the database is currently
  encrypted with.
- **New password** — your new passphrase. Cannot be empty and must differ
  from the current one.
- **Confirm new password** — must match the new password exactly.

Click **Change Password** to apply. A busy indicator and the message
**“Changing password… This may take a moment.”** are shown while DonkeyLens
re-encrypts every page of the database. Existing **thumbnails are preserved**
— DonkeyLens uses a wrapped-key model, so only the wrapping key (which
protects the thumbnail key) is re-encrypted under the new password; the
thumbnail cache on disk does not have to be rebuilt.

The Vec1 AI index is part of the database and is re-encrypted with it. Old
FAISS files are not updated or rekeyed. Historical backups and encrypted
legacy snapshots retain their old passwords.

Once the operation finishes successfully the dialog closes and a confirmation
appears. The new password is required the next time you unlock the database.

If the current password is wrong, an inline red error message
(“Current password is incorrect.”) is shown and the dialog stays open. The
**Change Password…** button is disabled while indexing is in progress and while
the database is locked. The operation is also rejected if thumbnail building is
running when you submit the dialog.
Password changes are also rejected while AI scanning, preview building, or
background search/database-reading workers are running.

> **There is no recovery if you forget the new password.** Make sure you
> remember it (or store it in a password manager) before clicking
> **Change Password**.

### Reset Database

At the bottom of the Settings tab, a divider separates the standard settings
from a destructive-action zone.

Click the ⚠️ **Reset Database…** button (red) to open a confirmation dialog.
Click **OK** to confirm. This permanently:

- Deletes all indexed images from the database
- Removes all indexed folder records
- Wipes the thumbnail and preview cache on disk

The database is vacuumed and checkpointed immediately, so the database file
shrinks to near-zero on disk straight away.

While the reset runs, the modal **bulk-op progress overlay** (see
[section 10](#10-marking-images--bulk-actions)) covers the window and steps
through each phase: *"Clearing preview cache…"* (cancelable, with a live
`X / Y` count), *"Deleting index rows…"*, and finally *"Vacuuming database…"*.
The vacuum phase cannot be interrupted — the overlay hides its **Cancel**
button and shows a *"This step cannot be canceled…"* notice until it finishes.

> **This action cannot be undone.** After a reset you will need to re-add your
> folders and run a full rescan to rebuild the index. Adjacent tagging sidecars
> are not deleted; rescanning synchronizes their custom tags again. Run
> **AI Full Scan** to rebuild AI vectors.

The **Reset Database…** button is disabled while indexing is in progress.

---

## 15. Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| `Enter` | Run search |
| `Ctrl+F` | Open / close find-in-metadata bar |
| `Escape` | Close the find-in-metadata bar |
| `F3` | Jump to next match in metadata |
| `Shift+F3` | Jump to previous match in metadata |
| `Ctrl+T` | Open / close the tagging drawer in Search, Browse, or Sets |
| `Space` | Toggle the mark on the focused Search or Browse image |
| `↓` | Select the next result (Search tab) / next image (Browse tab) |
| `↑` | Select the previous result (Search tab) / previous image (Browse tab) |
| `Page Down` | Jump one page forward in results (Search tab) / Browse image list |
| `Page Up` | Jump one page backward in results (Search tab) / Browse image list |
| `Ctrl+Q` | Exit the application (File → Exit) |

---

## 16. FAQ

**Q: Why does the status bar say "Indexing…" even after I switch tabs?**  
A: The indexer runs in the background across all tabs. The pulsing blue dot in
the status bar lets you know it is still working. You can continue searching
and browsing while indexing proceeds.

**Q: I closed the app mid-scan. Will I lose my progress?**  
A: No. DonkeyLens saves the queue state when it closes. Next time you unlock the
database, any interrupted scans are automatically resumed.

**Q: The search finds nothing even though I can see files in the folder.**  
A: The files must be indexed first. Go to the **Indexed Folders** tab, add the
folder, and click **Scan**.

**Q: Does DonkeyLens modify my image files?**

A: Tagging, indexing, and derivative generation never modify originals.
**Move Marked Images to Recycle Bin** is an explicit removal action that
stages selected originals and sidecars, removes the originals after verification,
and keeps recoverable copies in the Recycle Bin. **Empty Recycle Bin**
permanently deletes held copies after confirmation.

**Q: Is the Recycle Bin protected by my database password?**

A: Yes. The entry and checksum metadata live in the SQLCipher database, and
held image and sidecar files are encrypted with a key stored in that database,
so they cannot be read without unlocking it. The Recycle Bin is still not a
backup.

**Q: Are duplicate and marked-image removals backed up automatically?**

A: No. The Recycle Bin is recovery storage, not a backup. Back up the database
and Recycle Bin storage separately, and keep an independent backup of original
media. A timed retention period can purge entries automatically only while the
app is running and the affected folders/storage are available.

**Q: What image formats are supported?**  
A: JPEG, PNG, TIFF, HEIC, BMP, GIF, and RAW formats: CR2, CR3, NEF, ARW, DNG,
ORF, RW2, PEF, RAF, RWL, SRW (and any other format that ExifTool can read).
Video files are also indexed: MP4, MOV, AVI, MKV, WMV, M4V, MTS, M2TS, 3GP,
WebM, FLV. Thumbnails and previews for video files are extracted via PyAV
(FFmpeg) — the embedded thumbnail is used when available, otherwise a frame
at 1/3 of the duration. Rotation is applied so portrait phone clips render
upright.

**Q: Where is the database stored?**  
A: By default at `~/.donkeylens/data/index/index.db` on all platforms.

**Q: How do I change the database password?**  
A: Open the **Settings** tab and click **Change Password…**. Enter your
current password and a new one — DonkeyLens will re-encrypt the database in
place. Thumbnails are preserved (no re-indexing required). See
[Change Password](#change-password) for details.

**Q: Thumbnails are not showing / are slow to appear.**  
A: Thumbnails are generated in a background thread after indexing. Depending
on the number of images it may take a few minutes for all thumbnails to be
built and cached. They persist across sessions so subsequent launches are fast.

---

## Image Credits

Screenshot composites in this manual and the project README use sample photographs by
**[Giles Laurent](https://commons.wikimedia.org/wiki/User:Giles_Laurent)**,
published on Wikimedia Commons under the
[Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/) license.

Mandatory attribution: © Giles Laurent, gileslaurent.com, License CC BY-SA

The photographs are scaled and/or cropped inside the DonkeyLens interface.
Those screenshot composites are distributed under CC BY-SA 4.0. Exact
screenshot-to-source mappings and direct Wikimedia links are maintained in
[the sample-data attribution manifest](../tests/sample-data/ATTRIBUTION.md).

The GPS location bar screenshot uses a photograph by
**1904.CC** (Manuel Schmalstieg),
published on [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Xenakis_UPIC_system_computer_unit_2.jpg)
under the [Creative Commons CC0 1.0 Universal Public Domain Dedication](https://creativecommons.org/publicdomain/zero/1.0/).

Attribution (voluntary): 1904.CC (Manuel Schmalstieg), CC0, via Wikimedia Commons

The adjacent [screenshot licensing notice](screenshots/README.md) identifies
which PNG files contain third-party photographs and which contain only project UI.
