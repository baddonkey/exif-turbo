from __future__ import annotations

from dataclasses import replace
import ctypes
import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from ..config import RECYCLE_BIN_MARKER, recycle_bin_dir
from ..data.recycle_bin_repository import RecycleBinEntry, RecycleBinRepository
from ..i18n import _
from ..models.image_sidecar import ImageSidecar
from ..tagging.sidecar_repository import FilesystemSidecarRepository
from ..utils.media_cipher import MediaCipher
from ..utils.media_mutation_lock import MediaMutationLock
from ..utils.media_path_lock import MediaPathLock
from .exact_duplicates import FileIdentity

_CHUNK_SIZE = 1024 * 1024


def _can_rename_instead_of_link(exc: OSError) -> bool:
    return (
        exc.errno in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EMLINK, errno.EPERM, errno.EACCES)
        or getattr(exc, "winerror", None) in (1, 50, 1142)
    )


def _rename_no_replace(source: Path, destination: Path) -> None:
    if os.name == "nt":
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        function = getattr(libc, "renameat2", None)
        arguments = (ctypes.c_int(-100), ctypes.c_char_p(os.fsencode(source)),
                     ctypes.c_int(-100), ctypes.c_char_p(os.fsencode(destination)),
                     ctypes.c_uint(1))
    elif sys.platform == "darwin":
        function = getattr(libc, "renamex_np", None)
        arguments = (ctypes.c_char_p(os.fsencode(source)),
                     ctypes.c_char_p(os.fsencode(destination)), ctypes.c_uint(4))
    else:
        function = None
        arguments = ()
    if function is None:
        raise OSError(errno.ENOSYS, _("Atomic no-overwrite rename is unavailable"), str(destination))
    if function(*arguments) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


