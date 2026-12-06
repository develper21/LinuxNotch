import hashlib
import io
import json
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from linux_notch.services.updater import (
    UpdateService,
    _checksum_for_asset,
    _release_artifacts,
    _release_version,
    _validate_github_url,
    installed_mode,
    version_tuple,
)
from linux_notch.tools.update_helper import _safe_extract_source


class UpdateServiceTests(unittest.TestCase):
    def test_user_initiated_download_verifies_and_stages_selected_package(self):
        payload = b"verified Debian package"
        filename = "linux-notch_0.2.0_all.deb"
        digest = hashlib.sha256(payload).hexdigest()
        release = {
            "tag_name": "v0.2.0",
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": filename,
                    "browser_download_url": "https://github.com/download/package.deb",
                },
                {
                    "name": "linux-notch_0.2.0_source.tar.gz",
                    "browser_download_url": "https://github.com/download/source.tar.gz",
                },
                {
                    "name": "SHA256SUMS",
                    "browser_download_url": "https://github.com/download/SHA256SUMS",
                },
            ],
        }
        finished = threading.Event()
        updates = []

        class ImmediateGLib:
            SOURCE_REMOVE = False

            @staticmethod
            def idle_add(callback, *args):
                return callback(*args)

        class Response(io.BytesIO):
            headers = {"Content-Length": str(len(payload))}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.close()

        with tempfile.TemporaryDirectory() as temporary:
            service = UpdateService(
                lambda *state: (
                    updates.append(state),
                    finished.set() if state[0] in {"downloaded", "error"} else None,
                ),
                install_mode="debian",
                cache_dir=temporary,
            )
            service._glib = ImmediateGLib
            service.available_version = "0.2.0"
            service.state = "available"
            with (
                patch("linux_notch.services.updater._fetch_json", return_value=release),
                patch(
                    "linux_notch.services.updater._download_bytes",
                    return_value=f"{digest}  {filename}\n".encode("ascii"),
                ),
                patch(
                    "linux_notch.services.updater._open_url",
                    return_value=Response(payload),
                ),
            ):
                service.start_download()
                self.assertTrue(finished.wait(2))

            update_dir = Path(temporary) / "updates"
            self.assertEqual((update_dir / filename).read_bytes(), payload)
            pending = json.loads(
                (update_dir / "pending.json").read_text(encoding="utf-8"))
            self.assertEqual(pending["sha256"], digest)
            self.assertEqual(pending["version"], "0.2.0")
            self.assertEqual(updates[-1][0], "downloaded")

    def test_version_comparison_accepts_only_stable_three_part_versions(self):
        self.assertEqual(version_tuple("0.12.3"), (0, 12, 3))
        self.assertEqual(version_tuple("v1.0.0"), (1, 0, 0))
        self.assertIsNone(version_tuple("1.2"))
        self.assertIsNone(version_tuple("1.2.3-beta"))
        self.assertIsNone(version_tuple("../1.2.3"))
        self.assertIsNone(version_tuple(None))

    def test_install_mode_is_detected_from_installed_module_path(self):
        self.assertEqual(
            installed_mode("/usr/local/lib/linux-notch/linux_notch/app.py"),
            "source",
        )
        self.assertEqual(
            installed_mode("/usr/lib/linux-notch/linux_notch/app.py"),
            "debian",
        )
        self.assertIsNone(installed_mode("/tmp/linux-notch/linux_notch/app.py"))

    def test_release_requires_all_platform_artifacts_and_https_github_urls(self):
        version = "0.2.0"
        release = {
            "tag_name": "v0.2.0",
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": f"linux-notch_{version}_all.deb",
                    "browser_download_url": "https://github.com/download/package.deb",
                },
                {
                    "name": f"linux-notch_{version}_source.tar.gz",
                    "browser_download_url": "https://github.com/download/source.tar.gz",
                },
                {
                    "name": "SHA256SUMS",
                    "browser_download_url": "https://github.com/download/SHA256SUMS",
                },
            ],
        }
        self.assertEqual(_release_version(release), version)
        assets = _release_artifacts(release, version)
        self.assertEqual(
            set(assets),
            {"debian_artifact", "source_artifact", "checksums"},
        )
        release["assets"].pop()
        with self.assertRaisesRegex(ValueError, "missing required assets"):
            _release_artifacts(release, version)

    def test_checksum_file_must_list_exact_asset_name(self):
        payload = b"release artifact"
        digest = hashlib.sha256(payload).hexdigest()
        checksums = f"{digest}  linux-notch_0.2.0_all.deb\n".encode("ascii")
        self.assertEqual(
            _checksum_for_asset(checksums, "linux-notch_0.2.0_all.deb"),
            digest,
        )
        with self.assertRaisesRegex(ValueError, "does not list"):
            _checksum_for_asset(checksums, "different.deb")

    def test_release_download_urls_reject_non_github_hosts_and_plain_http(self):
        for url in (
            "http://github.com/releases/file",
            "https://example.com/releases/file",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _validate_github_url(url)

    def test_pending_metadata_with_wrong_types_is_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache_dir = Path(temporary)
            update_dir = cache_dir / "updates"
            update_dir.mkdir()
            (update_dir / "package.deb").write_bytes(b"staged")
            (update_dir / "pending.json").write_text(json.dumps({
                "mode": "source",
                "version": "0.2.0",
                "filename": "package.deb",
                "sha256": [],
            }))
            service = UpdateService(
                lambda *_: None,
                install_mode="source",
                cache_dir=cache_dir,
            )
            self.assertIsNone(service._read_pending())

    def test_safe_source_extraction_creates_destination_and_checks_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "source.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                directory = tarfile.TarInfo("linux-notch-0.2.0")
                directory.type = tarfile.DIRTYPE
                archive.addfile(directory)
                installer = b"#!/bin/sh\n"
                file_info = tarfile.TarInfo(
                    "linux-notch-0.2.0/packaging/install.sh")
                file_info.size = len(installer)
                archive.addfile(file_info, io.BytesIO(installer))
            extracted = _safe_extract_source(
                archive_path, root / "extracted", "0.2.0")
            self.assertEqual(
                (extracted / "packaging" / "install.sh").read_bytes(),
                installer,
            )

    def test_source_extraction_rejects_paths_outside_release_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "unsafe.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                member = tarfile.TarInfo(
                    "linux-notch-0.2.0/../../outside")
                member.size = 0
                archive.addfile(member, io.BytesIO())
            with self.assertRaisesRegex(ValueError, "unsafe path"):
                _safe_extract_source(
                    archive_path, root / "extracted", "0.2.0")


if __name__ == "__main__":
    unittest.main()
