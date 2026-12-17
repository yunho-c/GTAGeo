"""Exercise archive publication without mounting an atlas volume or using SSH."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import augmentation_storage as storage


class AugmentationStorageTest(unittest.TestCase):
    key = "station-00001/0630-foggy"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        source = Path(temp.name)
        self.base = source / "archive"
        self.files = {name: source / name for name in storage.FILES}
        for name, path in self.files.items():
            path.write_bytes(name.encode() + bytes(range(256)))
        mount = patch.object(storage, "root", return_value=self.base)
        mount.start()
        self.addCleanup(mount.stop)

    def test_repeat_upload_and_audit(self):
        receipt = storage.send(storage.LOCAL, self.key, self.files)
        self.assertEqual(receipt, storage.send(storage.LOCAL, self.key, self.files))
        self.assertEqual(set(receipt["sha256"]), set(storage.FILES))
        entries = {self.key: receipt["sha256"]}
        self.assertEqual([], storage.audit(storage.LOCAL, entries))
        (self.base / self.key / "range_m.exr").write_bytes(b"bad")
        self.assertEqual([self.key], storage.audit(storage.LOCAL, entries))

    def test_preserve_existing_pair(self):
        original = storage.send(storage.LOCAL, self.key, self.files)
        with self.assertRaises(FileExistsError):
            storage.send(storage.LOCAL, self.key, self.files, probe=True)
        self.files["panorama.jpg"].write_bytes(b"different")
        with self.assertRaises(ValueError):
            storage.send(storage.LOCAL, self.key, self.files)
        storage.verify(self.base / self.key, original["sha256"])

    def test_failed_write_does_not_publish(self):
        with patch.object(storage.os, "fsync", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                storage.send(storage.LOCAL, self.key, self.files)
        self.assertFalse((self.base / self.key).exists())
        self.assertEqual([], list(self.base.rglob(".upload-*")))

    def test_probe_and_relative_path_guard(self):
        storage.send(storage.LOCAL, self.key, self.files, probe=True)
        self.assertFalse((self.base / self.key).exists())
        with self.assertRaises(ValueError):
            storage.send(storage.LOCAL, "../outside", self.files)
