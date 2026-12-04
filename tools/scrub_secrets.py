"""Take the Proxmox token secret out of the database when the environment already holds it.

A hypervisor that enrolled itself leaves its API token secret in `devices.poll_config_json`, and so in every copy of the database.
The poller reads the same secret from the environment file (`MININOC_PVE_<DEVICE_ID>_TOKEN_SECRET`, id in capitals with `_` for `-`)
and prefers it. This tool removes the stored copy for every device whose secret the environment provides, and says what it left
alone. It never prints a secret. A dry run unless `--apply` is given.

    python -m tools.scrub_secrets --db-path data/mini_noc.db --env-file mini-noc.env [--apply]
"""

import argparse
import json
import os
import sys

from collectors.proxmox.poller import resolve_proxmox_credentials
from storage import create_repository
from tools.add_device import read_environment


def scrub(repo, environ, apply=False):
    """[(device_id, outcome)] where outcome is 'removed', 'would remove', 'kept (the environment has no secret for it)' or 'clean'."""
    results = []
    for listed in repo.list_inventory_devices():
        device = repo.get_device_status(listed["id"]) or listed
        raw = device.get("poll_config_json")
        if not raw:
            continue
        try:
            config = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(config, dict) or not config.get("token_secret"):
            continue
        env_only = dict(device, poll_config_json=json.dumps({k: v for k, v in config.items() if k not in ("token_id", "token_secret")}))
        if not resolve_proxmox_credentials(env_only, environ=environ)["token_secret"]:
            results.append((device["id"], "kept (the environment has no secret for it)"))
            continue
        if apply:
            config.pop("token_secret", None)
            conn = repo.open_write()
            try:
                conn.execute("UPDATE devices SET poll_config_json = ? WHERE id = ?;", (json.dumps(config), device["id"]))
            finally:
                conn.close()
            results.append((device["id"], "removed"))
        else:
            results.append((device["id"], "would remove"))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Remove stored Proxmox token secrets that the environment already provides")
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--env-file", default=None, help="mini-noc.env (its variables are read, never printed)")
    parser.add_argument("--apply", action="store_true", help="do it (default: only say what would change)")
    args = parser.parse_args(argv)
    environ = read_environment(os.environ, args.env_file) if args.env_file else dict(os.environ)
    repo = create_repository("sqlite", args.db_path) if args.db_path else create_repository("sqlite")
    results = scrub(repo, environ, apply=args.apply)
    for device_id, outcome in results:
        print("%-24s %s" % (device_id, outcome))
    if not results:
        print("No device stores a token secret.")
    elif not args.apply:
        print("Dry run: nothing changed. Back up the database, then run again with --apply.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
