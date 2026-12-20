"""Exercise template trust and activation with a disposable publisher key."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from core.report import template_store as store, unified
from core.report.project import encode


class SignedTemplateTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        cls.der = cls.key.public_key().public_bytes(serialization.Encoding.DER,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)

    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.cache = base / "cache"
        self.handoff = base / "handoff"
        self.handoff.mkdir()
        self.key_file = base / "publisher.der"
        self.key_file.write_bytes(self.der)
        self.approved = self.enterContext(patch.object(unified, "validate_runtime", return_value=None))

    def enroll(self):
        store.enroll(self.cache, self.key_file, sha256(self.der).hexdigest(), self.handoff)

    def release(self, version, *, bad_signature=False, extra=None, payload=None, ui_version="v6.0"):
        name = f"DPTK-NAS-UI-v{version}"
        path = self.handoff / f"{name}.zip"
        with ZipFile(path, "w") as archive:
            for member in store.MEMBERS:
                archive.writestr(f"offline/{member}", payload or f"synthetic {member}")
            if extra:
                archive.writestr(extra, "synthetic extra")
        data = path.read_bytes()
        manifest = encode(dict(schema=1, package_version=version, website_version=6, ui_version=ui_version,
                               zip=path.name, bytes=len(data), sha256=sha256(data).hexdigest(),
                               site_app_sha256="a"*64, changes=["Synthetic template update"]))
        signature = self.key.sign(manifest, padding.PKCS1v15(), hashes.SHA256())
        if bad_signature:
            signature = bytes([signature[0] ^ 1]) + signature[1:]
        (self.handoff / f"{name}.json.sig").write_bytes(signature)
        (self.handoff / "latest.json").write_bytes(manifest)
        return path

    def active(self):
        return [release.version for release, _ in store.cached_templates(self.cache)]

    def test_pin_is_required_and_enrollment_verifies_the_expected_fingerprint(self):
        self.release(18)
        (self.handoff / store.KEY_NAME).write_bytes(self.der)
        self.assertEqual(store.sync(self.cache)["status"], "not_enrolled")
        self.assertFalse(self.cache.exists())
        with self.assertRaisesRegex(store.Rejected, "fingerprint"):
            store.enroll(self.cache, self.key_file, "f"*64, self.handoff)
        self.assertFalse(self.cache.exists())
        self.enroll()
        self.enroll()
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        self.assertEqual(self.active(), [18])

    def test_bad_signatures_incompatible_content_and_partial_download_keep_previous(self):
        self.enroll()
        self.release(18)
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        before = (self.cache / "state.json").read_bytes()
        bad = self.release(19, bad_signature=True)
        with patch.object(store, "_archive_bytes", side_effect=AssertionError("Untrusted archive was read")):
            self.assertEqual(store.sync(self.cache)["status"], "rejected")
        self.release(19, extra="offline/../escape")
        self.assertEqual(store.sync(self.cache)["status"], "rejected")
        self.release(19)
        self.approved.side_effect = ValueError("Missing renderer hook")
        self.assertEqual(store.sync(self.cache)["status"], "rejected")
        self.approved.side_effect = None
        bad.write_bytes(bad.read_bytes()[:-1])
        self.assertEqual(store.sync(self.cache)["status"], "rejected")
        bad.unlink()
        self.assertEqual(store.sync(self.cache)["status"], "unavailable")
        self.assertEqual((self.cache / "state.json").read_bytes(), before)
        self.assertEqual(self.active(), [18])

    def test_failed_browser_probe_reports_the_current_interface(self):
        self.enroll()
        self.release(18)
        self.assertEqual(store.sync(self.cache)["ui_version"], "v6.0")
        self.release(19, ui_version="v6.1")
        with patch.object(unified, "validate_runtime", return_value=None):
            def fail(_resources):
                raise ValueError("Synthetic browser error")

            result = store.sync(self.cache, probe=fail)
        self.assertEqual(result, dict(status="rejected", package_version=18,
                                      website_version=6, ui_version="v6.0"))

    def test_concurrent_workers_install_each_release_once(self):
        self.enroll()
        self.release(18)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(store.sync, [self.cache, self.cache]))
        self.assertEqual(sorted(result["status"] for result in outcomes), ["installed", "up_to_date"])
        self.assertEqual(self.active(), [18])

    def test_same_version_is_idempotent_old_versions_are_rejected_and_rollback_pauses(self):
        self.enroll()
        self.release(18)
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        timestamp = (self.cache / "state.json").stat().st_mtime_ns
        self.assertEqual(store.sync(self.cache)["status"], "up_to_date")
        self.assertEqual((self.cache / "state.json").stat().st_mtime_ns, timestamp)
        self.release(18, payload="Changed under the same version")
        self.assertEqual(store.sync(self.cache)["status"], "rollback_rejected")
        self.release(19)
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        self.release(17)
        self.assertEqual(store.sync(self.cache)["status"], "rollback_rejected")
        self.assertEqual(self.active(), [19, 18])
        store.select_previous(self.cache)
        self.assertEqual(self.active(), [18])
        self.assertEqual(store.sync(self.cache)["status"], "paused")
        store.select_previous(self.cache, resume=True)
        self.assertEqual(store.sync(self.cache)["status"], "rollback_rejected")

    def test_atomic_selection_and_local_integrity(self):
        from core.report import project

        self.enroll()
        self.release(18)
        store.sync(self.cache)
        self.release(19)
        write = project.write

        def interrupted(path, data, **kwargs):
            if path.name == "state.json":
                raise OSError("Interrupted activation")
            return write(path, data, **kwargs)

        with patch.object(project, "write", side_effect=interrupted):
            self.assertEqual(store.sync(self.cache)["status"], "rejected")
        self.assertEqual(self.active(), [18])
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        archive = next((self.cache / "v19").glob("*.zip"))
        archive.write_bytes(b"Corrupted cache")
        self.assertEqual(self.active(), [18])
        self.assertEqual(store.sync(self.cache)["status"], "installed")
        self.assertEqual(self.active(), [19, 18])

    def test_actual_adapter_rejects_incompatible_runtime(self):
        self.enroll()
        self.release(18)
        with patch.object(unified, "validate_runtime", wraps=VALIDATE_RUNTIME):
            self.assertEqual(store.sync(self.cache)["status"], "rejected")
        self.assertEqual(self.active(), [])


VALIDATE_RUNTIME = unified.validate_runtime
