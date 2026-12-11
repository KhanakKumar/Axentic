from __future__ import annotations

import json
from pathlib import Path

import config


ROLE_MAPPING = {
    "owner": ("read", "update", "delete"),
    "organizer": ("read", "update", "delete"),
    "fileOrganizer": ("read", "update"),
    "writer": ("read", "update"),
    "commenter": ("read",),
    "reader": ("read",),
}


def parse_change_report(report_path: Path) -> dict[str, list[str]]:
    sections = {"Changed Permissions": [], "Deleted": []}
    current = None
    if not report_path.exists():
        return {"changed_permissions": [], "deleted": []}

    for line in report_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.endswith(":"):
            current = line[:-1].strip()
            continue
        if line.startswith("- ") and line != "- (none)" and current in sections:
            sections[current].append(line[2:].strip())

    return {
        "changed_permissions": sections["Changed Permissions"],
        "deleted": sections["Deleted"],
    }


def get_file_id(document: dict) -> str | None:
    if document.get("file_id"):
        return document["file_id"]
    metadata = document.get("metadata")
    if not isinstance(metadata, dict):
        return None
    data_source = metadata.get("data_source")
    if not isinstance(data_source, dict):
        return None
    record_locator = data_source.get("record_locator")
    if not isinstance(record_locator, dict):
        return None
    return record_locator.get("file_id")


def normalize_permissions(raw_permissions: list[dict] | None) -> list[dict]:
    normalized = {
        "read": {"users": set(), "user_emails": set(), "groups": set()},
        "update": {"users": set(), "user_emails": set(), "groups": set()},
        "delete": {"users": set(), "user_emails": set(), "groups": set()},
    }

    for permission in raw_permissions or []:
        permission_type = permission.get("type")
        role = permission.get("role")
        if permission_type not in ("user", "group") or role not in ROLE_MAPPING:
            continue
        operation_values = normalized
        type_key = "users" if permission_type == "user" else "groups"
        permission_id = permission.get("id")
        if not permission_id:
            continue
        for operation in ROLE_MAPPING[role]:
            operation_values[operation][type_key].add(permission_id)
            if permission_type == "user" and permission.get("emailAddress"):
                operation_values[operation]["user_emails"].add(
                    permission["emailAddress"].strip().lower()
                )

    return [
        {
            operation: {
                key: sorted(value)
                for key, value in normalized[operation].items()
            }
        }
        for operation in ("read", "update", "delete")
    ]


def set_chunk_permissions(chunk_path: Path, permissions_data: list[dict]) -> None:
    document = json.loads(chunk_path.read_text(encoding="utf-8"))
    metadata = document.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError(f"{chunk_path} has no metadata object")
    data_source = metadata.get("data_source")
    if not isinstance(data_source, dict):
        raise ValueError(f"{chunk_path} has no metadata.data_source object")
    data_source["permissions_data"] = permissions_data
    chunk_path.write_text(json.dumps(document, indent=2, ensure_ascii=False), encoding="utf-8")


def process_change_report(
    report_path: Path,
    state_path: Path,
    data_path: Path,
) -> dict[str, int]:
    changes = parse_change_report(report_path)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    files = state.get("files", {}) if isinstance(state, dict) else {}

    removed = 0
    for file_id in changes["deleted"]:
        for chunk_path in sorted(data_path.rglob("*.json")):
            document = json.loads(chunk_path.read_text(encoding="utf-8"))
            if get_file_id(document) == file_id:
                chunk_path.unlink()
                removed += 1

    updated = 0
    missing_permissions = []
    for file_id in changes["changed_permissions"]:
        file_state = files.get(file_id)
        if not isinstance(file_state, dict):
            missing_permissions.append(file_id)
            continue
        permissions_data = normalize_permissions(file_state.get("permissions"))

        for chunk_path in sorted(data_path.rglob("*.json")):
            document = json.loads(chunk_path.read_text(encoding="utf-8"))
            if get_file_id(document) == file_id:
                set_chunk_permissions(chunk_path, permissions_data)
                updated += 1

    if missing_permissions:
        raise ValueError(
            "Permission state missing for file IDs: "
            + ", ".join(missing_permissions)
        )

    return {
        "deleted": removed,
        "permissions_updated": updated,
    }


def run() -> dict[str, int]:
    base_dir = config.BASE_DIR
    report_path = base_dir.parent / "unstructured-ingest" / "page_token_changes.txt"
    state_path = base_dir.parent / "unstructured-ingest" / "page_token.json"
    return process_change_report(report_path, state_path, config.DATA_PATH)
