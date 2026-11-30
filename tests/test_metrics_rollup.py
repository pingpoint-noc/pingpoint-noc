"""Hourly summaries of device_metrics: exact against the raw rows, incremental, used for long ranges only, expired with the rest."""

import math
import os
import sqlite3
import tempfile
import unittest

from maintenance import retention
from storage import create_repository
from storage.migrations import latest_version

HOUR = 3600
DAY = 86400
# a whole hour boundary, so the expected sums are easy to count
NOW = 1_800_000_000 // HOUR * HOUR + 1800


class RollupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "noc.db")
        self.repo = create_repository("sqlite", self.db)
        self.repo.init_storage()
        self.repo.ensure_device("d1", "d1", "10.0.0.1", has_snmp=1)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, label, start, count, step, fn):
        conn = sqlite3.connect(self.db)
        try:
            conn.executemany(
                "INSERT INTO device_metrics (device_id, ts_utc, metric_name, label, value) VALUES ('d1', ?, ?, ?, ?);",
                [(start + i * step, name, label, fn(i)) for i in range(count)],
            )
            conn.commit()
        finally:
            conn.close()

    def hourly(self, where="1 = 1"):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(
                "SELECT label, hour_utc, n, sum_value, min_value, max_value FROM device_metrics_hourly WHERE " + where +
                " ORDER BY label, hour_utc;").fetchall()
        finally:
            conn.close()

    def delete_raw(self, before):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("DELETE FROM device_metrics WHERE ts_utc < ?;", (before,))
            conn.commit()
        finally:
            conn.close()


class RollupWriteTest(RollupBase):
    def test_the_schema_has_the_summary_table_at_the_latest_version(self):
        self.assertGreaterEqual(latest_version(), 7)
        self.assertEqual(self.hourly(), [])

    def test_each_complete_hour_gets_count_sum_min_and_max_per_label(self):
        start = NOW - 3 * HOUR - 1800  # 3.5 hours of samples every minute, value = minute index
        self.write("cpu_load_pct", "", start, 210, 60, lambda i: float(i))
        self.write("disk_used_pct", "/", start, 210, 60, lambda i: 50.0)
        self.assertEqual(self.repo.rollup_metrics_hourly(NOW), 2)
        rows = self.hourly("label = ''")
        # only complete hours are summarised: the hour in progress (NOW is half way through it) is left for the next run
        boundary = NOW // HOUR * HOUR
        self.assertEqual(max(r[1] for r in rows), boundary - HOUR)
        self.assertEqual(len(rows), 3, "data runs from B-3h to B+30min: three complete hours, the last 30 minutes are still in progress")
        for label, hour, n, total, low, high in rows:
            expected = [i for i in range(210) if hour <= start + i * 60 < hour + HOUR]
            self.assertEqual(n, len(expected))
            self.assertAlmostEqual(total, float(sum(expected)))
            self.assertEqual(low, float(min(expected)))
            self.assertEqual(high, float(max(expected)))
        self.assertEqual({r[0] for r in self.hourly()}, {"", "/"})

    def test_it_is_idempotent_and_only_adds_the_new_hours_next_time(self):
        self.write("cpu_load_pct", "", NOW - 5 * HOUR, 300, 60, lambda i: 10.0)
        self.repo.rollup_metrics_hourly(NOW)
        first = self.hourly()
        self.repo.rollup_metrics_hourly(NOW)
        self.assertEqual(self.hourly(), first)
        # two more hours of data and the clock moves on: new rows appear, the old ones stay as they were
        self.write("cpu_load_pct", "", NOW, 120, 60, lambda i: 30.0)
        self.repo.rollup_metrics_hourly(NOW + 2 * HOUR)
        later = self.hourly()
        self.assertGreater(len(later), len(first))
        self.assertEqual(later[: len(first) - 1], first[: len(first) - 1])

    def test_a_late_sample_in_the_last_summarised_hour_is_picked_up(self):
        self.write("cpu_load_pct", "", NOW - 3 * HOUR, 120, 60, lambda i: 10.0)
        self.repo.rollup_metrics_hourly(NOW)
        before = self.hourly()[-1]
        self.write("cpu_load_pct", "", NOW - HOUR - 600, 1, 60, lambda i: 99.0)  # arrives after the hour was summarised
        self.repo.rollup_metrics_hourly(NOW + HOUR)
        after = [r for r in self.hourly() if r[1] == before[1]][0]
        self.assertEqual(after[2], before[2] + 1)
        self.assertEqual(after[5], 99.0)

    def test_an_empty_database_summarises_nothing(self):
        self.assertEqual(self.repo.rollup_metrics_hourly(NOW), 0)


