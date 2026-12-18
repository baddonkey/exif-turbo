from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
from pathlib import Path

from PIL import Image as _PILImage

# Raise the decompression bomb limit 10× above Pillow's default (89 MP → 894 MP).
# Large panoramas and high-resolution TIFFs legitimately exceed the default.
_PILImage.MAX_IMAGE_PIXELS = 894_784_850

from PySide6.QtCore import QUrl, Qt, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication, QIcon, QImageReader
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWebEngineQuick import QtWebEngineQuick
from shiboken6 import Shiboken

from .. import __version__
from ..config import db_path_for_name, default_db_path, settings_path, thumb_cache_dir
from .gettext_translator import GettextTranslator
from .models.checked_filter_proxy_model import CheckedFilterProxyModel
from .models.exif_list_model import ExifListModel
from .models.folder_list_model import FolderListModel
from .models.search_list_model import SearchListModel
from .models.settings_model import SettingsModel
from .providers.preview_image_provider import PreviewImageProvider
from .providers.raw_image_provider import RawImageProvider
from .providers.recycle_bin_image_provider import RecycleBinImageProvider
from .providers.thumb_image_provider import ThumbnailImageProvider
from .view_models.app_controller import AppController


_qt_log = logging.getLogger("qt")

_IGNORED_QT_INFO_MESSAGES = {
    "libpng warning: iCCP: profile 'ICC Profile': 'CMYK': "
    "invalid ICC profile color space",
}

_QT_MSG_LEVEL = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _qt_message_handler(msg_type: QtMsgType, _context: object, message: str) -> None:
    if message in _IGNORED_QT_INFO_MESSAGES:
        _qt_log.debug(message)
        return
    _qt_log.log(_QT_MSG_LEVEL.get(msg_type, logging.WARNING), message)


def _configure_third_party_logging() -> None:
    # libvips logs ~20 INFO lines per thumbnailed image, drowning useful output.
    logging.getLogger("pyvips").setLevel(logging.WARNING)


def _ensure_pyside6_dll_search_path() -> None:
    # On Windows, Qt plugins (e.g. imageformats/qsvg.dll, iconengines/qsvgicon.dll) are loaded
    # from subfolders, but depend on Qt6*.dll living in the PySide6 package directory. If that
    # directory isn't in the DLL search path, SVG support appears "installed" but silently fails.
    if os.name != "nt":
        return
    try:
        import PySide6

        pyside_dir = Path(PySide6.__file__).resolve().parent
        os.add_dll_directory(str(pyside_dir))
    except Exception:
        # Best-effort; if this fails, icon loading may still fall back to default behavior.
        pass


def _acquire_single_instance_lock(db_path: Path) -> QLocalServer:
    """Claim a per-database single-instance lock via QLocalServer.

    Uses the connect-first pattern: probe for an existing server with
    QLocalSocket before starting our own.  This is reliable on Windows where
    QLocalServer.listen() can silently succeed for multiple processes on the
    same named pipe, making the old listen()-failure guard ineffective.

    Returns the server object (must be kept alive for the process lifetime).
    Exits with code 1 if another instance is already running for the same db.
    """
    import hashlib

    slug = hashlib.sha1(str(db_path.resolve()).encode()).hexdigest()[:12]
    lock_name = f"donkeylens-{slug}"

    # Probe: try to reach an already-running instance.
    probe = QLocalSocket()
    probe.connectToServer(lock_name)
    if probe.waitForConnected(500):
        probe.abort()
        print(
            f"donkeylens: another instance is already running for "
            f"database '{db_path.stem}'. Close it before opening a second window.",
            file=sys.stderr,
        )
        sys.exit(1)
    probe.abort()

    # No live instance found — become the server.
    # removeServer() cleans up a stale Unix socket file left by a prior crash;
    # it is a documented no-op on Windows.
    QLocalServer.removeServer(lock_name)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(lock_name):
        print(
            f"donkeylens: failed to acquire instance lock for '{db_path.stem}'.",
            file=sys.stderr,
        )
        sys.exit(1)

    return server


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DonkeyLens UI")
    parser.add_argument(
        "--version",
        action="version",
        version=f"donkeylens {__version__}",
    )
    parser.add_argument(
        "--release-smoke-test",
        type=Path,
        metavar="REPORT",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="NAME",
        help=(
            "Database name, e.g. 'work' or 'holidays'. "
            "The database is always stored in ~/.donkeylens/data/<NAME>/<NAME>.db. "
            f"Default: index (i.e. {default_db_path()})"
        ),
    )
    return parser.parse_args()


