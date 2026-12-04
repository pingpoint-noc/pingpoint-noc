"""The Proxmox token secret: the environment wins over the database, and a tool removes the stored copy when the environment has it."""

import json
import tempfile
import unittest
from pathlib import Path

from collectors.proxmox.poller import resolve_proxmox_credentials
from storage import create_repository
from tools import scrub_secrets

CONFIG = {"node_name": "pve", "token_id": "u@pve!old", "token_secret": "stored-secret", "port": 8006}


class ScrubSecretsTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.repo = create_repository("sqlite", Path(self.temp_dir.name) / "t.db")
        self.repo.init_storage()
        self.repo.ensure_device("pve1", "Hypervisor", "192.0.2.10", device_type="proxmox", poll_config_json=json.dumps(CONFIG))

    def stored(self):
        return json.loads(self.repo.get_device_status("pve1")["poll_config_json"])

    def test_the_environment_wins_over_an_older_value_in_the_database(self):
        env = {"MININOC_PVE_PVE1_TOKEN_ID": "u@pve!new", "MININOC_PVE_PVE1_TOKEN_SECRET": "env-secret"}
        creds = resolve_proxmox_credentials(self.repo.get_device_status("pve1"), environ=env)
        self.assertEqual((creds["token_id"], creds["token_secret"]), ("u@pve!new", "env-secret"))

    def test_without_the_environment_the_stored_one_still_works(self):
        creds = resolve_proxmox_credentials(self.repo.get_device_status("pve1"), environ={})
        self.assertEqual((creds["token_id"], creds["token_secret"]), ("u@pve!old", "stored-secret"))

    def test_a_dry_run_changes_nothing(self):
        env = {"MININOC_PVE_PVE1_TOKEN_ID": "u@pve!new", "MININOC_PVE_PVE1_TOKEN_SECRET": "env-secret"}
        self.assertEqual(scrub_secrets.scrub(self.repo, env), [("pve1", "would remove")])
        self.assertEqual(self.stored()["token_secret"], "stored-secret")

    def test_apply_removes_the_stored_secret_and_keeps_the_rest(self):
        env = {"MININOC_PVE_PVE1_TOKEN_ID": "u@pve!new", "MININOC_PVE_PVE1_TOKEN_SECRET": "env-secret"}
        self.assertEqual(scrub_secrets.scrub(self.repo, env, apply=True), [("pve1", "removed")])
        config = self.stored()
        self.assertNotIn("token_secret", config)
        self.assertEqual((config["node_name"], config["port"]), ("pve", 8006))
        # and the poller still has what it needs, from the environment
        self.assertEqual(resolve_proxmox_credentials(self.repo.get_device_status("pve1"), environ=env)["token_secret"], "env-secret")

    def test_nothing_is_removed_when_the_environment_has_no_secret(self):
        self.assertEqual(scrub_secrets.scrub(self.repo, {}, apply=True), [("pve1", "kept (the environment has no secret for it)")])
        self.assertEqual(self.stored()["token_secret"], "stored-secret")

    def test_the_output_never_shows_a_secret(self):
        import io
        from contextlib import redirect_stdout

        env_path = Path(self.temp_dir.name) / "e.env"
        env_path.write_text("MININOC_PVE_PVE1_TOKEN_ID=u@pve!new" + chr(10) + "MININOC_PVE_PVE1_TOKEN_SECRET=env-secret" + chr(10), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            scrub_secrets.main(["--db-path", str(self.repo.db_path), "--env-file", str(env_path)])
        for secret in ("env-secret", "stored-secret"):
            self.assertNotIn(secret, out.getvalue())
        self.assertIn("would remove", out.getvalue())


if __name__ == "__main__":
    unittest.main()
