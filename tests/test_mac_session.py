"""Exercise publication with disposable files, without touching the installed Mac app."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


@unittest.skipIf(sys.platform == "win32", "macOS publication uses advisory locks")
class MacSessionTests(unittest.TestCase):
    def setUp(self):
        from scripts import mac_session

        self.release = mac_session
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stage = self.out / "assemble-test"
        self.stage.mkdir()
        for base, tag in [(self.out, "active"), (self.stage, "new")]:
            (base / mac_session.APP / "Contents").mkdir(parents=True)
            (base / mac_session.APP / "Contents" / "marker").write_text(tag)
            for name in mac_session.RELEASE:
                (base / name).write_text(tag)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.boot = self.enterContext(patch.object(mac_session, "boot_session", return_value="1" * 32))
        self.enterContext(patch.object(mac_session.subprocess, "run"))
        self.identity = self.enterContext(
            patch.object(
                mac_session.subprocess,
                "check_output",
                return_value="Identifier=dev.doppio.companion\nCDHash=" + "a" * 40,
            )
        )

    def check_active(self, expected):
        self.assertEqual((self.out / self.release.APP / "Contents" / "marker").read_text(), expected)
        for name in self.release.RELEASE:
            self.assertEqual((self.out / name).read_text(), expected)

    def test_identity_defaults_only_for_new_or_ad_hoc_app(self):
        self.assertEqual(self.release.signing_identity(self.stage / "fresh"), "-")
        self.identity.return_value += "\nSignature=adhoc"
        self.assertEqual(self.release.signing_identity(self.out), "-")
        self.identity.return_value = "Identifier=some.other.app\nCDHash=" + "a" * 40
        with self.assertRaises(ValueError):
            self.release.signing_identity(self.out)

    def test_reuse_leaf_certificate_and_fail_closed_if_missing(self):
        import hashlib

        with self.assertRaises(FileNotFoundError):
            self.release.signing_identity(self.out)

        def extract(args, **kwargs):
            if "-d" in args:
                prefix = args[2].split("=", 1)[1]
                Path(prefix + "0").write_bytes(b"public certificate")
                Path(prefix + "1").write_bytes(b"issuer")

        self.release.subprocess.run.side_effect = extract
        expected = hashlib.sha1(b"public certificate", usedforsecurity=False).hexdigest().upper()
        self.assertEqual(self.release.signing_identity(self.out), expected)
        self.check_active("active")

    def test_pin_stages_even_an_ordinary_publish(self):
        self.release.update(self.out, "pin")
        self.release.update(self.out, "publish", self.stage)
        self.release.update(self.out, "check")
        self.check_active("active")
        self.assertFalse((self.stage / self.release.APP).exists())
        self.assertEqual((self.stage / "candidate-contents" / "marker").read_text(), "new")

    def test_candidate_never_replaces_active_app_even_without_a_pin(self):
        self.release.update(self.out, "candidate", self.stage)
        self.check_active("active")

    def test_changed_signature_or_missing_archive_prevents_publication(self):
        self.release.update(self.out, "pin")
        self.identity.return_value = self.identity.return_value.replace("a" * 40, "b" * 40)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.release.update(self.out, "publish", self.stage)
        self.check_active("active")
        self.identity.return_value = self.identity.return_value.replace("b" * 40, "a" * 40)
        (self.out / self.release.RELEASE[0]).unlink()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.release.update(self.out, "pin")

    def test_unreadable_boot_fails_closed_then_restart_releases_pin(self):
        self.release.update(self.out, "pin")
        self.boot.side_effect = OSError()
        with self.assertRaises(OSError):
            self.release.update(self.out, "publish", self.stage)
        self.check_active("active")
        self.boot.side_effect = None
        self.boot.return_value = "2" * 32
        self.release.update(self.out, "publish", self.stage)
        self.check_active("new")

    def test_explicit_unpin_does_not_swap_any_files(self):
        self.release.update(self.out, "pin")
        self.release.update(self.out, "unpin")
        self.check_active("active")
        self.release.update(self.out, "publish", self.stage)
        self.check_active("new")