_SUPPORTED_MENU_LANGS = ("en", "de", "fr", "it", "rm")


def _force_macos_menu_language() -> None:
    """Pin AppKit's native menu language to one of our supported languages.

    On macOS the standard application-menu items (Quit, Hide, Services, …) are
    drawn by AppKit, not Qt, and AppKit picks their language from the user's
    AppleLanguages preference list — filtered by what the .app bundle claims
    to support. When that filter is unreliable (e.g. multi-language systems),
    AppKit can fall through to its own bundled languages and end up showing
    the menu in, for example, Portuguese.

    NSUserDefaults respects ``-AppleLanguages '(<code>)'`` on the command
    line, so injecting it into ``sys.argv`` *before* QGuiApplication starts
    forces AppKit to use the requested language for this process only,
    without touching global user preferences.
    """
    if sys.platform != "darwin":
        return
    # Don't override if already supplied (e.g. user is debugging).
    if any(a == "-AppleLanguages" for a in sys.argv):
        return

    try:
        from donkeylens.i18n import _get as _get_translator  # local import

        lang = _get_translator().current_language()
    except Exception as exc:
        sys.stderr.write(f"[menu-lang] translator lookup failed: {exc!r}\n")
        lang = "en"
    if lang not in _SUPPORTED_MENU_LANGS:
        sys.stderr.write(f"[menu-lang] unsupported lang {lang!r}, falling back to en\n")
        lang = "en"

    sys.argv.extend(["-AppleLanguages", f"({lang})"])
    sys.stderr.write(f"[menu-lang] forced AppKit menu language to {lang!r}; argv={sys.argv!r}\n")
    sys.stderr.flush()


