"""
Local authentication. Roles come from the server-side user store, never from
what the user types. Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes.

NOTE: this is a single-machine store. Anyone with filesystem access to
auth/users.json can edit it. For a shared team deployment, replace this module
with your identity provider (OIDC/LDAP/SSO) and keep the User(...) interface.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass

import audit
import config
import permissions

ITERATIONS = 240_000
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,31}$")
TEAM_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_DUMMY_SALT = b"\x00" * 16


@dataclass(frozen=True)
class User:
    username: str
    role: str
    team: str
    drive_email: str | None = None
    drive_permission_id: str | None = None


def _derive(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def _load() -> dict:
    if not config.AUTH_PATH.exists():
        return {}
    with open(config.AUTH_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _save(users: dict) -> None:
    path = config.AUTH_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(users, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def add_user(
    username: str,
    password: str,
    role: str,
    team: str | None = None,
    overwrite: bool = False,
    drive_email: str | None = None,
    drive_permission_id: str | None = None,
) -> None:
    username = username.strip().lower()
    if not USERNAME_RE.match(username):
        raise ValueError("username: 3-32 chars, a-z 0-9 _ . - (start with letter/digit)")
    if role not in permissions.ROLES:
        raise ValueError(f"role must be one of {sorted(permissions.ROLES)}")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    drive_email = (drive_email or "").strip().lower() or None
    drive_permission_id = (drive_permission_id or "").strip() or None
    if drive_email and ("@" not in drive_email or any(char.isspace() for char in drive_email)):
        raise ValueError("drive email must be a valid email address")

    if role == "manager":
        team = "*"                                   # managers span all teams
    else:
        team = (team or "all").strip().lower()
        if not TEAM_RE.match(team):
            raise ValueError("team must be 1-32 chars (e.g. backend or frontend)")

    users = _load()
    if username in users and not overwrite:
        raise ValueError(f"user '{username}' already exists")
    salt = secrets.token_bytes(16)
    users[username] = {
        "role": role,
        "team": team,
        "drive_email": drive_email,
        "drive_permission_id": drive_permission_id,
        "salt": salt.hex(),
        "iterations": ITERATIONS,
        "hash": _derive(password, salt, ITERATIONS).hex(),
    }
    _save(users)


def delete_user(username: str) -> bool:
    users = _load()
    if users.pop(username.strip().lower(), None) is None:
        return False
    _save(users)
    return True


def set_password(username: str, password: str) -> None:
    rec = _load().get(username.strip().lower())
    if rec is None:
        raise ValueError("no such user")
    add_user(
        username,
        password,
        rec["role"],
        rec["team"],
        overwrite=True,
        drive_email=rec.get("drive_email"),
        drive_permission_id=rec.get("drive_permission_id"),
    )


def list_users() -> list[User]:
    return [
        User(
            name,
            rec["role"],
            rec["team"],
            rec.get("drive_email"),
            rec.get("drive_permission_id"),
        )
        for name, rec in sorted(_load().items())
    ]


def authenticate(username: str, password: str) -> User | None:
    name = (username or "").strip().lower()
    rec = _load().get(name)
    if rec is None:
        _derive(password, _DUMMY_SALT, ITERATIONS)   # keep timing similar
        return None
    actual = _derive(password, bytes.fromhex(rec["salt"]), int(rec["iterations"]))
    if not hmac.compare_digest(actual, bytes.fromhex(rec["hash"])):
        return None
    if rec["role"] not in permissions.ROLES:
        return None
    return User(
        name,
        rec["role"],
        rec["team"],
        rec.get("drive_email"),
        rec.get("drive_permission_id"),
    )


def prompt_login(max_attempts: int = 3) -> User | None:
    if not _load():
        print("No users exist yet. Run:  python main.py seed-demo   (or adduser)")
        return None
    for attempt in range(1, max_attempts + 1):
        username = input("Username: ").strip()
        password = getpass.getpass("Password: ")
        user = authenticate(username, password)
        if user:
            return user
        audit.log("login_failed", attempted_user=username[:64])
        print(f"Invalid credentials ({attempt}/{max_attempts}).")
        time.sleep(min(attempt, 3))
    return None
