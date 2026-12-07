"""Tests for syslog burst alert rule syslog_burst (L2 §10.1)."""

import unittest
from pathlib import Path
import tempfile

from storage.sqlite_backend import SQLiteRepository
from alerts.engine import evaluate_syslog_burst_rule
from alerts.notify import KNOWN_RULE_IDS


class TestSyslogBurstAlert(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_burst.db"
        self.repo = SQLiteRepository(self.db_path)
        self.repo.init_storage()
        self.device_id = "node-192-168-88-96"
        self.repo.ensure_device(
            device_id=self.device_id,
            name="Client 1",
            ip="192.168.88.96",
            device_type="linux",
            has_syslog=1,
        )
        # a source that has been around for a long time (a brand-new one is still learning its rate)
        self.repo.insert_syslog_events([{"device_id": self.device_id, "ts_utc": 1, "facility": "daemon", "severity": "info", "program": "old", "msg": "old"}])

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_syslog_burst_rule_is_in_known_rule_ids(self):
        self.assertIn("syslog_burst", KNOWN_RULE_IDS)

    def burst(self, messages, now_ts=1700000000):
        self.repo.insert_syslog_events([
            {"device_id": self.device_id, "ts_utc": now_ts - (i % 50), "facility": "kern", "severity": "notice",
             "program": "kernel", "msg": text} for i, text in enumerate(messages)])
        evaluate_syslog_burst_rule(repo=self.repo, device_id=self.device_id, now_ts=now_ts, burst_threshold=50, burst_window_seconds=60)
        return self.repo.list_alerts(device_id=self.device_id, status="firing")

    def test_the_alert_names_the_message_that_floods_the_log(self):
        flood = ['audit: type=1400 apparmor="DENIED" pid=%d comm="rsyslogd"' % (1000 + i) for i in range(45)]
        other = ["eth0: link is up (%d)" % i for i in range(15)]
        alerts = self.burst(flood + other)
        self.assertEqual(len(alerts), 1)
        self.assertIn('Most repeated (45 of 60, 75%): "audit: type=N apparmor="DENIED" pid=N comm="rsyslogd""', alerts[0]["message"])

    def test_session_housekeeping_is_not_a_burst(self):
        """An administrator or a script opening many ssh/sudo/`pct exec` sessions writes pam, logind and scope lines."""
        sessions = []
        for i in range(30):
            sessions.append("pam_unix(sshd:session): session opened for user root(uid=0) by (uid=0)")
            sessions.append("pam_unix(sudo:session): session closed for user root")
            sessions.append("systemd-logind[612]: New session %d of user root." % i)
            sessions.append("Started session-%d.scope - Session %d of User root." % (i, i))
        self.assertEqual(self.burst(sessions), [])

    def ssh_login_lifecycle(self, n):
        """What one ssh login of root writes on a Debian/Proxmox host, as seen in the log of a hypervisor (about 35 lines)."""
        return [
            "Accepted publickey for root from 192.0.2.7 port %d ssh2: ED25519 SHA256:abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG" % (40000 + n),
            "pam_unix(sshd:session): session opened for user root(uid=0) by root(uid=0)",
            "New session %d of user root." % n,
            "Started session-%d.scope - Session %d of User root." % (n, n),
            "Starting user-runtime-dir@0.service - User Runtime Directory /run/user/0...",
            "Finished user-runtime-dir@0.service - User Runtime Directory /run/user/0.",
            "Starting user@0.service - User Manager for UID 0...",
            "pam_unix(systemd-user:session): session opened for user root(uid=0) by root(uid=0)",
            "Created slice user-0.slice - User Slice of UID 0.",
            "Created slice app.slice - User Application Slice.",
            "Queued start job for default target default.target.",
            "Starting gpg-agent.socket - GnuPG cryptographic agent and passphrase cache...",
            "Listening on gpg-agent.socket - GnuPG cryptographic agent and passphrase cache.",
            "Listening on ssh-agent.socket - OpenSSH Agent socket.",
            "Listening on dirmngr.socket - GnuPG network certificate management daemon.",
            "Listening on keyboxd.socket - GnuPG public key management service.",
            "Reached target sockets.target - Sockets.",
            "Reached target timers.target - Timers.",
            "Reached target paths.target - Paths.",
            "Reached target basic.target - Basic System.",
            "Reached target default.target - Main User Target.",
            "Startup finished in 130ms.",
            "Started user@0.service - User Manager for UID 0.",
            "Received disconnect from 192.0.2.7 port %d:11: disconnected by user" % (40000 + n),
            "Disconnected from user root 192.0.2.7 port %d" % (40000 + n),
            "pam_unix(sshd:session): session closed for user root",
            "session-%d.scope: Deactivated successfully." % n,
            "session-%d.scope: Consumed 0.1s CPU time, 4.2M memory peak." % n,
            "Session %d logged out. Waiting for processes to exit." % n,
            "Removed session %d." % n,
            "Stopped target default.target - Main User Target.",
            "Stopped target basic.target - Basic System.",
            "Stopped target paths.target - Paths.",
            "Stopped target sockets.target - Sockets.",
            "Stopped target timers.target - Timers.",
            "Activating special unit exit.target...",
            "Reached target shutdown.target - Shutdown.",
            "Reached target exit.target - Exit the Session.",
            "Finished systemd-exit.service - Exit the Session.",
            "Stopped user-runtime-dir@0.service - User Runtime Directory /run/user/0.",
            "Removed slice user-0.slice - User Slice of UID 0.",
            "run-user-0.mount: Deactivated successfully.",
        ]

    def test_a_burst_of_ssh_logins_by_an_administrator_is_not_a_flood(self):
        """Four logins in a minute (a script, `pct exec`, a deploy) wrote 130 lines on a hypervisor and raised a warning."""
        lines = []
        for n in range(6):
            lines.extend(self.ssh_login_lifecycle(n))
        self.assertGreaterEqual(len(lines), 100)
        self.assertEqual(self.burst(lines), [])

    def container_lifecycle(self, n):
        """What one `docker run` / `docker build` step writes on a Docker host (bridge and veth, mounts, scope, shim) or in
        an LXC guest that runs Docker (networkd, systemd conditions)."""
        veth = "veth%07x" % (0xabc0000 + n)
        cid = "%064x" % (0xdeadbeef + n)
        return [
            "docker0: port %d(%s) entered blocking state" % (n + 1, veth),
            "docker0: port %d(%s) entered disabled state" % (n + 1, veth),
            "br-0123456789ab: port %d(%s) entered forwarding state" % (n + 1, veth),
            "%s: entered allmulticast mode" % veth,
            "%s: entered promiscuous mode" % veth,
            "eth0: renamed from %s" % veth,
            "%s: renamed from eth0" % veth,
            "%s (unregistering): left promiscuous mode" % veth,
            "%s: Link UP" % veth,
            "%s: Gained carrier" % veth,
            "%s: Lost carrier" % veth,
            "%s: Gained IPv6LL" % veth,
            "docker0: Lost carrier",
            'Interface "%s" not found.' % veth,
            "WARNING:Unknown index %d seen, reloading interface list" % (n + 30),
            "ERROR:Failed to get interface \"%s\" status: Command '['/usr/bin/networkctl', 'status']' returned non-zero exit status 1." % veth,
            "var-lib-docker-tmp-buildkit\\x2dmount%d.mount: Deactivated successfully." % n,
            "tmp-containerd\\x2dmount%d.mount: Deactivated successfully." % n,
            "run-docker-netns-%x.mount: Deactivated successfully." % n,
            "Started docker-%s.scope - libcontainer container %s." % (cid, cid),
            "docker-%s.scope: Deactivated successfully." % cid,
            "overlayfs: fs on '/var/lib/containerd/io.containerd.snapshotter.v1.overlayfs/snapshots/%d/fs' does not support file handles, falling back to xino=off." % n,
            'time="2026-11-21T14:00:00.000000000Z" level=info msg="connecting to shim %s" namespace=moby protocol=ttrpc' % cid,
            'time="2026-11-21T14:00:01.000000000Z" level=info msg="shim disconnected" id=%s namespace=moby' % cid,
            'time="2026-11-21T14:00:01.000000000Z" level=info msg="cleaning up after shim disconnected" id=%s namespace=moby' % cid,
            'time="2026-11-21T14:00:01.000000000Z" level=info msg="received task-delete event from containerd" container=%s' % cid,
            'time="2026-11-21T14:00:01.000000000Z" level=info msg="stopping restart-manager" container=%s' % cid,
            "first-boot-complete.target - First Boot Complete was skipped because of an unmet condition check (ConditionFirstBoot=yes).",
            "networkd-dispatcher.service: Got notification message from PID %d, but reception only permitted for main PID 412" % (900 + n),
        ]

    def test_container_start_and_stop_churn_is_not_a_flood(self):
        """A build or a redeploy starts and stops several containers in a minute and wrote 100+ lines on the host and the guest."""
        lines = []
        for n in range(5):
            lines.extend(self.container_lifecycle(n))
        self.assertGreaterEqual(len(lines), 100)
        self.assertEqual(self.burst(lines), [])

    def test_docker_warnings_and_forced_kills_still_count_next_to_container_churn(self):
        lines = []
        for n in range(3):
            lines.extend(self.container_lifecycle(n))
        trouble = ['time="2026-11-21T14:00:00.000000000Z" level=error msg="healthcheck failed fatally" error="session %d"' % i for i in range(30)]
        trouble += ['time="2026-11-21T14:00:00.000000000Z" level=info msg="Container failed to exit within 10s of signal 15 - using the force" container=%d' % i for i in range(30)]
        self.assertEqual(len(self.burst(lines + trouble)), 1)

    def daily_upgrade(self, n):
        """What the nightly `apt-daily-upgrade` writes on Ubuntu: one daemon-reload per package that restarts a unit, plus the
        Python fork warning of unattended-upgrade (two lines each). About 15 lines per round, rounds in quick succession."""
        return [
            "Reloading requested from client PID %d ('systemctl') (unit apt-daily-upgrade.service)..." % (2000 + n),
            "Reloading...",
            "Reloading finished in %d ms." % (300 + n),
            "/usr/bin/unattended-upgrade:567: DeprecationWarning: This process (pid=%d) is multi-threaded, use of fork() may lead to deadlocks in the child." % (1200 + n),
            "  pid = os.fork()",
        ]

    def test_a_package_upgrade_round_is_not_a_burst(self):
        """It filled 60+ lines in a minute on three guests every morning (the daemon-reload and the fork warning)."""
        lines = []
        for n in range(15):
            lines.extend(self.daily_upgrade(n))
        self.assertGreaterEqual(len(lines), 70)
        self.assertEqual(self.burst(lines), [])

    def test_a_failed_unit_still_counts_next_to_a_package_upgrade_round(self):
        lines = []
        for n in range(5):
            lines.extend(self.daily_upgrade(n))
        trouble = ["Failed to start svc%d.service - Some service." % i for i in range(60)]
        self.assertEqual(len(self.burst(lines + trouble)), 1)

    def test_the_message_is_in_english(self):
        alerts = self.burst(["Failed password for invalid user admin from 203.0.113.%d port 4444 ssh2" % (i % 250) for i in range(80)])
        self.assertIn("usual", alerts[0]["message"])
        self.assertNotIn("habituales", alerts[0]["message"])

    def test_failed_and_pre_authentication_lines_still_count_next_to_logins(self):
        noise = []
        for n in range(3):
            noise.extend(self.ssh_login_lifecycle(n))
        attack = ["Connection closed by authenticating user root 203.0.113.%d port 5555 [preauth]" % (i % 250) for i in range(60)]
        self.assertEqual(len(self.burst(noise + attack)), 1)

    def test_failed_logins_still_count(self):
        attempts = ["Failed password for invalid user admin from 203.0.113.%d port 4444 ssh2" % (i % 250) for i in range(80)]
        self.assertEqual(len(self.burst(attempts)), 1)

    def test_the_device_pattern_adds_to_the_session_filter(self):
        self.repo.set_device_settings(self.device_id, {"syslog_burst_ignore": "apparmor"}, 1700000000)
        mixed = ['audit: apparmor="DENIED" pid=%d' % i for i in range(40)] + \
            ["pam_unix(sshd:session): session opened for user root(uid=0) by (uid=0)"] * 40
        self.assertEqual(self.burst(mixed), [])

    def test_lines_matching_the_device_ignore_pattern_are_not_counted(self):
        self.repo.set_device_settings(self.device_id, {"syslog_burst_ignore": "apparmor"}, 1700000000)
        noise = ['audit: apparmor="DENIED" pid=%d' % i for i in range(80)]
        self.assertEqual(self.burst(noise), [])  # all 80 lines are ignored
        # ...but a real burst of other lines on the same device still fires
        other = ["service crashed %d" % i for i in range(60)]
        self.assertEqual(len(self.burst(other, now_ts=1700000100)), 1)

    def test_the_ignored_lines_do_not_inflate_the_usual_rate(self):
        self.repo.set_device_settings(self.device_id, {"syslog_burst_ignore": "apparmor"}, 1700000000)
        now_ts = 1700000000
        # an hour of steady noise before the window: 60 lines a minute that must not count as "usual"
        self.repo.insert_syslog_events([
            {"device_id": self.device_id, "ts_utc": now_ts - 60 - i * 5, "facility": "kern", "severity": "notice",
             "program": "kernel", "msg": "apparmor DENIED %d" % i} for i in range(720)])
        alerts = self.burst(["real error %d" % i for i in range(60)], now_ts=now_ts)
        self.assertEqual(len(alerts), 1)

    def test_a_burst_of_many_different_messages_names_none(self):
        alerts = self.burst(["unique line %s" % chr(97 + i % 26) * (i + 1) for i in range(60)])
        self.assertEqual(len(alerts), 1)
        self.assertNotIn("Most repeated", alerts[0]["message"])

    def test_syslog_burst_triggers_warning_when_threshold_reached(self):
        now_ts = 1700000000
        burst_threshold = 50
        burst_window_seconds = 60

        # Inject 55 events within the 60s window
        events = []
        for i in range(55):
            events.append({
                "device_id": self.device_id,
                "ts_utc": now_ts - (i % 50),
                "facility": "daemon",
                "severity": "err",
                "program": "app-crash",
                "msg": f"Loop error {i}: segfault encountered",
            })
        self.repo.insert_syslog_events(events)

        evaluate_syslog_burst_rule(
            repo=self.repo,
            device_id=self.device_id,
            now_ts=now_ts,
            burst_threshold=burst_threshold,
            burst_window_seconds=burst_window_seconds,
        )

        alerts = self.repo.get_alerts_by_device(self.device_id)
        burst_alerts = [a for a in alerts if a["rule_id"] == "syslog_burst"]
        self.assertEqual(len(burst_alerts), 1)
        alert = burst_alerts[0]
        self.assertEqual(alert["status"], "firing")
        self.assertEqual(alert["severity"], "warning")
        self.assertIn("55 events in 60 s", alert["message"])

    def test_syslog_burst_escalates_to_critical_on_severe_storm(self):
        now_ts = 1700000000
        burst_threshold = 50
        burst_window_seconds = 60

        # Inject 220 events (>= 4 * 50 -> critical)
        events = []
        for i in range(220):
            events.append({
                "device_id": self.device_id,
                "ts_utc": now_ts - (i % 40),
                "facility": "daemon",
                "severity": "emerg",
                "program": "kernel-panic",
                "msg": f"Hardware crash dump {i}",
            })
        self.repo.insert_syslog_events(events)

        evaluate_syslog_burst_rule(
            repo=self.repo,
            device_id=self.device_id,
            now_ts=now_ts,
            burst_threshold=burst_threshold,
            burst_window_seconds=burst_window_seconds,
        )

        alerts = self.repo.get_alerts_by_device(self.device_id)
        burst_alerts = [a for a in alerts if a["rule_id"] == "syslog_burst"]
        self.assertEqual(len(burst_alerts), 1)
        self.assertEqual(burst_alerts[0]["severity"], "critical")


class TestSyslogBurstRelativeToBaseline(unittest.TestCase):
    """syslog_burst compares the current window with the sender's own rate of the previous hour."""

    NOW = 1700000000

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.repo = SQLiteRepository(Path(self.tmp_dir.name) / "test_burst_rel.db")
        self.repo.init_storage()
        self.device_id = "node-192-168-88-100"
        self.repo.ensure_device(
            device_id=self.device_id, name="Worker", ip="192.168.88.100", device_type="linux", has_syslog=1
        )
        # a source that has been around for a long time (a brand-new one is still learning its rate)
        self.repo.insert_syslog_events([{"device_id": self.device_id, "ts_utc": 1, "facility": "daemon", "severity": "info", "program": "old", "msg": "old"}])

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _insert(self, start_ts, end_ts, n):
        """Insert n events spread evenly over [start_ts, end_ts)."""
        span = max(end_ts - start_ts, 1)
        events = [
            {
                "device_id": self.device_id,
                "ts_utc": start_ts + (i * span) // n,
                "facility": "daemon",
                "severity": "info",
                "program": "chatty",
                "msg": "event %d" % i,
            }
            for i in range(n)
        ]
        self.repo.insert_syslog_events(events)

    def _history(self, per_minute):
        """Steady history: per_minute events per 60 s for the hour before the current window."""
        self._insert(self.NOW - 3660, self.NOW - 60, per_minute * 60)

    def _evaluate(self, **kw):
        evaluate_syslog_burst_rule(repo=self.repo, device_id=self.device_id, now_ts=self.NOW, **kw)

    def _alert(self):
        found = [a for a in self.repo.get_alerts_by_device(self.device_id) if a["rule_id"] == "syslog_burst"]
        return found[0] if found else None

    def test_chatty_host_at_its_usual_rate_does_not_alert(self):
        self._history(200)
        self._insert(self.NOW - 59, self.NOW + 1, 230)
        self._evaluate()
        alert = self._alert()
        self.assertTrue(alert is None or alert["status"] != "firing")

    def test_chatty_host_with_real_spike_alerts_critical_with_baseline_in_message(self):
        self._history(200)
        self._insert(self.NOW - 59, self.NOW + 1, 700)
        self._evaluate()
        alert = self._alert()
        self.assertEqual(alert["status"], "firing")
        self.assertEqual(alert["severity"], "critical")
        self.assertIn("700 events in 60 s", alert["message"])
        self.assertIn("~200/min", alert["message"])

    def test_host_without_history_alerts_as_before(self):
        self._insert(self.NOW - 59, self.NOW + 1, 156)
        self._evaluate()
        alert = self._alert()
        self.assertEqual(alert["status"], "firing")
        self.assertEqual(alert["severity"], "warning")  # 156 < 4 * 50

    def test_a_source_that_just_started_sending_is_still_learning_and_does_not_burst(self):
        conn = self.repo.open_write()
        try:
            conn.execute("DELETE FROM syslog_events;")
        finally:
            conn.close()
        self._insert(self.NOW - 59, self.NOW + 1, 156)
        self._evaluate()
        alert = self._alert()
        self.assertTrue(alert is None or alert["status"] != "firing")

    def test_below_absolute_threshold_never_alerts(self):
        self._insert(self.NOW - 59, self.NOW + 1, 49)
        self._evaluate()
        alert = self._alert()
        self.assertTrue(alert is None or alert["status"] != "firing")

    def test_escalation_to_critical_needs_the_relative_condition(self):
        # 250 is >= 4 x threshold (200) but < 3 x base (270): the relative condition blocks the whole alert
        self._history(90)
        self._insert(self.NOW - 59, self.NOW + 1, 250)
        self._evaluate()
        alert = self._alert()
        self.assertTrue(alert is None or alert["status"] != "firing")

    def test_resolves_when_back_to_usual(self):
        self._history(200)
        self._insert(self.NOW - 59, self.NOW + 1, 700)
        self._evaluate()
        self.assertEqual(self._alert()["status"], "firing")
        later = self.NOW + 600
        for step in range(3):
            evaluate_syslog_burst_rule(repo=self.repo, device_id=self.device_id, now_ts=later + step)
        self.assertNotEqual(self._alert()["status"], "firing")

    def test_toggle_off_disables_the_rule(self):
        self._insert(self.NOW - 59, self.NOW + 1, 300)
        self._evaluate(rule_toggles={"rule_syslog_burst_enabled": False})
        alert = self._alert()
        self.assertTrue(alert is None or alert["status"] != "firing")

    def test_custom_factor_is_honoured(self):
        self._history(200)
        self._insert(self.NOW - 59, self.NOW + 1, 230)
        self._evaluate(burst_factor=1)  # 230 >= 1 x 200 -> fires
        self.assertEqual(self._alert()["status"], "firing")


if __name__ == "__main__":
    unittest.main()