class RecycleBinStorage:
    """Stage verified encrypted copies and remove originals only after verification.

    Stored media and sidecars are encrypted with a key held in the SQLCipher
    database, so they are protected by the database password.  Checksums are
    always computed over plaintext; legacy plaintext copies remain readable.
    """

    def __init__(self, repository: RecycleBinRepository, db_path: Path) -> None:
        self._repository = repository
        self._db_path = db_path
        self._root = recycle_bin_dir(db_path)
        self._cipher = MediaCipher(repository.media_key())

    @property
    def cipher(self) -> MediaCipher:
        return self._cipher

    def read_stored(self, path: Path) -> bytes:
        """Return the plaintext of a stored Recycle Bin file."""
        return self._cipher.read_bytes(path)

    def image_path(self, entry: RecycleBinEntry) -> Path:
        return self._entry_dir(entry) / ("image" + Path(entry.original_path).suffix)

    def sidecar_path(self, entry: RecycleBinEntry) -> Path:
        return self._entry_dir(entry) / "sidecar.json"

    def _entry_dir(self, entry: RecycleBinEntry) -> Path:
        if len(entry.id) != 32 or any(char not in "0123456789abcdef" for char in entry.id):
            raise ValueError(_("Invalid Recycle Bin entry ID"))
        return self._root / entry.id

    def held_bytes(self) -> int:
        """Return logical sizes of all tracked files currently held in the bin."""
        with MediaMutationLock(self._db_path):
            entries = self._repository.list_entries()
            try:
                root_info = self._root.lstat()
            except FileNotFoundError:
                if any(entry.state in ("prepared", "binned", "restoring") for entry in entries):
                    raise FileNotFoundError(_("Recycle Bin storage is unavailable"))
                return 0
            if not stat.S_ISDIR(root_info.st_mode):
                raise ValueError(_("Recycle Bin root is not a directory"))
            directories = {self._entry_dir(entry).name: entry for entry in entries}
            total = 0
            seen: set[str] = set()
            for child in self._root.iterdir():
                info = child.lstat()
                if child.name == RECYCLE_BIN_MARKER and stat.S_ISREG(info.st_mode):
                    continue
                if child.name not in directories or not stat.S_ISDIR(info.st_mode):
                    raise ValueError(_("Unexpected Recycle Bin storage item: {path}").format(path=child))
                seen.add(child.name)
                files: set[str] = set()
                for stored in child.iterdir():
                    stored_info = stored.lstat()
                    if not stat.S_ISREG(stored_info.st_mode):
                        raise ValueError(_("Unexpected Recycle Bin storage item: {path}").format(path=stored))
                    files.add(stored.name)
                    total += self._cipher.plaintext_size(stored)
                entry = directories[child.name]
                if entry.state in ("prepared", "binned", "restoring"):
                    required = {self.image_path(entry).name}
                    if entry.sidecar_size is not None:
                        required.add(self.sidecar_path(entry).name)
                    if not required.issubset(files):
                        raise FileNotFoundError(
                            _("Recycle Bin entry storage is incomplete: {entry_id}").format(entry_id=entry.id)
                        )
            for name, entry in directories.items():
                if name not in seen and entry.state in ("prepared", "binned", "restoring"):
                    raise FileNotFoundError(_("Recycle Bin entry storage is unavailable: {name}").format(name=name))
            return total

    def prepare(
        self, entry_id: str, *, cancel_check: Callable[[], bool] | None = None,
    ) -> RecycleBinEntry:
        with MediaMutationLock(self._db_path):
            entry = self._repository.get_entry(entry_id)
            try:
                if not Path(entry.original_path).parent.is_dir():
                    raise FileNotFoundError(_("Original folder is unavailable: {path}").format(path=Path(entry.original_path).parent))
                with MediaPathLock(Path(entry.original_path)):
                    return self._prepare(entry_id, cancel_check)
            except (OSError, RuntimeError) as exc:
                self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
                raise

    def _prepare(
        self, entry_id: str, cancel_check: Callable[[], bool] | None,
    ) -> RecycleBinEntry:
        entry = self._repository.get_entry(entry_id)
        if entry.state != "staging":
            raise ValueError(_("Entry is not in the staging state"))
        original = Path(entry.original_path)
        try:
            if original.resolve().is_relative_to(self._root.resolve()):
                raise ValueError(_("Cannot move an item already in the Recycle Bin"))
            self._ensure_bin_root()
            entry_dir = self._entry_dir(entry)
            entry_dir.mkdir(exist_ok=True)
            if entry_dir.is_symlink():
                raise ValueError(_("Recycle Bin entry directory must not be a symlink"))
            if entry.source == "duplicates" and entry.expected_image_sha256 is None:
                raise ValueError(_("Duplicate removal requires a reviewed file fingerprint"))
            image_hash = self._copy_verified(
                original, self.image_path(entry), entry.image_size,
                expected_sha256=entry.expected_image_sha256, cancel_check=cancel_check,
            )
            sidecar = FilesystemSidecarRepository.sidecar_path(original)
            sidecar_hash: str | None = None
            if entry.sidecar_size is not None:
                sidecar_hash = self._copy_verified(
                    sidecar, self.sidecar_path(entry), entry.sidecar_size,
                    expected_sha256=entry.expected_sidecar_sha256, cancel_check=cancel_check,
                )
            else:
                self._require_absent(sidecar)
            self._sync_directory(entry_dir)
            self._sync_directory(self._root)
            self._sync_directory(self._root.parent)
            self._repository.mark_prepared(entry.id, image_hash, sidecar_hash)
        except (OSError, ValueError) as exc:
            self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
            raise
        return self._repository.get_entry(entry.id)

    def _ensure_bin_root(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        if not stat.S_ISDIR(self._root.lstat().st_mode):
            raise ValueError(_("Recycle Bin root must be a directory, not a symlink"))
        marker = self._root / RECYCLE_BIN_MARKER
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not stat.S_ISREG(marker.lstat().st_mode):
                raise ValueError(_("Recycle Bin marker must be a regular file"))
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.flush()
                os.fsync(stream.fileno())
        self._sync_directory(self._root)
        self._sync_directory(self._root.parent)

    def move_prepared(
        self,
        entry_id: str,
        *,
        keeper_check: Callable[[], bool] | None = None,
    ) -> RecycleBinEntry:
        with MediaMutationLock(self._db_path):
            entry = self._repository.get_entry(entry_id)
            try:
                if not Path(entry.original_path).parent.is_dir():
                    raise FileNotFoundError(_("Original folder is unavailable: {path}").format(path=Path(entry.original_path).parent))
                with MediaPathLock(Path(entry.original_path)):
                    return self._move_prepared(entry_id, keeper_check)
            except (OSError, RuntimeError) as exc:
                self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
                raise

    def _move_prepared(
        self, entry_id: str, keeper_check: Callable[[], bool] | None
    ) -> RecycleBinEntry:
        entry = self._repository.get_entry(entry_id)
        if entry.state != "prepared":
            raise ValueError(_("Entry is not in the prepared state"))
        try:
            if entry.source == "duplicates" and keeper_check is None:
                raise ValueError(_("A keeper check is required for duplicate removal"))
            original = Path(entry.original_path)
            if not original.parent.is_dir():
                raise FileNotFoundError(_("Original folder is unavailable: {path}").format(path=original.parent))
            sidecar = FilesystemSidecarRepository.sidecar_path(original)
            if entry.image_sha256 is None:
                raise ValueError(_("Prepared entry has no image checksum"))
            files = [(original, self.image_path(entry), entry.image_sha256)]
            if entry.sidecar_size is not None:
                if entry.sidecar_sha256 is None:
                    raise ValueError(_("Prepared entry has no sidecar checksum"))
                files.insert(0, (sidecar, self.sidecar_path(entry), entry.sidecar_sha256))
            else:
                self._require_absent(sidecar)

            for source, stored, checksum in files:
                self._verify_stored(stored, checksum)
                self._verify_source(source, checksum)
            for source, stored, checksum in files:
                if keeper_check is not None and not keeper_check():
                    raise ValueError(_("A keeper is no longer accessible"))
                if entry.sidecar_size is None:
                    self._require_absent(sidecar)
                self._verify_stored(stored, checksum)
                if self._verify_source(source, checksum):
                    source.unlink()
            for source, _stored, _checksum in files:
                try:
                    source.lstat()
                except FileNotFoundError:
                    continue
                raise ValueError(_("Original path is occupied: {path}").format(path=source))
            if entry.sidecar_size is None:
                self._require_absent(sidecar)
            for parent in {source.parent for source, _stored, _checksum in files}:
                self._sync_directory(parent)
            self._repository.finish_move(entry.id)
        except (OSError, ValueError) as exc:
            self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
            raise
        return self._repository.get_entry(entry.id)

    @staticmethod
    def _require_absent(path: Path) -> None:
        try:
            path.lstat()
        except FileNotFoundError:
            return
        raise ValueError(_("Path appeared after staging: {path}").format(path=path))

    def _verify_stored(self, stored: Path, checksum: str, *, encrypted: bool = True) -> None:
        info = stored.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or self._read_digest(stored, encrypted=encrypted) != checksum
            or FileIdentity.from_stat(stored.lstat()) != FileIdentity.from_stat(info)
        ):
            raise ValueError(_("Stored file failed verification: {path}").format(path=stored))

    def _read_digest(
        self, path: Path, *, encrypted: bool,
        cancel_check: Callable[[], bool] | None = None,
    ) -> str:
        if encrypted:
            try:
                return self._cipher.digest(path, cancel_check)
            except ValueError:
                return ""
        return self._digest_file(path, cancel_check)

    def _verify_source(self, source: Path, checksum: str) -> bool:
        try:
            before = source.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(_("Not a regular file: {path}").format(path=source))
        identity = FileIdentity.from_stat(before)
        if self._digest_file(source) != checksum:
            raise ValueError(_("File changed after staging: {path}").format(path=source))
        if FileIdentity.from_stat(source.lstat()) != identity:
            raise ValueError(_("File changed while verifying: {path}").format(path=source))
        return True

    def purge(self, entry_id: str) -> None:
        """Permanently remove a bin entry; retain its journal on failure."""
        with MediaMutationLock(self._db_path):
            entry = self._repository.get_entry(entry_id)
            try:
                if entry.state == "binned":
                    self._repository.transition(entry.id, "binned", "purging")
                    entry = self._repository.get_entry(entry.id)
                elif entry.state != "purging":
                    raise ValueError(_("Entry cannot be permanently removed in its current state"))
                self._remove_entry_files(entry, remove_partial_copies=True)
                self._repository.finish_cleanup(entry.id, "purging")
            except (OSError, ValueError) as exc:
                self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
                raise

    def _remove_entry_files(
        self, entry: RecycleBinEntry, *, remove_partial_copies: bool
    ) -> None:
        directory = self._entry_dir(entry)
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(_("Recycle Bin entry is not a directory: {path}").format(path=directory))
        allowed = {self.image_path(entry).name, self.sidecar_path(entry).name}
        paths = list(directory.iterdir())
        partials: list[Path] = []
        identities: dict[Path, FileIdentity] = {}
        for path in paths:
            if path.name.startswith(".copy-"):
                partials.append(path)
            elif path.name not in allowed:
                raise ValueError(_("Unexpected file in Recycle Bin entry: {path}").format(path=path))
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(_("Unexpected non-file in Recycle Bin entry: {path}").format(path=path))
            identities[path] = FileIdentity.from_stat(info)
        if not remove_partial_copies:
            references = [
                (self.image_path(entry), entry.image_sha256),
                (self.sidecar_path(entry), entry.sidecar_sha256),
            ]
            for partial in partials:
                redundant = False
                for reference, checksum in references:
                    if checksum is None or not reference.exists():
                        continue
                    self._verify_stored(reference, checksum)
                    if self._is_prefix(partial, reference):
                        redundant = True
                        break
                if not redundant:
                    raise ValueError(_("Partial copy needs manual review: {path}").format(path=partial))
        partial_set = set(partials)
        for path in partials + [path for path in paths if path not in partial_set]:
            if FileIdentity.from_stat(path.lstat()) != identities[path]:
                raise ValueError(_("Recycle Bin file changed during cleanup: {path}").format(path=path))
            path.unlink()
        self._sync_directory(directory)
        directory.rmdir()
        self._sync_directory(self._root)

    def restore_files(self, entry_id: str, destination: Path) -> RecycleBinEntry:
        """Restore files without overwriting; keep the bin copies until finalization."""
        with MediaMutationLock(self._db_path):
            try:
                if not destination.is_absolute():
                    raise ValueError(_("Restore destination must be an absolute path"))
                if not destination.parent.is_dir():
                    raise ValueError(_("Restore folder is unavailable: {path}").format(path=destination.parent))
                with MediaPathLock(destination):
                    return self._restore_files(entry_id, destination)
            except (OSError, ValueError, RuntimeError) as exc:
                self._repository.record_error(entry_id, f"{type(exc).__name__}: {exc}")
                raise

    def _restore_files(self, entry_id: str, destination: Path) -> RecycleBinEntry:
        entry = self._repository.get_entry(entry_id)
        try:
            if not destination.is_absolute():
                raise ValueError(_("Restore destination must be an absolute path"))
            if destination.resolve().is_relative_to(self._root.resolve()):
                raise ValueError(_("Cannot restore inside the Recycle Bin"))
            if not destination.parent.is_dir():
                raise ValueError(_("Restore folder is unavailable: {path}").format(path=destination.parent))
            sidecar_destination = FilesystemSidecarRepository.sidecar_path(destination)
            image_temp = destination.parent / f".exif-turbo-restore-{entry.id}-image.tmp"
            sidecar_temp = destination.parent / f".exif-turbo-restore-{entry.id}-sidecar.tmp"
            if entry.state == "binned":
                for path in (destination, sidecar_destination, image_temp, sidecar_temp):
                    try:
                        path.lstat()
                    except FileNotFoundError:
                        continue
                    raise FileExistsError(_("Restore path already exists: {path}").format(path=path))
                self._repository.transition(
                    entry.id, "binned", "restoring", destination=destination
                )
                entry = self._repository.get_entry(entry.id)
            elif entry.state != "restoring" or entry.destination_path != str(destination):
                raise ValueError(_("Entry is not being restored to this destination"))
            if entry.image_sha256 is None:
                raise ValueError(_("Entry has no image checksum"))
            self._verify_stored(self.image_path(entry), entry.image_sha256)
            sidecar_bytes = self._restored_sidecar_bytes(entry, destination)
            image_renamed = (
                entry.image_restore_rename and not image_temp.exists() and destination.exists()
            )
            if image_renamed:
                self._verify_stored(destination, entry.image_sha256, encrypted=False)
            else:
                self._restore_image_temp(entry, image_temp)
                self._link_restore(entry, image_temp, destination, sidecar=False)
            if sidecar_bytes is not None:
                sidecar_renamed = (
                    entry.sidecar_restore_rename
                    and not sidecar_temp.exists()
                    and sidecar_destination.exists()
                )
                if sidecar_renamed:
                    self._verify_stored(
                        sidecar_destination, hashlib.sha256(sidecar_bytes).hexdigest(),
                        encrypted=False,
                    )
                else:
                    self._restore_bytes_temp(sidecar_temp, sidecar_bytes)
                    self._link_restore(entry, sidecar_temp, sidecar_destination, sidecar=True)
            elif sidecar_destination.exists() or sidecar_destination.is_symlink():
                raise FileExistsError(_("Restore sidecar path is occupied: {path}").format(path=sidecar_destination))
            self._sync_directory(destination.parent)
            self._repository.clear_error(entry.id)
        except (OSError, ValueError) as exc:
            self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
            raise
        return self._repository.get_entry(entry.id)

    def _restored_sidecar_bytes(
        self, entry: RecycleBinEntry, destination: Path,
    ) -> bytes | None:
        if entry.sidecar_size is None:
            return None
        if entry.sidecar_sha256 is None:
            raise ValueError(_("Entry has no sidecar checksum"))
        self._verify_stored(self.sidecar_path(entry), entry.sidecar_sha256)
        try:
            sidecar_bytes = self._cipher.read_bytes(self.sidecar_path(entry))
        except ValueError as exc:
            raise ValueError(_("Stored sidecar changed while restoring")) from exc
        if hashlib.sha256(sidecar_bytes).hexdigest() != entry.sidecar_sha256:
            raise ValueError(_("Stored sidecar changed while restoring"))
        if destination.name != Path(entry.original_path).name:
            sidecar = ImageSidecar.from_dict(json.loads(sidecar_bytes))
            if sidecar.source.filename != Path(entry.original_path).name:
                raise ValueError(_("Sidecar source does not match the original image"))
            sidecar = replace(sidecar, source=replace(sidecar.source, filename=destination.name))
            sidecar_bytes = (
                json.dumps(sidecar.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)
                + "\n"
            ).encode("utf-8")
        return sidecar_bytes

    def complete_restore(
        self, entry_id: str, reindex: Callable[[Path], bool | None],
    ) -> bool:
        """Finalize verified restored files; return whether they were indexed."""
        with MediaMutationLock(self._db_path):
            entry = self._repository.get_entry(entry_id)
            try:
                if entry.destination_path is None:
                    raise ValueError(_("Entry has no restore destination"))
                destination = Path(entry.destination_path)
                with MediaPathLock(destination):
                    return self._complete_restore_locked(entry, destination, reindex)
            except Exception as exc:
                self._repository.record_error(entry.id, f"{type(exc).__name__}: {exc}")
                raise

    def _complete_restore_locked(
        self, entry: RecycleBinEntry, destination: Path,
        reindex: Callable[[Path], bool | None],
    ) -> bool:
        if entry.state == "restoring":
            sidecar_bytes = self._restored_sidecar_bytes(entry, destination)
            checksum = hashlib.sha256(sidecar_bytes).hexdigest() if sidecar_bytes is not None else None
            self._verify_restored(entry, checksum, require_temp=True)
            indexed = reindex(destination) is not False
            self._verify_restored(entry, checksum, require_temp=True)
            if indexed:
                self._repository.mark_restored_indexed(
                    entry.id, destination, sidecar_sha256=checksum
                )
            else:
                self._repository.mark_restored_unindexed(
                    entry.id, destination, sidecar_sha256=checksum
                )
            entry = self._repository.get_entry(entry.id)
        elif entry.state != "restored_cleanup":
            raise ValueError(_("Entry is not in a restore state"))
        self._verify_restored(entry, entry.restored_sidecar_sha256, require_temp=False)
        self._remove_entry_files(entry, remove_partial_copies=False)
        image_temp, sidecar_temp = self._restore_temp_paths(entry, destination)
        pairs = [(image_temp, destination)]
        if entry.sidecar_size is not None:
            pairs.append((sidecar_temp, FilesystemSidecarRepository.sidecar_path(destination)))
        for temp, restored in pairs:
            try:
                info = temp.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or not os.path.samefile(temp, restored):
                raise ValueError(_("Restore temporary file changed: {path}").format(path=temp))
            temp.unlink()
        self._sync_directory(destination.parent)
        self._repository.finish_cleanup(entry.id, "restored_cleanup")
        return bool(entry.restored_indexed)

    @staticmethod
    def _restore_temp_paths(entry: RecycleBinEntry, destination: Path) -> tuple[Path, Path]:
        return (
            destination.parent / f".exif-turbo-restore-{entry.id}-image.tmp",
            destination.parent / f".exif-turbo-restore-{entry.id}-sidecar.tmp",
        )

    def _verify_restored(
        self, entry: RecycleBinEntry, sidecar_checksum: str | None, *, require_temp: bool,
    ) -> None:
        if entry.destination_path is None or entry.image_sha256 is None:
            raise ValueError(_("Entry lacks restore verification data"))
        destination = Path(entry.destination_path)
        image_temp, sidecar_temp = self._restore_temp_paths(entry, destination)
        self._verify_restore_link(
            destination, image_temp, entry.image_sha256, require_temp, entry.image_restore_rename,
        )
        sidecar_destination = FilesystemSidecarRepository.sidecar_path(destination)
        if sidecar_checksum is None:
            self._require_absent(sidecar_destination)
            self._require_absent(sidecar_temp)
        else:
            self._verify_restore_link(
                sidecar_destination, sidecar_temp, sidecar_checksum, require_temp,
                entry.sidecar_restore_rename,
            )

    def _verify_restore_link(
        self, destination: Path, temp: Path, checksum: str,
        require_temp: bool, renamed: bool,
    ) -> None:
        self._verify_stored(destination, checksum, encrypted=False)
        try:
            info = temp.lstat()
        except FileNotFoundError:
            if require_temp and not renamed:
                raise ValueError(_("Restore temporary file is missing: {path}").format(path=temp))
            return
        if not stat.S_ISREG(info.st_mode) or not os.path.samefile(temp, destination):
            raise ValueError(_("Restore destination changed: {path}").format(path=destination))

    def _restore_image_temp(self, entry: RecycleBinEntry, temp: Path) -> None:
        if entry.image_sha256 is None:
            raise ValueError(_("Entry has no image checksum"))
        try:
            info = temp.lstat()
        except FileNotFoundError:
            checksum = self._copy_verified(
                self.image_path(entry), temp, entry.image_size, decrypt=True,
            )
            if checksum != entry.image_sha256:
                raise ValueError(_("Stored image changed while restoring"))
        else:
            if not stat.S_ISREG(info.st_mode) or self._digest_file(temp) != entry.image_sha256:
                raise FileExistsError(_("Restore temporary path is occupied: {path}").format(path=temp))

    def _restore_bytes_temp(self, temp: Path, data: bytes) -> None:
        checksum = hashlib.sha256(data).hexdigest()
        try:
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not stat.S_ISREG(temp.lstat().st_mode) or self._digest_file(temp) != checksum:
                raise FileExistsError(_("Restore temporary path is occupied: {path}").format(path=temp))
            return
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    def _link_restore(
        self, entry: RecycleBinEntry, temp: Path, destination: Path, *, sidecar: bool,
    ) -> None:
        try:
            os.link(temp, destination)
        except FileExistsError:
            if destination.is_symlink() or not os.path.samefile(temp, destination):
                raise FileExistsError(_("Restore path already exists: {path}").format(path=destination))
        except OSError as exc:
            if not _can_rename_instead_of_link(exc):
                raise
            self._repository.mark_restore_rename(entry.id, sidecar=sidecar)
            _rename_no_replace(temp, destination)

    @staticmethod
    def _digest_file(
        path: Path, cancel_check: Callable[[], bool] | None = None,
    ) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while True:
                if cancel_check is not None and cancel_check():
                    raise InterruptedError(_("File operation canceled"))
                chunk = stream.read(_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    def _is_prefix(self, partial: Path, reference: Path) -> bool:
        try:
            return self._cipher.is_plaintext_prefix(partial, reference)
        except ValueError:
            return False

    @staticmethod
    def _sync_directory(path: Path) -> None:
        if os.name == "nt":
            return
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _copy_verified(
        self, source: Path, destination: Path, expected_size: int,
        *, expected_sha256: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
        decrypt: bool = False,
    ) -> str:
        """Copy *source* to *destination* with plaintext checksum verification.

        By default the plaintext source is encrypted into the Recycle Bin;
        with *decrypt* a stored file is decrypted back to plaintext.
        """
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(_("Not a regular file: {path}").format(path=source))
        identity = FileIdentity.from_stat(before)
        if not decrypt and identity.size != expected_size:
            raise ValueError(_("File size changed: {path}").format(path=source))
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        source_fd = os.open(source, flags)
        with os.fdopen(source_fd, "rb") as source_file:
            if FileIdentity.from_stat(os.fstat(source_file.fileno())) != identity:
                raise ValueError(_("File changed before copying: {path}").format(path=source))
            fd, temp_name = tempfile.mkstemp(prefix=".copy-", dir=destination.parent)
            temp_path = Path(temp_name)
            with os.fdopen(fd, "wb") as target:
                try:
                    if decrypt:
                        checksum, size = self._cipher.decrypt_stream(source_file, target, cancel_check)
                    else:
                        checksum, size = self._cipher.encrypt_stream(source_file, target, cancel_check)
                except InterruptedError as exc:
                    raise InterruptedError(_("File operation canceled")) from exc
                target.flush()
                os.fsync(target.fileno())
            if FileIdentity.from_stat(os.fstat(source_file.fileno())) != identity:
                raise ValueError(_("File changed while copying: {path}").format(path=source))
        if FileIdentity.from_stat(source.lstat()) != identity:
            raise ValueError(_("File changed while copying: {path}").format(path=source))
        if size != expected_size:
            raise ValueError(_("File size changed: {path}").format(path=source))
        if expected_sha256 is not None and checksum != expected_sha256:
            raise ValueError(_("File content changed since removal was reviewed: {path}").format(path=source))
        if self._read_digest(temp_path, encrypted=not decrypt, cancel_check=cancel_check) != checksum:
            raise OSError(_("Verification failed for copied file: {path}").format(path=source))
        if (
            self._read_digest(source, encrypted=decrypt, cancel_check=cancel_check) != checksum
            or FileIdentity.from_stat(source.lstat()) != identity
        ):
            raise ValueError(_("File changed while verifying: {path}").format(path=source))
        os.utime(temp_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with temp_path.open("r+b") as copied:
            os.fsync(copied.fileno())
        renamed = False
        try:
            os.link(temp_path, destination)
        except FileExistsError:
            if destination.is_symlink() or self._read_digest(destination, encrypted=not decrypt) != checksum:
                raise ValueError(_("Stored copy conflicts with source: {path}").format(path=source))
        except OSError as exc:
            if not _can_rename_instead_of_link(exc):
                raise
            try:
                _rename_no_replace(temp_path, destination)
                renamed = True
            except FileExistsError:
                if destination.is_symlink() or self._read_digest(destination, encrypted=not decrypt) != checksum:
                    raise ValueError(_("Stored copy conflicts with source: {path}").format(path=source))
        if not renamed:
            temp_path.unlink()
        return checksum

    def needs_encryption(self, entry: RecycleBinEntry) -> bool:
        """Return whether a held entry still has legacy plaintext copies."""
        if entry.state not in ("prepared", "binned"):
            return False
        paths = [self.image_path(entry)]
        if entry.sidecar_size is not None:
            paths.append(self.sidecar_path(entry))
        return any(path.exists() and not MediaCipher.is_encrypted(path) for path in paths)

    def encrypt_legacy(self, entry_id: str) -> bool:
        """Encrypt legacy plaintext copies in place; return whether anything changed."""
        with MediaMutationLock(self._db_path):
            entry = self._repository.get_entry(entry_id)
            if entry.state not in ("prepared", "binned"):
                return False
            files = [(self.image_path(entry), entry.image_sha256, entry.image_size)]
            if entry.sidecar_size is not None:
                files.append((self.sidecar_path(entry), entry.sidecar_sha256, entry.sidecar_size))
            changed = False
            for stored, checksum, size in files:
                if checksum is None or MediaCipher.is_encrypted(stored):
                    continue
                self._verify_stored(stored, checksum)
                before = stored.lstat()
                fd, temp_name = tempfile.mkstemp(prefix=".copy-", dir=stored.parent)
                temp_path = Path(temp_name)
                with os.fdopen(fd, "wb") as target, stored.open("rb") as source_file:
                    digest, written = self._cipher.encrypt_stream(source_file, target)
                    target.flush()
                    os.fsync(target.fileno())
                if (
                    digest != checksum or written != size
                    or self._cipher.digest(temp_path) != checksum
                    or FileIdentity.from_stat(stored.lstat()) != FileIdentity.from_stat(before)
                ):
                    temp_path.unlink()
                    raise ValueError(_("Stored file failed verification: {path}").format(path=stored))
                os.utime(temp_path, ns=(before.st_atime_ns, before.st_mtime_ns))
                os.replace(temp_path, stored)
                changed = True
            if changed:
                self._sync_directory(self.image_path(entry).parent)
            return changed
