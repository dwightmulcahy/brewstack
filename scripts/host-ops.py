#!/usr/bin/env python3
"""Fail-closed host storage checks and offline BrewStack secret provisioning."""

from __future__ import annotations

import argparse
import contextlib
import os
import secrets
import stat
import sys


class UnsafeConfiguration(Exception):
    """An error that is safe to print and contains no secret values."""


def absolute_parts(raw: str) -> tuple[str, ...]:
    parts = tuple(raw.split("/")[1:])
    if not raw.startswith("/") or not parts or any(p in ("", ".", "..") for p in parts):
        raise UnsafeConfiguration("use a canonical absolute path (no symlinks, '.', '..', or trailing slash)")
    return parts


@contextlib.contextmanager
def open_directory(parts: tuple[str, ...]):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    try:
        own = os.fstat(fd)
        ancestors = [(own.st_dev, own.st_ino)]
        for part in parts:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            own = os.fstat(fd)
            ancestors.append((own.st_dev, own.st_ino))
        yield fd, own, tuple(ancestors)
    finally:
        os.close(fd)


def permits_owner(info: os.stat_result, uid: int, gid: int) -> bool:
    # Deliberately check a safe baseline without inferring QNAP ACL effects.
    return (
        (info.st_uid, info.st_gid) == (uid, gid)
        and info.st_mode & 0o300 == 0o300
        and not info.st_mode & 0o022
    )


def id_arg(text: str, name: str) -> int:
    if not (text.isascii() and text.isdecimal() and len(text) <= 10):
        raise UnsafeConfiguration(f"{name} must be a non-root numeric ID")
    value = int(text)
    if not 0 < value < 2**32 - 1:
        raise UnsafeConfiguration(f"{name} must be a non-root numeric ID")
    return value


def mount_label(raw: str) -> str:
    if not raw or len(raw) > 40 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in raw):
        raise UnsafeConfiguration("invalid storage label")
    return raw


def validate_storage(ns: argparse.Namespace) -> None:
    roots = {}
    databases = set()
    with contextlib.ExitStack() as stack:
        for raw_label, raw_path, uid_text, gid_text in ns.mount:
            label = mount_label(raw_label)
            if label in roots:
                raise UnsafeConfiguration(f"{label}: storage label is duplicated")
            uid = id_arg(uid_text, "UID")
            gid = id_arg(gid_text, "GID")
            parts = absolute_parts(raw_path)
            try:
                fd, info, ancestry = stack.enter_context(open_directory(parts))
            except OSError:
                raise UnsafeConfiguration(f"{label}: missing, inaccessible, or symlinked directory") from None
            if not permits_owner(info, uid, gid):
                raise UnsafeConfiguration(
                    f"{label}: directory must be owned by the configured UID:GID, writable and "
                    "searchable by its owner, and not group/world writable"
                )
            if any(prev[-1] in ancestry or ancestry[-1] in prev for _, prev in roots.values()):
                raise UnsafeConfiguration(f"{label}: storage directories overlap or alias one another")
            fs = os.fstatvfs(fd)
            if fs.f_flag & os.ST_RDONLY:
                raise UnsafeConfiguration(f"{label}: storage filesystem is mounted read-only")
            if fs.f_bavail * fs.f_frsize < ns.min_free_mib * 1024 * 1024:
                raise UnsafeConfiguration(f"{label}: less than {ns.min_free_mib} MiB available")
            roots[label] = (parts, ancestry)

        for raw_label, raw_path in ns.database:
            label = mount_label(raw_label)
            if label not in roots:
                raise UnsafeConfiguration(f"{label}: database does not name a validated mount")
            parts = absolute_parts(raw_path)
            root_parts, root_ancestry = roots[label]
            if parts[:len(root_parts)] != root_parts or len(parts) <= len(root_parts):
                raise UnsafeConfiguration(f"{label}: database is outside its validated mount")
            try:
                conn = open_directory(parts[:-1])
                with conn as (fd, _, parents):
                    if parents[:len(root_ancestry)] != root_ancestry:
                        raise UnsafeConfiguration(f"{label}: database mount changed during validation")
                    info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            except OSError:
                raise UnsafeConfiguration(f"{label}: database is missing or inaccessible") from None
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022:
                raise UnsafeConfiguration(f"{label}: database must be a regular unaliased file, not group/world writable")
            key = (info.st_dev, info.st_ino)
            if key in databases:
                raise UnsafeConfiguration(f"{label}: database was listed more than once")
            databases.add(key)
    print(f"Storage checks passed for {len(roots)} mounts and {len(databases)} database paths.")


def provision_secret(ns: argparse.Namespace) -> None:
    parts = absolute_parts(ns.path)
    uid = id_arg(ns.uid, "UID") if ns.uid is not None else os.geteuid()
    gid = id_arg(ns.gid, "GID") if ns.gid is not None else os.getegid()
    if uid == 0 or gid == 0:
        raise UnsafeConfiguration("root operator must specify the non-root service --uid and --gid")
    with open_directory(parts[:-1]) as (fd, info, _):
        if not stat.S_IMODE(info.st_mode) == 0o700 or info.st_uid != os.geteuid():
            raise UnsafeConfiguration("secret parent directory must be mode 0700 and owned by the operator")
        temporary = ".brewstack-secret-" + secrets.token_hex(16)
        file_fd = os.open(
            temporary, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT | os.O_EXCL,
            mode=0o600, dir_fd=fd,
        )
        try:
            with os.fdopen(file_fd, "wb") as output:
                if (uid, gid) != (os.geteuid(), os.getegid()):
                    os.fchown(output.fileno(), uid, gid)
                # Independent of process umask; never add access beyond owner.
                os.fchmod(output.fileno(), 0o600)
                output.write(secrets.token_urlsafe(ns.bytes).encode("ascii") + b"\n")
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary, parts[-1], src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                raise UnsafeConfiguration("destination exists; no secret was overwritten") from None
        finally:
            os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
    print("Secret created without printing its value.")


def mib_arg(text: str) -> int:
    if not (text.isascii() and text.isdecimal() and len(text) <= 9):
        raise argparse.ArgumentTypeError("expected an integer of at least 1 MiB")
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected an integer of at least 1 MiB")
    return value


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(required=True)
    storage = sub.add_parser("validate-storage", help="validate existing bind paths without modifying them")
    storage.add_argument("--mount", action="append", required=True, nargs=4, metavar=("LABEL", "PATH", "UID", "GID"))
    storage.add_argument("--database", action="append", default=[], nargs=2, metavar=("MOUNT_LABEL", "PATH"))
    storage.add_argument("--min-free-mib", default=512, type=mib_arg, metavar="MIB")
    storage.set_defaults(handler=validate_storage)
    secret = sub.add_parser("provision-secret", help="create a new opaque password/token; never replace a key")
    secret.add_argument("path", metavar="ABSOLUTE_DESTINATION")
    secret.add_argument("--uid", metavar="SERVICE_UID")
    secret.add_argument("--gid", metavar="SERVICE_GID")
    secret.add_argument("--bytes", type=int, choices=(32, 48, 64), default=32,
                        help="random input bytes before URL-safe encoding (default 32)")
    secret.set_defaults(handler=provision_secret)
    return p


def main(argv=None) -> int:
    ns = parser().parse_args(argv)
    try:
        ns.handler(ns)
    except UnsafeConfiguration as exc:
        print(f"Preflight failed: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        # Avoid echoing path strings or arbitrary output from underlying system tools.
        print(f"Host operation failed (OS error {exc.errno}); check permissions, filesystem support, "
              "and destination state before retrying.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
