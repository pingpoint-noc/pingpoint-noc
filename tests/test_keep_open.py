"""Without a held connection SQLite rebuilds the WAL files on every open: constant disk writes at rest."""

import tempfile
import unittest
from pathlib import Path

from storage import create_repository


class KeepOpenTest(unittest.TestCase):
    def test_wal_files_survive_between_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "noc.db"
            shm = Path(str(db) + "-shm")
            repo = create_repository("sqlite", db)
            repo.init_storage()
            self.assertFalse(shm.exists())  # the last close removes it
            repo.keep_open()
            try:
                repo.ensure_device("d1", "Device", "192.0.2.1")
                repo.get_device_status("d1")
                self.assertTrue(shm.exists())
            finally:
                repo.release()
            self.assertFalse(shm.exists())


if __name__ == "__main__":
    unittest.main()
