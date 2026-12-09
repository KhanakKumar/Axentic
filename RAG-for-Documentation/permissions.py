"""
Access-control policy.

Authorization is enforced in the *retrieval query* (Chroma `where` filter) and
re-checked in Python before anything is sent to Gemini. The prompt is never
used as an access-control mechanism.

Model
-----
* Every chunk carries one boolean flag per role (role_developer: true/false).
* Every chunk carries hashed boolean flags for each readable Drive user ID/email.
* Retrieval uses the authenticated user's Drive identity, not a role alone.
* Folder/front matter policy remains only as a legacy fallback for local files.
"""
from __future__ import annotations

import os
import hashlib


ROLES = {
    "manager": "Manager",
    "developer": "Developer",
}

SHARED_TEAM = "all"
CLASSIFICATIONS = ("public", "internal", "confidential")
DEFAULT_CLASSIFICATION = "internal"

# folder -> baseline policy. An empty role list means "never indexed".
FOLDER_POLICY = {
    "common":     {"roles": ["manager", "developer"], "team": SHARED_TEAM},
    "manager":    {"roles": ["manager"],              "team": SHARED_TEAM},
    "developer":  {"roles": ["manager", "developer"], "team": SHARED_TEAM},
    "restricted": {"roles": [],                       "team": SHARED_TEAM},
}


def role_flag(role: str) -> str:
    return f"role_{role}"


def _as_list(value) -> list[str]:
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v).strip() for v in value]


def resolve_policy(folder: str, front_matter: dict | None = None):
    """Return the effective policy for a document, or None if its folder has no policy."""
    front_matter = front_matter or {}
    base = FOLDER_POLICY.get(folder)
    if base is None:
        return None

    roles = set(base["roles"])
    if "allowed_roles" in front_matter:
        requested = set(_as_list(front_matter["allowed_roles"]))
        unknown = requested - set(ROLES)
        if unknown:
            raise ValueError(f"unknown role(s) in front matter: {sorted(unknown)}")
        roles &= requested                      # narrow only

    team = base["team"]
    if team == SHARED_TEAM and front_matter.get("team"):
        team = str(front_matter["team"]).strip().lower()   # may narrow "all" -> one team

    classification = str(front_matter.get("classification", DEFAULT_CLASSIFICATION)).lower()
    if classification not in CLASSIFICATIONS:
        raise ValueError(f"classification must be one of {CLASSIFICATIONS}")

    return {"roles": sorted(roles), "team": team, "classification": classification}


def chunk_metadata(policy: dict) -> dict:
    meta = {role_flag(r): (r in policy["roles"]) for r in ROLES}
    meta["team"] = policy["team"]
    meta["classification"] = policy["classification"]
    meta["allowed_roles"] = ",".join(policy["roles"])   # display only, never filtered on
    for email in policy.get("allowed_emails", []):
        meta[principal_flag("email", email)] = True
    for permission_id in policy.get("allowed_ids", []):
        meta[principal_flag("id", permission_id)] = True
    return meta


def principal_flag(kind: str, value: str) -> str:
    digest = hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()[:24]
    return f"acl_{kind}_{digest}"


def _configured_group_ids(role: str) -> set[str]:
    variable = f"DRIVE_{role.upper()}_GROUP_IDS"
    return {value.strip() for value in os.getenv(variable, "").split(",") if value.strip()}


def _read_principals(
    permissions_data: list[dict] | None,
) -> tuple[set[str], set[str], set[str]]:
    """Extract readable user IDs, user emails, and group IDs."""
    user_ids: set[str] = set()
    user_emails: set[str] = set()
    group_ids: set[str] = set()
    for item in permissions_data or []:
        if "read" in item:
            read = item["read"]
            user_ids.update(str(value) for value in read.get("users", []))
            user_emails.update(
                str(value).strip().lower() for value in read.get("user_emails", [])
            )
            group_ids.update(str(value) for value in read.get("groups", []))
            continue
        if item.get("type") == "user" and item.get("role") in {
            "owner", "organizer", "fileOrganizer", "writer", "commenter", "reader",
        }:
            if item.get("id"):
                user_ids.add(str(item["id"]))
            if item.get("emailAddress"):
                user_emails.add(str(item["emailAddress"]).strip().lower())
        if item.get("type") == "group" and item.get("role") in {
            "owner", "organizer", "fileOrganizer", "writer", "commenter", "reader",
        }:
            if item.get("id"):
                group_ids.add(str(item["id"]))
    return user_ids, user_emails, group_ids


def resolve_metadata_policy(permissions_data: list[dict] | None) -> dict:
    """Resolve individual Google Drive principals from a document read ACL."""
    user_ids, user_emails, readable_groups = _read_principals(permissions_data)
    group_roles = {
        role for role in ROLES
        if readable_groups & _configured_group_ids(role)
    }
    return {
        "roles": sorted(group_roles or ROLES),
        "team": SHARED_TEAM,
        "classification": DEFAULT_CLASSIFICATION,
        "allowed_ids": sorted(user_ids),
        "allowed_emails": sorted(user_emails),
    }


def build_where(user) -> dict:
    """Chroma metadata filter for this user. Raises for unknown roles (fail closed)."""
    if user.role not in ROLES:
        raise PermissionError(f"unknown role: {user.role!r}")
    clauses = []
    if user.drive_email:
        clauses.append({principal_flag("email", user.drive_email): True})
    if user.drive_permission_id:
        clauses.append({principal_flag("id", user.drive_permission_id): True})
    if not clauses:
        raise PermissionError("user has no Google Drive identity configured")
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


def is_allowed(user, meta: dict) -> bool:
    """Defence in depth: re-check a returned chunk's metadata in Python."""
    if user.role not in ROLES:
        return False
    keys = []
    if user.drive_email:
        keys.append(principal_flag("email", user.drive_email))
    if user.drive_permission_id:
        keys.append(principal_flag("id", user.drive_permission_id))
    return any(meta.get(key) is True for key in keys)
