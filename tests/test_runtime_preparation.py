"""Fail closed on invalid runtime downloads before replacing installed tools."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prepare_runtime import ALLOWED, RuntimeSourceUnavailable, digest, prepare, remember, verify


class RuntimePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # Never touch the real per-user build cache.
        self.user_cache = self.root / "user-cache"
        environment = patch.dict(os.environ, {"VD_BUILD_CACHE": str(self.user_cache)})
        environment.start()
        self.addCleanup(environment.stop)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.records = []
        self.old = {}
        for path in sorted(ALLOWED):
            name = Path(path).stem
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"old " + name.encode())
            self.old[path] = target.read_bytes()
            content = b"new " + name.encode()
            archive = self.cache / (name + ".zip")
            member = name + "/" + name + ".exe"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr(member, content)
            checksum = digest(archive)
            archive.rename(self.cache / (checksum + ".zip"))
            self.contents = getattr(self, "contents", {})
            self.contents[name] = content
            self.records.append({"name": name, "path": path, "archive_member": member,
                                 "sha256": hashlib.sha256(content).hexdigest(),
                                 "archive_sha256": checksum, "source_url": "https://example.test/unused.zip"})

    def write_manifest(self):
        (self.root / "vendor/runtime-manifest.json").write_text(json.dumps({"files": self.records}), encoding="utf-8")

    def assert_preserved(self):
        self.assertEqual({p: (self.root / p).read_bytes() for p in ALLOWED}, self.old)

    def test_bad_later_member_preserves_every_existing_tool(self):
        self.records[-1]["sha256"] = "0" * 64
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Executable checksum mismatch"):
            prepare(self.root, self.cache)
        self.assert_preserved()

    def test_bad_archive_is_not_used(self):
        (self.cache / (self.records[0]["archive_sha256"] + ".zip")).write_bytes(b"invalid")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Cached archive checksum mismatch"):
            prepare(self.root, self.cache)
        self.assert_preserved()

    def test_destination_traversal_is_rejected(self):
        self.records[0]["path"] = "vendor/../../escape.exe"
        self.write_manifest()
        with self.assertRaises(ValueError):
            prepare(self.root, self.cache)
        self.assert_preserved()

    def test_valid_update_preserves_backup_and_never_executes_tools(self):
        self.write_manifest()
        prepare(self.root, self.cache)
        for item in self.records:
            self.assertEqual(digest(self.root / item["path"]), item["sha256"])
        backups = list((self.root / "local/runtime-backups").iterdir())
        self.assertEqual(len(backups), 1)
        for path, content in self.old.items():
            self.assertEqual((backups[0] / path).read_bytes(), content)


    def offline(self, url, timeout):
        self.requested.append(url)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    def remove_archives(self):
        for path in self.cache.glob("*.zip"):
            path.unlink()

    def test_vanished_upstream_build_reports_how_to_recover_and_changes_nothing(self):
        self.write_manifest()
        self.remove_archives()
        self.requested = []
        with self.assertRaises(RuntimeSourceUnavailable) as caught:
            prepare(self.root, self.cache, opener=self.offline)
        message = str(caught.exception)
        self.assertIn("HTTP 404", message)
        self.assertIn("--import-from", message)
        self.assertEqual(len(self.requested), 3)
        self.assert_preserved()

    def test_mirror_is_used_when_the_pinned_url_is_gone(self):
        archives = {path.name: path.read_bytes() for path in self.cache.glob("*.zip")}
        for item in self.records:
            item["mirror_urls"] = ["https://mirror.example.test/" + item["archive_sha256"] + ".zip"]
        self.write_manifest()
        self.remove_archives()
        self.requested = []

        def opener(url, timeout):
            self.requested.append(url)
            if url.startswith("https://mirror.example.test/"):
                return io.BytesIO(archives[url.rsplit("/", 1)[1]])
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        prepare(self.root, self.cache, opener=opener)
        verify(self.root)
        self.assertTrue(any(url.startswith("https://mirror.") for url in self.requested))

    def test_previous_release_zip_restores_exact_tools_without_network(self):
        self.write_manifest()
        self.remove_archives()
        release = self.root / "VideoDownloader-0.1.9-win-x64.zip"
        with zipfile.ZipFile(release, "w") as archive:
            archive.writestr("VideoDownloader/_internal/tools/ffmpeg.exe", b"tampered")
            for name, content in self.contents.items():
                archive.writestr(f"VideoDownloader/_internal/tools/{name}.exe", content)
        self.requested = []
        origins = prepare(self.root, self.cache, imports=[release], download=False, opener=self.offline)
        verify(self.root)
        self.assertEqual(self.requested, [])
        self.assertTrue(all(origin.startswith("import ") for origin in origins.values()))

    def test_tampered_import_is_never_used(self):
        self.write_manifest()
        self.remove_archives()
        folder = self.root / "copied tools"
        folder.mkdir()
        for name in self.contents:
            (folder / f"{name}.exe").write_bytes(b"not the pinned build")
        with self.assertRaises(RuntimeSourceUnavailable):
            prepare(self.root, self.cache, imports=[folder], download=False)
        self.assert_preserved()

    def test_verified_tools_are_remembered_for_a_fresh_clone(self):
        self.write_manifest()
        prepare(self.root, self.cache)
        clone = self.root / "fresh clone"
        (clone / "vendor").mkdir(parents=True)
        (clone / "vendor/runtime-manifest.json").write_text(json.dumps({"files": self.records}), encoding="utf-8")
        self.remove_archives()
        self.requested = []
        origins = prepare(clone, opener=self.offline)
        verify(clone)
        self.assertEqual(self.requested, [])
        self.assertEqual(set(origins.values()), {"cache"})
        _, kept = remember(clone)
        self.assertEqual(sorted(kept), sorted(self.contents))


if __name__ == "__main__":
    unittest.main()
