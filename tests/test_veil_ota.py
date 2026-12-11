import hashlib
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
import zipfile

from app import veil_ota as ota


class UpdateTests(unittest.TestCase):
    def test_manifest_policy(self):
        release = ota.Release("9.0.0", "a" * 64)
        item = dict(version=release.version, sha256=release.sha256, url=release.url, manual_install=False)
        self.assertEqual(ota.parse_release({"veil_windows": item}), release)
        self.assertIsNone(ota.parse_release({"veil_windows": {"version": "2.0.1"}, "windows": item}))
        for invalid in [dict(url="https://example.com/VEIL.zip"), dict(sha256=""), dict(manual_install=True)]:
            with self.assertRaises(ValueError):
                ota.parse_release({"veil_windows": item | invalid})

    def test_integrity_and_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "release.zip"
            out = path.parent / "stage"
            for bad in ["VEIL/bin/../../oops", "VEIL/bin/test:stream", "VEIL/_internal/x\\..\\oops",
                        "VEIL/bin/CON", "VEIL/bin/sing-BOX.exe", None]:
                with zipfile.ZipFile(path, "w") as archive:
                    for part in ota.REQUIRED:
                        archive.writestr("VEIL/" + part, "file")
                    if bad:
                        archive.writestr(bad, "bad")
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    ota.extract_verified(path, out, "bad")
                if bad:
                    with self.assertRaises(ValueError):
                        ota.extract_verified(path, out, digest)
                    self.assertFalse(out.exists())
                else:
                    ota.extract_verified(path, out, digest)
                    self.assertTrue((out / "VEIL.exe").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_apply_and_rollback_on_failed_check(self):
        # Use the actual file operations with fake packages and no EXE launch.
        stub = """
function Start-Process {
    param($FilePath, $WorkingDirectory, [switch]$PassThru, $ArgumentList)
    if ($PassThru) {
        if ($env:FAIL_VERIFY -eq 'yes') { throw 'test failure' }
        Set-Content -LiteralPath (Join-Path $WorkingDirectory 'verification.json') -Value 'ok'
        $checkResult = [pscustomobject]@{ExitCode=0}
        $checkResult | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { return $true }
        return $checkResult
    }
}
"""
        for failure in ("yes", "no"):
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "VEIL test"
                work = root / ".veil-update-test"
                (work / "previous/bin").mkdir(parents=True)
                for base, content in ((root, "old"), (work / "new", "new")):
                    for part in ota.REQUIRED:
                        path = base / part
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(content)
                (root / "bin/other.txt").write_text("keep")
                env = dict(os.environ, VEIL_INSTALL=str(root), VEIL_STAGE=str(work),
                           VEIL_WAIT="2147483647", FAIL_VERIFY=failure)
                subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", stub + ota.APPLY],
                               check=True, env=env, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
                for part in ota.REQUIRED:
                    self.assertEqual((root / part).read_text(), "old" if failure == "yes" else "new")
                self.assertEqual((root / "bin/other.txt").read_text(), "keep")
                self.assertEqual((work / "error.txt").exists(), failure == "yes")
