"""Files whose bytes are pinned by hash must survive any Git checkout unchanged.

With core.autocrlf=true, Git used to rewrite the font license to CRLF on checkout,
and the release build stopped with "Bundled font provenance mismatch". These tests
catch that at test time instead of at the end of a build.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECHECKOUT = ("re-check out with: git rm -r --cached -q assets/fonts vendor && git checkout -- assets/fonts vendor")


class SourceIntegrityTests(unittest.TestCase):
    def test_bundled_font_files_match_their_pinned_hashes(self):
        font_root = ROOT / "assets/fonts/pretendard"
        manifest = json.loads((font_root / "manifest.json").read_text(encoding="utf-8"))
        files = [entry for entry in manifest["files"]]
        self.assertTrue(any(entry["file"] == "OFL.txt" for entry in files))
        for entry in files:
            with self.subTest(file=entry["file"]):
                data = (font_root / entry["file"]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"],
                                 f"{entry['file']} changed (line endings converted?); {RECHECKOUT}")

    def test_git_never_converts_pinned_files(self):
        rules = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
        self.assertIn("assets/fonts/** -text", rules)
        self.assertIn("vendor/** -text", rules)
        git = shutil.which("git")
        if not git or not (ROOT / ".git").exists():
            self.skipTest("not a Git checkout")
        paths = ["assets/fonts/pretendard/OFL.txt", "assets/fonts/pretendard/manifest.json", "vendor/runtime-manifest.json"]
        output = subprocess.run([git, "check-attr", "text", "--", *paths], cwd=ROOT, capture_output=True,
                                text=True, check=True).stdout.splitlines()
        self.assertEqual([line.rsplit(": ", 1)[1] for line in output], ["unset"] * len(paths), output)


if __name__ == "__main__":
    unittest.main()
