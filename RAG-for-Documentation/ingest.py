"""
Ingestion pipeline: read -> apply policy -> chunk -> embed -> store.

* Incremental: unchanged files are skipped; changed files have their old
  chunks deleted first; files removed from disk are purged from the index.
* Fail closed: folders without a policy, or documents whose effective role
  list is empty, are NOT indexed (and are purged if previously indexed).
"""
from __future__ import annotations

import base64
import zlib
import hashlib
import json
import re
from pathlib import Path

import config
import permissions

SUPPORTED = {".md", ".txt", ".pdf", ".json"}
_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


def _json_elements(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [element for element in data if isinstance(element, dict)]
    raise ValueError(f"unstructured output {path.name} must contain a JSON object or list")

def extract_image_metadata(path: Path) -> list[dict]:
    elements = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(elements, dict):
        elements = [elements]

    images = []
    for element in elements:
        encoded = element.get("metadata", {}).get("orig_elements")
        if not encoded:
            continue

        original_elements = json.loads(
            zlib.decompress(base64.b64decode(encoded)).decode("utf-8")
        )

        for original in original_elements:
            if original.get("type") == "Image":
                images.append({
                    "image_path": original["metadata"]["image_path"],
                    "page_number": original["metadata"].get("page_number"),
                    "text": original.get("text", ""),
                })

    return images
# ---------------------------------------------------------------- parsing ----
def parse_front_matter(text: str) -> tuple[dict, str]:
    """Tiny YAML-ish parser: `key: value` and `key: [a, b]`. Returns (meta, body)."""
    match = _FRONT_MATTER.match(text)
    if not match:
        return {}, text
    meta: dict = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[key] = value.strip("'\"")
    return meta, text[match.end():]


def load_document(path: Path) -> tuple[str, dict]:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages), {}
    if path.suffix.lower() == ".json":
        elements = _json_elements(path)
        texts = [
            str(element["text"]).strip()
            for element in elements
            if element.get("text")
        ]
        if not texts:
            raise ValueError(f"unstructured output {path.name} contains no text elements")
        return "\n\n".join(texts), {}
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_front_matter(raw)
    return body, meta


