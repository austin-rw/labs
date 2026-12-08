#!/usr/bin/env python3
"""
Network config backup + inventory tool (starter project).

- Reads devices from devices.yaml
- SSHes to each device in parallel (read-only commands only)
- Saves running configs to backups/<name>.cfg
- Writes backups/inventory.csv (hostname, model, serial, version, uptime)
- If backups/ is a git repo, commits the changes so you get diffs over time

Usage:
    export NET_USER=admin          # optional, otherwise you'll be prompted
    export NET_PASS=yourpassword   # optional, otherwise you'll be prompted
    python3 backup.py
"""

import csv
import getpass
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import yaml
from netmiko import ConnectHandler
from netmiko.exceptions import (
    NetmikoAuthenticationException,
    NetmikoTimeoutException,
)

DEVICES_FILE = Path("devices.yaml")
BACKUP_DIR = Path("backups")
MAX_WORKERS = 5


def get_credentials():
    """Pull credentials from env vars, or prompt. Never hard-code them."""
    username = os.environ.get("NET_USER") or input("Username: ")
    password = os.environ.get("NET_PASS") or getpass.getpass("Password: ")
    return username, password


def load_devices():
    with DEVICES_FILE.open() as f:
        return yaml.safe_load(f)["devices"]


def first(value):
    """TextFSM returns some fields as lists (serial, hardware). Grab the first item."""
    if isinstance(value, list):
        return value[0] if value else ""
    return value or ""


def backup_device(device, username, password):
    """Connect to one device, save its config, return an inventory row."""
    name = device["name"]
    conn_params = {
        "device_type": device.get("device_type", "cisco_ios"),
        "host": device["host"],
        "username": username,
        "password": password,
        "timeout": 20,
    }

    try:
        with ConnectHandler(**conn_params) as conn:
            # Parsed into a dict via TextFSM (ntc-templates ships with netmiko)
            version = conn.send_command("show version", use_textfsm=True)
            config = conn.send_command("show running-config")

    except NetmikoAuthenticationException:
        print(f"[FAIL] {name}: authentication failed")
        return {"name": name, "status": "auth failed"}
    except NetmikoTimeoutException:
        print(f"[FAIL] {name}: timed out / unreachable")
        return {"name": name, "status": "unreachable"}
    except Exception as exc:  # keep going if one device misbehaves
        print(f"[FAIL] {name}: {exc}")
        return {"name": name, "status": f"error: {exc}"}

    # Strip the timestamp lines IOS adds so git diffs only show real changes
    lines = [
        line for line in config.splitlines()
        if not line.startswith(("! Last configuration change", "! NVRAM config last updated"))
        and not line.startswith("Current configuration")
    ]
    (BACKUP_DIR / f"{name}.cfg").write_text("\n".join(lines) + "\n")

    # If TextFSM parsing failed, version is a raw string instead of a list
    info = version[0] if isinstance(version, list) and version else {}

    print(f"[ OK ] {name}")
    return {
        "name": name,
        "status": "ok",
        "hostname": info.get("hostname", ""),
        "model": first(info.get("hardware")),
        "serial": first(info.get("serial")),
        "version": info.get("version", ""),
        "uptime": info.get("uptime", ""),
    }


def write_inventory(rows):
    fields = ["name", "status", "hostname", "model", "serial", "version", "uptime"]
    with (BACKUP_DIR / "inventory.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in sorted(rows, key=lambda r: r["name"]):
            writer.writerow(row)


def git_commit():
    """Commit changes if backups/ is a git repo. Run `git init` in backups/ once to enable."""
    if not (BACKUP_DIR / ".git").exists():
        return
    subprocess.run(["git", "add", "-A"], cwd=BACKUP_DIR, check=True)
    changed = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=BACKUP_DIR)
    if changed.returncode == 0:
        print("No config changes since last backup.")
        return
    msg = f"Backup {datetime.now():%Y-%m-%d %H:%M}"
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=BACKUP_DIR, check=True)
    print(f"Committed: {msg}")


def main():
    BACKUP_DIR.mkdir(exist_ok=True)
    username, password = get_credentials()
    devices = load_devices()

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        rows = list(pool.map(lambda d: backup_device(d, username, password), devices))

    write_inventory(rows)
    ok = sum(1 for r in rows if r["status"] == "ok")
    print(f"\nDone: {ok}/{len(rows)} devices backed up. See {BACKUP_DIR}/")
    git_commit()


if __name__ == "__main__":
    main()