def main() -> None:
    args = parse_args()
    if args.release_smoke_test is not None:
        from ..utils.release_smoke import run_release_smoke_test

        run_release_smoke_test(args.release_smoke_test)
        return
    logging.basicConfig(level=logging.INFO)
    _configure_third_party_logging()
    qInstallMessageHandler(_qt_message_handler)
    _ensure_pyside6_dll_search_path()
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("donkeylens")
        except Exception:
            pass
    try:
        QImageReader.setAllocationLimit(1024)
    except Exception:
        pass

    QQuickStyle.setStyle("Material")
    QtWebEngineQuick.initialize()  # must be called before QGuiApplication
    _force_macos_menu_language()  # must be called before QGuiApplication
    app = QGuiApplication(sys.argv)
    app.setApplicationName("DonkeyLens")
    icon_path = Path(__file__).resolve().parent.parent / "assets" / "logo.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    # Install gettext-backed translator so QML qsTr() resolves via gettext.
    translator = GettextTranslator(app)
    app.installTranslator(translator)

    splash_engine = QQmlApplicationEngine()
    splash_path = Path(__file__).resolve().parent / "qml" / "StartupSplash.qml"
    splash_engine.load(QUrl.fromLocalFile(str(splash_path)))
    splash_window = (
        splash_engine.rootObjects()[0] if splash_engine.rootObjects() else None
    )
    app.processEvents()

    db_path = db_path_for_name(args.db) if args.db else default_db_path()
    _instance_lock = _acquire_single_instance_lock(db_path)  # kept alive until app exits
    settings = SettingsModel(settings_path(db_path))
    _cache_dir = thumb_cache_dir(db_path)
    search_model = SearchListModel(cache_dir=_cache_dir)
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    thumb_provider = ThumbnailImageProvider()
    preview_provider = PreviewImageProvider()
    controller = AppController(db_path, search_model, exif_model, folder_model, settings, cache_dir=_cache_dir, thumb_provider=thumb_provider, preview_provider=preview_provider)
    filter_proxy = CheckedFilterProxyModel()
    filter_proxy.setSourceModel(search_model)
    controller.set_filter_proxy(filter_proxy)
    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", preview_provider)
    engine.addImageProvider("raw", RawImageProvider())
    engine.addImageProvider("thumb", thumb_provider)
    engine.addImageProvider(
        "recyclebin", RecycleBinImageProvider(controller.recycle_bin_controller.stored_preview)
    )
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("filteredSearchModel", filter_proxy)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings)

    # Third-party licenses — bundled beside assets in frozen builds,
    # or read from the project root in dev mode.
    # Converted to HTML so Qt renders it with proper link colours instead of
    # baking the system-palette navy into QTextCharFormat at markdown-parse time.
    assets_dir = Path(__file__).resolve().parent.parent / "assets"
    _licenses_candidates = [
        assets_dir / "THIRD-PARTY-LICENSES.md",
        Path(__file__).resolve().parents[3] / "THIRD-PARTY-LICENSES.md",
    ]
    _licenses_text = ""
    for _p in _licenses_candidates:
        if _p.exists():
            _licenses_text = _p.read_text(encoding="utf-8")
            break

    _licenses_html = ""  # will be set below
    try:
        import re as _re

        import markdown as _md_lib

        # Rewrite relative markdown links (e.g. "tests/sample-data/ATTRIBUTION.md")
        # to absolute GitHub URLs so they open in the user's browser instead of
        # the WebEngineView trying to navigate in-place and blanking the panel.
        _repo_base = "https://github.com/baddonkey/donkeylens/blob/main/"
        _licenses_text = _re.sub(
            r"\]\((?!https?://|mailto:|#)([^)]+)\)",
            lambda m: f"]({_repo_base}{m.group(1).lstrip('/')})",
            _licenses_text,
        )

        _body = _md_lib.markdown(_licenses_text, extensions=["tables"])
        # Auto-link bare URLs that ended up as plain text inside <td> cells.
        _body = _re.sub(
            r'(?<=>)(https?://[^\s<"]+)(?=\s*</td>)',
            r'<a href="\1">\1</a>',
            _body,
        )
        _licenses_html = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<style>"
            "body{font-family:sans-serif;font-size:13px;color:TEXTCOLOR;background:BGCOLOR;margin:12px 16px;}"
            "h1,h2,h3{color:TEXTCOLOR;}"
            "a{color:LINKCOLOR;}"
            "table{border-collapse:collapse;width:100%;}"
            "th,td{border:1px solid BORDERCOLOR;padding:4px 8px;text-align:left;}"
            "th{background:HEADERBG;}"
            "code{background:CODEBG;padding:1px 4px;border-radius:3px;font-size:12px;}"
            "</style></head><body>"
            + _body
            + "</body></html>"
        )
    except Exception:
        _licenses_html = "<pre>" + _licenses_text + "</pre>"

    ctx.setContextProperty("thirdPartyLicensesHtml", _licenses_html)

    # User manual PDF — bundled beside assets in frozen builds,
    # or looked up in docs/ in dev mode.
    _manual_candidates = [
        assets_dir / "user-manual.pdf",
        Path(__file__).resolve().parents[3] / "docs" / "user-manual.pdf",
    ]
    _manual_url = ""
    for _p in _manual_candidates:
        if _p.exists():
            _manual_url = QUrl.fromLocalFile(str(_p)).toString()
            break
    ctx.setContextProperty("userManualUrl", _manual_url)

    qml_path = Path(__file__).resolve().parent / "qml" / "Main.qml"
    engine.load(QUrl.fromLocalFile(str(qml_path)))

    if not engine.rootObjects():
        sys.exit(1)

    # Qt's QQuickFlickable does not guarantee exactly one row per mouse-wheel
    # notch on any platform.  Install event filters that intercept wheel events
    # over the result lists and apply consistent row-by-row scrolling instead.
    from .scroll_fix import ListScrollFix

    _window = engine.rootObjects()[0]
    if splash_window is not None:
        def _close_startup_splash() -> None:
            _window.frameSwapped.disconnect(_close_startup_splash)
            splash_window.close()

        _window.frameSwapped.connect(
            _close_startup_splash, Qt.ConnectionType.QueuedConnection
        )
    _results_fix = ListScrollFix(_window, "resultsList")
    _window.installEventFilter(_results_fix)

    _browse_fix = ListScrollFix(
        _window,
        "browseImageList",
        on_wheel_down_at_bottom=controller.loadMore,
    )
    _window.installEventFilter(_browse_fix)
    # foldersList rows are 76 px (see FoldersPanel.qml delegate)
    _folders_fix = ListScrollFix(_window, "foldersList", row_height=76)
    _window.installEventFilter(_folders_fix)

    # Re-evaluate all qsTr() bindings in live QML objects when language changes.
    # remove+install sends QEvent::LanguageChange which causes the QML engine
    # to re-query all translators; retranslate() then re-evaluates all bindings.
    def _on_retranslate() -> None:
        app.removeTranslator(translator)
        app.installTranslator(translator)
        engine.retranslate()

    settings.retranslateRequested.connect(_on_retranslate)

    exit_code = app.exec()
    # Destroy the QML scene while the Python-owned controllers it binds to are
    # still alive; otherwise interpreter teardown may free them first and every
    # binding to them re-evaluates against null.
    Shiboken.delete(engine)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