def load_permission_metadata(path: Path) -> list[dict] | None:
    """Load FileData metadata from a sidecar next to a document.

    Supported names are ``<document>.json`` and
    ``<document-stem>.metadata.json``. The sidecar must contain a FileData
    object with ``metadata.permissions_data``.
    """
    if path.suffix.lower() == ".json":
        try:
            elements = _json_elements(path)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid unstructured output {path.name}: {exc}") from exc
        for element in elements:
            metadata = element.get("metadata")
            if not isinstance(metadata, dict):
                continue
            data_source = metadata.get("data_source")
            if isinstance(data_source, dict) and "permissions_data" in data_source:
                permissions_data = data_source["permissions_data"]
            elif "permissions_data" in metadata:
                permissions_data = metadata["permissions_data"]
            else:
                continue
            if permissions_data is None:
                return []
            if not isinstance(permissions_data, list):
                raise ValueError(f"unstructured output {path.name} has invalid permissions_data")
            return permissions_data
        if config.REQUIRE_PERMISSION_METADATA:
            raise ValueError(f"permission metadata not found in {path.name}")
        return None

    candidates = [
        path.with_name(path.name + ".json"),
        path.with_name(f"{path.stem}.metadata.json"),
    ]
    sidecars = [candidate for candidate in candidates if candidate.is_file()]
    if len(sidecars) > 1:
        raise ValueError(f"multiple metadata sidecars found: {', '.join(c.name for c in sidecars)}")
    if not sidecars:
        if config.REQUIRE_PERMISSION_METADATA:
            raise ValueError("permission metadata sidecar not found")
        return None

    try:
        file_data = json.loads(sidecars[0].read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid metadata sidecar {sidecars[0].name}: {exc}") from exc
    metadata = file_data.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError(f"metadata sidecar {sidecars[0].name} has no metadata object")
    permissions_data = metadata.get("permissions_data", [])
    if permissions_data is None:
        permissions_data = []
    if not isinstance(permissions_data, list):
        raise ValueError(f"metadata sidecar {sidecars[0].name} has invalid permissions_data")
    return permissions_data


def extract_title(text: str, path: Path) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem.replace("_", " ").replace("-", " ").title()


def chunk_text(text: str, size: int | None = None, overlap: int | None = None) -> list[str]:
    """Paragraph-aware chunking with a character overlap between chunks."""
    size = size or config.CHUNK_SIZE
    overlap = config.CHUNK_OVERLAP if overlap is None else overlap
    overlap = min(overlap, size // 2)
    text = re.sub(r"\r\n?", "\n", text).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        while len(para) > size:                      # hard-split oversized paragraphs
            if current:
                chunks.append(current)
                current = ""
            chunks.append(para[:size])
            para = para[size - overlap:]
        if current and len(current) + len(para) + 2 > size:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            current = f"{tail}\n\n{para}" if tail else para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks


def discover():
    root = config.DATA_PATH
    if not root.exists():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED:
                continue
            if path.suffix.lower() == ".json" and (
                path.name.endswith(".metadata.json") or path.with_suffix("").is_file()
            ):
                continue
            if path.is_file():
                yield folder.name, path


# --------------------------------------------------------------- manifest ----
def load_manifest() -> dict:
    if config.MANIFEST_PATH.exists():
        try:
            return json.loads(config.MANIFEST_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_manifest(manifest: dict) -> None:
    config.DB_PATH.mkdir(parents=True, exist_ok=True)
    config.MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")


def needs_reindex() -> bool:
    """Return whether the current documents differ from the indexed manifest."""
    manifest = load_manifest()
    if not config.MANIFEST_PATH.exists():
        return True

    seen: set[str] = set()
    for folder, path in discover():
        rel = path.relative_to(config.DATA_PATH).as_posix()
        try:
            body, front = load_document(path)
            permissions_data = load_permission_metadata(path)
            policy = (
                permissions.resolve_metadata_policy(permissions_data)
                if permissions_data is not None
                else permissions.resolve_policy(folder, front)
            )
        except Exception:
            return True

        if policy is None:
            if rel in manifest:
                return True
            continue
        if permissions_data is not None and not (
            policy.get("allowed_ids") or policy.get("allowed_emails")
        ):
            if rel in manifest:
                return True
            continue
        if permissions_data is None and not policy["roles"]:
            if rel in manifest:
                return True
            continue

        if path.suffix.lower() != ".json" and not chunk_text(body):
            if rel in manifest:
                return True
            continue

        seen.add(rel)
        digest = hashlib.sha256(
            path.read_bytes() + json.dumps(policy, sort_keys=True).encode()
        ).hexdigest()
        if manifest.get(rel) != digest:
            return True

    return any(rel not in seen for rel in manifest)


# -------------------------------------------------------------------- run ----
def run(reset: bool = False) -> dict:
    import llm
    import store

    collection = store.reset_collection() if reset else store.get_collection()
    manifest = {} if reset else load_manifest()
    stats = {"indexed": 0, "unchanged": 0, "skipped": 0, "removed": 0, "chunks": 0}
    seen: set[str] = set()

    for folder, path in discover():
        rel = path.relative_to(config.DATA_PATH).as_posix()
        try:
            body, front = load_document(path)
            permissions_data = load_permission_metadata(path)
            policy = (
                permissions.resolve_metadata_policy(permissions_data)
                if permissions_data is not None
                else permissions.resolve_policy(folder, front)
            )
        except Exception as exc:
            print(f"  ! {rel}: {exc} (skipped)")
            stats["skipped"] += 1
            continue

        if policy is None:
            print(f"  - {rel}: folder '{folder}' has no policy (skipped, fail closed)")
            stats["skipped"] += 1
            continue
        if permissions_data is not None and not (
            policy.get("allowed_ids") or policy.get("allowed_emails")
        ):
            print(f"  - {rel}: no readable users in permission metadata (not indexed)")
            stats["skipped"] += 1
            continue
        if permissions_data is None and not policy["roles"]:
            print(f"  - {rel}: no role may read this (not indexed)")
            stats["skipped"] += 1
            continue

        seen.add(rel)
        digest = hashlib.sha256(
            path.read_bytes() + json.dumps(policy, sort_keys=True).encode()
        ).hexdigest()
        if manifest.get(rel) == digest:
            stats["unchanged"] += 1
            continue

        chunks = [body] if path.suffix.lower() == ".json" else chunk_text(body)
        if not chunks:
            print(f"  - {rel}: empty (skipped)")
            stats["skipped"] += 1
            seen.discard(rel)
            continue

        title = extract_title(body, path)

        images = extract_image_metadata(path) if path.suffix.lower() == ".json" else []
        image_paths = json.dumps([image["image_path"] for image in images])
        image_count = len(images)

        texts = [f"{title}\n\n{c}" for c in chunks]
        vectors = llm.embed_texts(texts, "RETRIEVAL_DOCUMENT")

        base_id = hashlib.sha1(rel.encode()).hexdigest()[:12]
        metadatas = [
            {
                "source": rel,
                "document_id": path.stem,
                "title": title,
                "folder": folder,
                "chunk_index": i,
                "chunk_count": len(chunks),
                "image_paths": image_paths,
                "image_count": image_count,
                **permissions.chunk_metadata(policy),
            }
            for i in range(len(chunks))
        ]
        collection.delete(where={"source": rel})        # drop stale chunks of old version
        collection.add(
            ids=[f"{base_id}-{i:04d}" for i in range(len(chunks))],
            embeddings=vectors,
            documents=texts,
            metadatas=metadatas,
        )
        manifest[rel] = digest
        stats["indexed"] += 1
        stats["chunks"] += len(chunks)
        print(f"  + {rel}: {len(chunks)} chunk(s)  roles={policy['roles']} team={policy['team']}")

    for rel in [r for r in manifest if r not in seen]:   # deleted / newly-restricted files
        collection.delete(where={"source": rel})
        manifest.pop(rel)
        stats["removed"] += 1
        print(f"  x {rel}: removed from index")

    save_manifest(manifest)
    return stats
