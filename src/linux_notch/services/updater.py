"""Release checks and verified, user-initiated Linux Notch updates."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from linux_notch import __version__
from linux_notch.config import CACHE_DIR

logger = logging.getLogger(__name__)
REPOSITORY = "develper21/LinuxNotch"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
MAX_RELEASE_METADATA_BYTES = 1_000_000
MAX_CHECKSUMS_BYTES = 64_000
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
DOWNLOAD_CHUNK_BYTES = 64 * 1024
VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def version_tuple(value: str) -> tuple[int, int, int] | None:
    if not isinstance(value, str):
        return None
    match = VERSION_PATTERN.fullmatch(value)
    if match is None:
        return None
    return tuple(int(part) for part in match.groups())


def installed_mode(module_path: str | Path | None = None) -> str | None:
    path = Path(module_path or __file__).resolve()
    for root, fallback in (
        (Path("/usr/local/lib/linux-notch"), "source"),
        (Path("/usr/lib/linux-notch"), "debian"),
    ):
        if path.is_relative_to(root):
            marker = root / "install-kind"
            if marker.is_file():
                kind = marker.read_text(encoding="utf-8").strip()
                return kind if kind in {"source", "debian"} else None
            return fallback
    return None


def pending_update_path(cache_dir: str | Path = CACHE_DIR) -> Path:
    return Path(cache_dir) / "updates" / "pending.json"


def apply_pending_update(
    *,
    module_path: str | Path | None = None,
    pending_path: str | Path | None = None,
) -> bool:
    """Apply a staged update through PolicyKit before starting the desktop UI."""
    mode = installed_mode(module_path)
    if mode is None:
        return False
    pending = Path(pending_path or pending_update_path())
    if not pending.is_file():
        return False
    helper_dir = Path("/usr/local/bin" if mode == "source" else "/usr/bin")
    helper = helper_dir / "linux-notch-update-helper"
    pkexec = shutil.which("pkexec")
    if pkexec is None or not helper.is_file():
        logger.warning(
            "A Linux Notch update is staged, but pkexec or its update helper "
            "is unavailable; the current version will start.")
        return False
    try:
        result = subprocess.run(
            [pkexec, str(helper), "--apply-pending", str(pending)],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        logger.warning("Could not start the Linux Notch update helper: %s", error)
        return False
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        logger.info(
            "Linux Notch update was not applied (status %s)%s",
            result.returncode,
            f": {detail}" if detail else "",
        )
        return False
    return True


class UpdateService:
    """Checks GitHub Releases and stages a checksum-verified update."""

    def __init__(
        self,
        on_changed: Callable[[str, str | None, float, str | None], None],
        *,
        install_mode: str | None = None,
        cache_dir: str | Path = CACHE_DIR,
        release_url: str = LATEST_RELEASE_URL,
    ) -> None:
        if install_mode not in (None, "source", "debian"):
            raise ValueError(f"Unsupported Linux Notch install mode: {install_mode}")
        self.install_mode = install_mode or installed_mode()
        self.cache_dir = Path(cache_dir)
        self.release_url = release_url
        self.on_changed = on_changed
        self.state = "idle"
        self.available_version: str | None = None
        self.progress = 0.0
        self.message: str | None = None
        self._glib = None
        self._timer = 0
        self._checking = False
        self._downloading = False

    def start(self) -> None:
        import gi

        gi.require_version("GLib", "2.0")
        from gi.repository import GLib

        self._glib = GLib
        staged = self._read_pending()
        if staged is not None:
            self.available_version = staged["version"]
            self.state = "downloaded"
            self._publish()
            return
        if self.install_mode is None:
            return
        self.check_for_updates()
        self._timer = GLib.timeout_add_seconds(
            CHECK_INTERVAL_SECONDS, self._check_timer)

    def _check_timer(self) -> bool:
        self.check_for_updates()
        return self._glib.SOURCE_CONTINUE

    def check_for_updates(self) -> None:
        if self._checking or self._downloading or self.install_mode is None:
            return
        self._checking = True
        threading.Thread(
            target=self._check_worker,
            name="linux-notch-update-check",
            daemon=True,
        ).start()

    def _check_worker(self) -> None:
        try:
            release = _fetch_json(self.release_url, MAX_RELEASE_METADATA_BYTES)
            version = _release_version(release)
            current = version_tuple(__version__)
            remote = version_tuple(version)
            if current is None or remote is None:
                raise ValueError("Current or release version is not stable X.Y.Z")
            if remote <= current:
                self._dispatch(self._check_finished, None, None)
                return
            artifacts = _release_artifacts(release, version)
            expected = (
                "debian_artifact" if self.install_mode == "debian"
                else "source_artifact"
            )
            if expected not in artifacts:
                raise ValueError(
                    f"Release {version} does not include the {self.install_mode} update")
            self._dispatch(self._check_finished, version, None)
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            logger.info("Linux Notch update check failed: %s", error)
            self._dispatch(self._check_finished, None, str(error))

    def _check_finished(
        self, version: str | None, _error: str | None,
    ) -> bool:
        self._checking = False
        if not self._downloading:
            if version is not None:
                self.available_version = version
                self.state = "available"
                self.progress = 0.0
                self.message = None
                self._publish()
            elif _error is None and self.state == "available":
                self.available_version = None
                self.state = "idle"
                self.progress = 0.0
                self.message = None
                self._publish()
        return self._glib.SOURCE_REMOVE

    def start_download(self) -> None:
        if (
            self.install_mode is None
            or self._downloading
            or self.available_version is None
            or self.state not in ("available", "error")
        ):
            return
        self._downloading = True
        self.state = "downloading"
        self.progress = 0.0
        self.message = None
        self._publish()
        threading.Thread(
            target=self._download_worker,
            name="linux-notch-update-download",
            daemon=True,
        ).start()

    def _download_worker(self) -> None:
        partial: Path | None = None
        try:
            release = _fetch_json(self.release_url, MAX_RELEASE_METADATA_BYTES)
            version = _release_version(release)
            if version != self.available_version:
                raise ValueError("Latest release changed; check for updates again")
            artifacts = _release_artifacts(release, version)
            artifact_key = (
                "debian_artifact" if self.install_mode == "debian"
                else "source_artifact"
            )
            asset_name, asset_url = artifacts[artifact_key]
            checksums_name, checksums_url = artifacts["checksums"]
            checksums = _download_bytes(
                checksums_url, MAX_CHECKSUMS_BYTES, _validate_github_url)
            expected_hash = _checksum_for_asset(checksums, asset_name)
            update_dir = self.cache_dir / "updates"
            update_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(update_dir, 0o700)
            staged_asset = update_dir / asset_name
            partial = update_dir / f"{asset_name}.part"
            digest = hashlib.sha256()
            downloaded = 0
            with _open_url(asset_url) as response:
                total = int(response.headers.get("Content-Length", "0") or "0")
                if total > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Update package exceeds the 100 MiB limit")
                with partial.open("wb") as target:
                    while True:
                        chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > MAX_DOWNLOAD_BYTES:
                            raise ValueError("Update package exceeds the 100 MiB limit")
                        target.write(chunk)
                        digest.update(chunk)
                        if total:
                            progress = min(0.99, downloaded / total)
                            self._dispatch(self._download_progress, progress)
            if total and downloaded != total:
                raise ValueError("Update download ended before completion")
            actual_hash = digest.hexdigest()
            if actual_hash != expected_hash:
                raise ValueError("Update package checksum does not match the release")
            os.chmod(partial, 0o600)
            os.replace(partial, staged_asset)
            pending = {
                "version": version,
                "mode": self.install_mode,
                "filename": asset_name,
                "sha256": actual_hash,
            }
            _write_json_atomic(update_dir / "pending.json", pending)
            self._dispatch(self._download_finished, version, None)
        except (OSError, ValueError, urllib.error.URLError, json.JSONDecodeError) as error:
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    logger.warning(
                        "Could not remove partial Linux Notch update: %s",
                        cleanup_error,
                    )
            logger.warning("Linux Notch update download failed: %s", error)
            self._dispatch(self._download_finished, None, str(error))

    def _download_progress(self, progress: float) -> bool:
        if self.state == "downloading":
            self.progress = progress
            self._publish()
        return self._glib.SOURCE_REMOVE

    def _download_finished(
        self, version: str | None, error: str | None,
    ) -> bool:
        self._downloading = False
        if error is not None:
            self.state = "error"
            self.message = error
        elif version is not None:
            self.state = "downloaded"
            self.available_version = version
            self.progress = 1.0
            self.message = None
        self._publish()
        return self._glib.SOURCE_REMOVE

    def _dispatch(self, callback: Callable[..., bool], *args: Any) -> None:
        if self._glib is not None:
            self._glib.idle_add(callback, *args)

    def _publish(self) -> None:
        self.on_changed(
            self.state, self.available_version, self.progress, self.message)

    def _read_pending(self) -> dict[str, str] | None:
        pending_path = pending_update_path(self.cache_dir)
        if self.install_mode is None or not pending_path.is_file():
            return None
        try:
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
            version = pending["version"]
            filename = pending["filename"]
            digest = pending["sha256"]
            if (
                pending["mode"] != self.install_mode
                or version_tuple(version) is None
                or not SHA256_PATTERN.fullmatch(digest)
                or Path(filename).name != filename
                or not (pending_path.parent / filename).is_file()
            ):
                raise ValueError("Invalid pending update metadata")
            return pending
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            logger.warning("Ignoring invalid staged Linux Notch update: %s", error)
            return None

    def stop(self) -> None:
        if self._timer and self._glib is not None:
            self._glib.source_remove(self._timer)
            self._timer = 0


def _validate_github_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "github.com", "api.github.com", "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }:
        raise ValueError("Update release contains an unexpected download URL")


class _GithubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        _validate_github_url(new_url)
        return super().redirect_request(
            request, response, code, message, headers, new_url)


def _open_url(url: str):
    _validate_github_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "LinuxNotch-Updater",
            "Accept": "application/vnd.github+json",
        },
    )
    opener = urllib.request.build_opener(_GithubRedirectHandler())
    return opener.open(request, timeout=20)


def _download_bytes(
    url: str, max_bytes: int, validator: Callable[[str], None],
) -> bytes:
    validator(url)
    with _open_url(url) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Release metadata is larger than expected")
    return data


def _fetch_json(url: str, max_bytes: int) -> dict[str, Any]:
    data = _download_bytes(url, max_bytes, _validate_github_url)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("GitHub release response is not an object")
    return result


def _release_version(release: dict[str, Any]) -> str:
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("Latest release is a draft or pre-release")
    version = release.get("tag_name")
    if not isinstance(version, str) or version_tuple(version) is None:
        raise ValueError("Release tag must use stable X.Y.Z versioning")
    return version.removeprefix("v")


def _release_artifacts(
    release: dict[str, Any], version: str,
) -> dict[str, tuple[str, str]]:
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Release does not contain assets")
    expected = {
        "debian_artifact": f"linux-notch_{version}_all.deb",
        "source_artifact": f"linux-notch_{version}_source.tar.gz",
        "checksums": "SHA256SUMS",
    }
    found = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name, url = asset.get("name"), asset.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        for key, expected_name in expected.items():
            if name == expected_name:
                _validate_github_url(url)
                found[key] = (name, url)
    missing = set(expected) - found.keys()
    if missing:
        raise ValueError(
            f"Release {version} is missing required assets: {', '.join(sorted(missing))}")
    return found


def _checksum_for_asset(checksums: bytes, filename: str) -> str:
    if len(checksums) > MAX_CHECKSUMS_BYTES:
        raise ValueError("Release checksum file is too large")
    for line in checksums.decode("ascii").splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) != 2:
            continue
        digest, name = parts
        if name.lstrip("*") == filename:
            if not SHA256_PATTERN.fullmatch(digest):
                raise ValueError("Release contains an invalid SHA-256 checksum")
            return digest
    raise ValueError(f"Release checksum file does not list {filename}")


def _write_json_atomic(path: Path, value: dict[str, str]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        os.chmod(temporary, 0o600)
        json.dump(value, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
