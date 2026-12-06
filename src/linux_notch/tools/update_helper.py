"""Root helper used only after the user authorizes an update with PolicyKit."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from linux_notch import __version__
from linux_notch.services.updater import (
    LATEST_RELEASE_URL,
    MAX_DOWNLOAD_BYTES,
    _checksum_for_asset,
    _download_bytes,
    _fetch_json,
    _release_artifacts,
    _release_version,
    _validate_github_url,
    installed_mode,
    version_tuple,
)

MAX_PENDING_BYTES = 16_000
MAX_SOURCE_UNPACKED_BYTES = 150 * 1024 * 1024
MAX_SOURCE_MEMBERS = 20_000


def _read_owned_file(path: Path, user_id: int, max_bytes: int) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(descriptor)
        if (
            info.st_uid != user_id
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > max_bytes
        ):
            raise ValueError(f"Staged update file is not a valid user-owned file: {path}")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            data = source.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"Staged update file exceeds its size limit: {path}")
        return data
    finally:
        os.close(descriptor)


def _copy_user_artifact(source: Path, destination: Path, user_id: int) -> str:
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    digest = hashlib.sha256()
    copied = 0
    try:
        info = os.fstat(descriptor)
        if info.st_uid != user_id or not stat.S_ISREG(info.st_mode):
            raise ValueError("Update artifact must be a regular file owned by the user")
        if info.st_size > MAX_DOWNLOAD_BYTES:
            raise ValueError("Update artifact exceeds the 100 MiB limit")
        with os.fdopen(descriptor, "rb", closefd=False) as input_file:
            with destination.open("xb") as output_file:
                while True:
                    chunk = input_file.read(64 * 1024)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Update artifact exceeds the 100 MiB limit")
                    digest.update(chunk)
                    output_file.write(chunk)
        os.chmod(destination, 0o600)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _mode_for_install() -> str:
    mode = installed_mode(__file__)
    if mode is None:
        raise ValueError("Update helper is not installed in a supported system location")
    return mode


def _validate_pending(path: Path, user_id: int, mode: str) -> tuple[dict, str]:
    raw = _read_owned_file(path, user_id, MAX_PENDING_BYTES)
    pending = json.loads(raw)
    if not isinstance(pending, dict):
        raise ValueError("Staged update metadata is not an object")
    version = pending.get("version")
    filename = pending.get("filename")
    digest = pending.get("sha256")
    if (
        pending.get("mode") != mode
        or not isinstance(version, str)
        or version_tuple(version) is None
        or version_tuple(version) <= version_tuple(__version__)
        or not isinstance(filename, str)
        or Path(filename).name != filename
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise ValueError("Staged update metadata is invalid or does not match this install")
    expected_name = (
        f"linux-notch_{version}_all.deb"
        if mode == "debian"
        else f"linux-notch_{version}_source.tar.gz"
    )
    if filename != expected_name:
        raise ValueError("Staged update file has an unexpected name")
    return pending, filename


def _safe_extract_source(archive_path: Path, destination: Path, version: str) -> Path:
    expected_root = f"linux-notch-{version}"
    destination.mkdir(mode=0o700)
    with tarfile.open(archive_path, "r:gz") as archive:
        members = archive.getmembers()
        if not members or len(members) > MAX_SOURCE_MEMBERS:
            raise ValueError("Source archive has an invalid number of entries")
        total_size = 0
        for member in members:
            name = PurePosixPath(member.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or not name.parts
                or name.parts[0] != expected_root
                or not (member.isdir() or member.isfile())
            ):
                raise ValueError("Source archive contains an unsafe path or file type")
            total_size += member.size
            if total_size > MAX_SOURCE_UNPACKED_BYTES:
                raise ValueError("Source archive exceeds the extraction size limit")
            member.mode &= 0o755
            member.uid = member.gid = 0
            member.uname = member.gname = ""
        archive.extractall(destination, members=members)
    source_root = destination / expected_root
    if not (source_root / "packaging" / "install.sh").is_file():
        raise ValueError("Source archive does not contain its system installer")
    return source_root


def apply_pending(pending_path: Path, user_id: int) -> None:
    if user_id <= 0:
        raise ValueError("PolicyKit did not provide the requesting user ID")
    mode = _mode_for_install()
    pending_path = pending_path.absolute()
    pending, filename = _validate_pending(pending_path, user_id, mode)
    artifact_path = pending_path.parent / filename
    # Resolve the selected version and checksum from the official release again;
    # pending metadata and the downloaded file are both user-writable.
    release = _fetch_json(LATEST_RELEASE_URL, 1_000_000)
    version = _release_version(release)
    if version != pending["version"]:
        raise ValueError("Staged update is no longer the latest stable release")
    assets = _release_artifacts(release, version)
    _checksums_name, checksums_url = assets["checksums"]
    manifest = _download_bytes(checksums_url, 64_000, _validate_github_url)
    expected_hash = _checksum_for_asset(manifest, filename)

    with tempfile.TemporaryDirectory(prefix="linux-notch-update-") as temporary:
        root = Path(temporary)
        safe_artifact = root / filename
        actual_hash = _copy_user_artifact(artifact_path, safe_artifact, user_id)
        if (
            actual_hash != expected_hash
            or actual_hash != pending["sha256"]
        ):
            raise ValueError("Staged update changed while it was being verified")
        if mode == "debian":
            subprocess.run(
                [
                    "/usr/bin/apt-get", "install", "--yes",
                    "--no-install-recommends", str(safe_artifact),
                ],
                check=True,
                env={
                    "DEBIAN_FRONTEND": "noninteractive",
                    "HOME": "/root",
                    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                },
            )
        else:
            source = _safe_extract_source(
                safe_artifact, root / "source", version)
            subprocess.run(
                ["bash", str(source / "packaging" / "install.sh")],
                cwd=source,
                check=True,
                env={
                    "HOME": "/root",
                    "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                    "PREFIX": "/usr/local",
                },
            )
    artifact_path.unlink()
    pending_path.unlink()
    try:
        pending_path.parent.rmdir()
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="linux-notch-update-helper")
    parser.add_argument("--apply-pending", action="store_true")
    parser.add_argument("pending_file")
    args = parser.parse_args(argv)
    if not args.apply_pending:
        parser.error("only --apply-pending is supported")
    try:
        user_id = int(os.environ.get("PKEXEC_UID", "0"))
        user = pwd.getpwuid(user_id)
        pending = Path(args.pending_file)
        if not pending.is_absolute():
            raise ValueError("Pending update path must be absolute")
        apply_pending(pending, user.pw_uid)
    except (OSError, ValueError, json.JSONDecodeError, tarfile.TarError,
            subprocess.CalledProcessError) as error:
        print(f"linux-notch-update-helper: {error}", file=sys.stderr)
        return 1
    print("Linux Notch update installed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