class RollupReadTest(RollupBase):
    def seed_week(self):
        start = NOW - 7 * DAY
        # a slow wave plus a trend, one sample a minute for a week (10 080 rows)
        self.write("cpu_load_pct", "", start, 7 * 24 * 60, 60, lambda i: 50 + 30 * math.sin(i / 900.0) + i / 10080.0)
        return start

    def test_a_week_in_48_slices_matches_the_raw_rows(self):
        start = self.seed_week()
        raw = self.repo.get_device_metrics_buckets("d1", "cpu_load_pct", start, NOW, 48)
        self.repo.rollup_metrics_hourly(NOW)
        rolled = self.repo.get_device_metrics_buckets("d1", "cpu_load_pct", start, NOW, 48)
        self.assertEqual(len(rolled), len(raw))
        for a, b in zip(raw, rolled):
            self.assertAlmostEqual(a["value"], b["value"], delta=1.0)
        self.assertEqual(rolled[-1]["label"], "")

    def test_long_ranges_read_the_summaries_not_the_raw_rows(self):
        start = self.seed_week()
        self.repo.rollup_metrics_hourly(NOW)
        # lose the raw rows of the first five days (the size cap does this): the summaries still draw them
        self.delete_raw(NOW - 2 * DAY)
        rolled = self.repo.get_device_metrics_buckets("d1", "cpu_load_pct", start, NOW, 48)
        self.assertGreaterEqual(len(rolled), 40)
        self.assertLess(rolled[0]["ts_utc"], NOW - 5 * DAY)

    def test_short_ranges_keep_using_the_raw_rows(self):
        self.seed_week()
        self.repo.rollup_metrics_hourly(NOW)
        self.delete_raw(NOW - 2 * HOUR)
        # 24 h in 120 slices is 12 minutes a slice: raw only, so only the last two hours are left
        points = self.repo.get_device_metrics_buckets("d1", "cpu_load_pct", NOW - DAY, NOW, 120)
        self.assertTrue(points)
        self.assertGreaterEqual(points[0]["ts_utc"], NOW - 2 * HOUR)

    def test_without_summaries_nothing_changes(self):
        start = self.seed_week()
        points = self.repo.get_device_metrics_buckets("d1", "cpu_load_pct", start, NOW, 48)
        self.assertEqual(len(points), 48)

    def test_a_sparse_metric_keeps_its_raw_samples(self):
        # fewer samples than slices: the raw samples come back as they are, with or without summaries
        self.write("uptime_seconds", "", NOW - 6 * DAY, 10, HOUR * 5, lambda i: float(i))
        self.repo.rollup_metrics_hourly(NOW)
        points = self.repo.get_device_metrics_buckets("d1", "uptime_seconds", NOW - 7 * DAY, NOW, 48)
        self.assertEqual([p["value"] for p in points], [float(i) for i in range(10)])

    def test_labels_stay_apart(self):
        start = NOW - 7 * DAY
        self.write("disk_used_pct", "/", start, 7 * 24 * 12, 300, lambda i: 40.0)
        self.write("disk_used_pct", "/data", start, 7 * 24 * 12, 300, lambda i: 80.0)
        self.repo.rollup_metrics_hourly(NOW)
        points = self.repo.get_device_metrics_buckets("d1", "disk_used_pct", start, NOW, 48)
        by_label = {}
        for p in points:
            by_label.setdefault(p["label"], set()).add(round(p["value"], 3))
        self.assertEqual(by_label, {"/": {40.0}, "/data": {80.0}})


class RollupRetentionTest(RollupBase):
    def test_summaries_expire_with_the_raw_rows(self):
        self.write("cpu_load_pct", "", NOW - 20 * DAY, 20 * 24 * 12, 300, lambda i: 10.0)
        self.repo.rollup_metrics_hourly(NOW)
        self.assertTrue(self.hourly("hour_utc < %d" % (NOW - 15 * DAY)))
        self.repo.run_retention(NOW, retention_days=15)
        self.assertEqual(self.hourly("hour_utc < %d" % (NOW - 15 * DAY)), [])
        self.assertTrue(self.hourly())

    def test_the_job_summarises_before_it_purges_and_survives_a_failing_rollup(self):
        self.write("cpu_load_pct", "", NOW - 3 * HOUR, 120, 60, lambda i: 10.0)
        self.repo.ensure_device(retention.HOST_DEVICE_ID, "host", "127.0.0.1", device_type="platform")
        self.assertTrue(retention.run_job(self.repo, NOW, 15))
        self.assertTrue(self.hourly())

        class Broken:
            def __init__(self, inner):
                self.inner = inner

            def rollup_metrics_hourly(self, now_ts):
                raise RuntimeError("disk full")

            def __getattr__(self, name):
                return getattr(self.inner, name)

        self.assertTrue(retention.run_job(Broken(self.repo), NOW, 15), "a failing summary must never fail the retention run")


if __name__ == "__main__":
    unittest.main()
