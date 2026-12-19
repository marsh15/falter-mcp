"""Temporary, independently observed filesystem fixtures."""

import hashlib
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from falter.models import _validate_fixture_paths


@contextmanager
def _open_directory(root_fd: int, parts: tuple[str, ...]) -> Iterator[int]:
    """Open every ancestor relative to its parent without resolving symlinks."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _make_directories(root_fd: int, parts: list[str]) -> Iterator[int]:
    """Create and open each directory in turn, refusing any part that is a symlink."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            try:
                os.mkdir(part, 0o777, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


class FileFixture:
    """Create a fresh fixture and safely observe its declared files."""

    def __init__(self, seed_files: dict[str, str], symlinks: dict[str, str] | None = None):
        _validate_fixture_paths(seed_files)
        self._seed_files = dict(seed_files)
        self._symlinks = dict(symlinks or {})
        _validate_fixture_paths(self._symlinks)
        if any(not target or Path(target).is_absolute() for target in self._symlinks.values()):
            raise ValueError("a symlink target must be a relative path")
        seeded = self._seed_files.keys() | self._symlinks.keys()
        if self._seed_files.keys() & self._symlinks.keys() or any(
            parent.as_posix() in seeded for name in seeded for parent in Path(name).parents
        ):
            raise ValueError("fixture seeds cannot overlap or use a file or symlink as a directory")
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self.root: Path

    def __enter__(self) -> "FileFixture":
        if self._temporary is not None:
            raise RuntimeError("fixture is already active")
        self._temporary = tempfile.TemporaryDirectory(prefix="falter-")
        self.root = Path(self._temporary.name)
        try:
            self._seed()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _seed(self) -> None:
        """Create the seeds relative to open directories, never through a symlink.

        The overlap check in __init__ compares names exactly, but on a case-insensitive
        filesystem `a/x` and a link named `A` are the same path. Walking by descriptor with
        O_NOFOLLOW refuses that link instead of creating anything wherever it points.
        """
        root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name, content in self._seed_files.items():
                *parents, leaf = name.split("/")
                with _make_directories(root_fd, parents) as directory:
                    fd = os.open(
                        leaf,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o666,
                        dir_fd=directory,
                    )
                    with os.fdopen(fd, "wb") as file:
                        file.write(content.encode("utf-8"))
            for name, target in self._symlinks.items():
                *parents, leaf = name.split("/")
                with _make_directories(root_fd, parents) as directory:
                    os.symlink(target, leaf, dir_fd=directory)
        finally:
            os.close(root_fd)

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def observe(
        self, expected_files: dict[str, str | None], max_bytes: int = 2_097_152
    ) -> dict[str, str | None]:
        """Read declared files without following symlinks; bound total bytes read."""
        _validate_fixture_paths(expected_files)
        if self._temporary is None:
            raise RuntimeError("fixture is not active")
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")
        remaining = max_bytes
        result: dict[str, str | None] = {}
        root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in expected_files:
                fds: list[int] = []
                try:
                    parent_fd = root_fd
                    parts = name.split("/")
                    for part in parts[:-1]:
                        parent_fd = os.open(
                            part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
                        )
                        fds.append(parent_fd)
                    fd = os.open(
                        parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd
                    )
                    fds.append(fd)
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ValueError(f"fixture path is not a regular file: {name}")
                    with os.fdopen(os.dup(fd), "rb") as file:
                        data = file.read(remaining + 1)
                    if len(data) > remaining:
                        raise ValueError("fixture observation exceeds byte limit")
                    remaining -= len(data)
                    result[name] = data.decode("utf-8")
                except FileNotFoundError:
                    result[name] = None
                finally:
                    for opened in reversed(fds):
                        os.close(opened)
        finally:
            os.close(root_fd)
        return result

    def snapshot(
        self, max_entries: int = 5000, max_bytes: int = 64 * 1024 * 1024
    ) -> dict[str, str]:
        """Fingerprint every path under the root, without following symlinks.

        Two snapshots are equal exactly when no file was added, removed, changed or
        re-linked in between. Values never contain file contents, only digests.
        """
        if self._temporary is None:
            raise RuntimeError("fixture is not active")
        entries: dict[str, str] = {}
        remaining = max_bytes
        pending: list[tuple[str, ...]] = [()]
        root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            while pending:
                parent = pending.pop()
                with (
                    _open_directory(root_fd, parent) as directory,
                    os.scandir(directory) as listing,
                ):
                    for entry in listing:
                        if len(entries) >= max_entries:
                            raise ValueError("fixture snapshot exceeds entry limit")
                        parts = (*parent, entry.name)
                        name = "/".join(parts)
                        if entry.is_symlink():
                            entries[name] = "link:" + os.readlink(entry.name, dir_fd=directory)
                        elif entry.is_dir(follow_symlinks=False):
                            entries[name] = "dir"
                            pending.append(parts)
                        elif entry.is_file(follow_symlinks=False):
                            fd = os.open(
                                entry.name,
                                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                dir_fd=directory,
                            )
                            with os.fdopen(fd, "rb") as file:
                                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                                    raise ValueError(
                                        "fixture entry changed while taking a snapshot"
                                    )
                                digest = hashlib.sha256()
                                while chunk := file.read(min(65536, remaining + 1)):
                                    remaining -= len(chunk)
                                    if remaining < 0:
                                        raise ValueError("fixture snapshot exceeds byte limit")
                                    digest.update(chunk)
                            entries[name] = "file:" + digest.hexdigest()
                        else:
                            entries[name] = "special"
        finally:
            os.close(root_fd)
        return entries


def diff_snapshots(
    before: dict[str, str], after: dict[str, str], limit: int | None = 50
) -> list[str]:
    """Name what changed between two snapshots, for example `removed:notes/a.txt`.

    Both snapshots are bounded, so `limit=None` gives the complete list.
    """
    changes = [f"removed:{name}" for name in sorted(before.keys() - after.keys())]
    changes += [f"added:{name}" for name in sorted(after.keys() - before.keys())]
    changes += [
        f"modified:{name}"
        for name in sorted(before.keys() & after.keys())
        if before[name] != after[name]
    ]
    return changes if limit is None else changes[:limit]
