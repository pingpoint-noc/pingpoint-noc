"""The retention purge must not hold the write lock for long: the collectors push every few seconds and an agent gives up after 5 s."""

from pathlib import Path
import tempfile
import threading
import time
import unittest

from storage import create_repository

NOW = 2_000_000_000


class TestRetentionBatches(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = create_repository("sqlite", Path(self.temp_dir.name) / "t.db")
        self.repo.init_storage()
        self.repo.ensure_device("d", "d", "192.168.88.1")
        self.repo.PURGE_BATCH_ROWS = 100
        self.repo.PURGE_PAUSE_SECONDS = 0

    def tearDown(self):
        self.temp_dir.cleanup()

    def count(self, table):
        conn = self.repo.open_read()
        try:
            return conn.execute("SELECT COUNT(*) FROM %s;" % table).fetchone()[0]
        finally:
            conn.close()

    def seed(self, old_rows, new_rows):
        conn = self.repo.open_write()
        try:
            conn.execute("BEGIN;")
            for i in range(old_rows):
                conn.execute(
                    "INSERT INTO device_metrics (device_id, ts_utc, metric_name, label, value) VALUES ('d', ?, 'cpu', '', 1.0);",
                    (NOW - 40 * 86400 + i,),
                )
                conn.execute(
                    "INSERT INTO interface_samples (device_id, if_index, ts_utc, in_octets, out_octets) VALUES ('d', 1, ?, 1, 1);",
                    (NOW - 40 * 86400 + i,),
                )
            for i in range(new_rows):
                conn.execute(
                    "INSERT INTO device_metrics (device_id, ts_utc, metric_name, label, value) VALUES ('d', ?, 'cpu', '', 1.0);",
                    (NOW - 3600 + i,),
                )
            conn.execute("COMMIT;")
        finally:
            conn.close()

    def test_rows_older_than_the_window_go_in_several_batches_and_newer_ones_stay(self):
        self.seed(old_rows=1050, new_rows=30)
        self.repo.run_retention(NOW, retention_days=15)
        self.assertEqual(self.count("device_metrics"), 30)
        self.assertEqual(self.count("interface_samples"), 0)

    def test_the_purge_walks_the_time_index_not_the_whole_table(self):
        conn = self.repo.open_read()
        try:
            for table in ("device_metrics", "interface_samples"):
                plan = " ".join(
                    row[3] for row in conn.execute(
                        "EXPLAIN QUERY PLAN SELECT id FROM %s WHERE ts_utc < ? LIMIT 10;" % table, (NOW,)
                    )
                )
                self.assertIn("USING", plan, plan)
                self.assertIn("ts_utc<?", plan, plan)
        finally:
            conn.close()

    def test_a_collector_can_write_while_a_long_purge_is_running(self):
        self.repo.PURGE_PAUSE_SECONDS = 0.01
        self.seed(old_rows=3000, new_rows=0)
        waits = []
        stop = threading.Event()

        def collector():
            while not stop.is_set():
                started = time.monotonic()
                self.repo.record_device_metrics("d", NOW, {"cpu_load_pct": 5.0})
                waits.append(time.monotonic() - started)
                time.sleep(0.005)

        worker = threading.Thread(target=collector)
        worker.start()
        try:
            self.repo.run_retention(NOW, retention_days=15)
        finally:
            stop.set()
            worker.join()
        self.assertGreater(len(waits), 5)
        self.assertLess(max(waits), 1.0)


if __name__ == "__main__":
    unittest.main()
