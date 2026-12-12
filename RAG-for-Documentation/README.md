# Role-Based RAG (Gemini + ChromaDB)

A terminal RAG assistant where the **same document store serves different roles**, and each user can
only retrieve what their role (and team) is authorised to read.

```
login -> role/team from server-side user store
      -> question embedded (Gemini)
      -> Chroma query WITH metadata filter (role flag + team)   <- authorization
      -> post-filter re-check in Python                          <- defence in depth
      -> Gemini answers from the authorised chunks only
      -> audit log entry
```

## Quick start

```bash
./run.sh seed-demo      # creates alice / bob / dave / carol with random passwords
./run.sh ingest         # embeds and indexes data/
./run.sh selftest       # proves roles/teams are isolated
./run.sh                # interactive chat
```

## Roles and visibility (defaults)

Access is derived from individual users in Google Drive
`metadata.permissions_data`, not from document text or folder names. The
connector preserves both the Drive permission ID and `emailAddress`. Each RAG
user must be registered with the same Drive email:

```text
./run.sh adduser alice --role manager --drive-email alice@example.com
./run.sh adduser bob --role developer --team backend --drive-email bob@example.com
```

The Google Drive example in `unstructured-ingest/examples/google_drive.py`
writes Unstructured output JSON directly into this project's `data/` directory.
The RAG reads the text elements and embedded `metadata.permissions_data` from
those files. Raw documents may also be used with a FileData sidecar named either
`<document>.json` or `<document-stem>.metadata.json`.

A document is indexed only when it has at least one readable individual user.
At retrieval time, a chunk is returned only if the authenticated user's Drive
email or permission ID is present in that document's read ACL. A developer with
explicit access to a manager-folder document can therefore read it, while other
developers cannot.

* **Fail closed:** by default, files without a sidecar are skipped. To use the legacy folder/front matter
  policy temporarily, explicitly set `REQUIRE_PERMISSION_METADATA=0`.
* Legacy front matter can only *narrow* access, never widen it:

  ```
  ---
  allowed_roles: [manager, developer]
  team: backend
  classification: confidential
  ---
  ```
* Unknown folders and empty role lists fail closed (not indexed).
* Edit `FOLDER_POLICY` in `permissions.py` to change the baseline.

## Commands

| Command | Purpose |
|---|---|
| `./run.sh` | interactive chat (`/help`, `/docs`, `/sources`, `/whoami`, `/logout`, `/quit`) |
| `./run.sh ingest [--reset]` | incremental indexing; `--reset` rebuilds from scratch |
| `python main.py refresh` | run Google Drive ingestion, sync changes, and reindex only when needed |
| `./run.sh adduser NAME --role developer [--team backend] [--drive-email EMAIL]` | add a user and Drive identity |
| `./run.sh passwd NAME`, `deluser NAME`, `listusers` | user management |
| `./run.sh selftest` | adversarial retrieval checks per role |
| `./run.sh audit -n 20` | recent audit events |
| `.venv/bin/python -m unittest discover -s tests -v` | offline unit tests |

## Adding your own documents

Drop `.md`, `.txt` or `.pdf` files into the matching `data/<folder>/` and run `./run.sh ingest`.
Changed files are re-embedded, deleted files are purged from the index.

To run the Google Drive ingestion and RAG update as one step, use
`python main.py refresh`. It uses `unstructured-ingest/.venv` when available;
set `UNSTRUCTURED_INGEST_PYTHON` to override the Python executable. The ingestion
script also requires the usual `GOOGLE_DRIVE_SERVICE_KEY` and
`GOOGLE_DRIVE_DRIVE_ID` environment variables (or
`GOOGLE_DRIVE_SERVICE_ACCOUNT_KEY_PATH` instead of the service key).

## Files

| File | Responsibility |
|---|---|
| `main.py` | CLI, chat loop, admin commands, self-test |
| `auth.py` | user store, PBKDF2 password hashing, login |
| `permissions.py` | folder fallback, Drive principal flags, Chroma filter, post-check |
| `ingest.py` | read, chunk, embed, index (incremental) |
| `rag.py` | filtered retrieval, prompt construction, generation |
| `llm.py` | Gemini embeddings/generation with retries |
| `store.py` | ChromaDB access |
| `audit.py` | JSONL audit log in `logs/` |
| `config.py` | paths and tunables (override via `.env`) |

## Security notes (read before sharing with a team)

* `auth/users.json` is a local file: anyone with shell access to this directory can edit it. For a
  shared deployment put this behind a real identity provider and keep roles server-side.
* Authorization lives in the retrieval filter, not in the prompt. Retrieved text is treated as untrusted
  data (see `rag.SYSTEM_PROMPT`).
* Anyone who can read `chroma_db/` directly can read all chunks. Protect the directory and the `.env`.
* By default, embeddings are generated locally with Sentence Transformers. Answer generation still
  sends retrieved chunk text to Google's Gemini API. Do not index data you are not allowed to send there.
* Re-run `selftest` after every change to policies or folder layout.

## Troubleshooting

* `chromadb` fails to install on a very new Python: install `uv` (`sudo pacman -S uv`) and recreate the
  venv with `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt`.
* 429 errors: the free tier is rate-limited; the client retries with backoff, or lower `EMBED_BATCH` in `llm.py`.
* Model name rejected: set `CHAT_MODEL` / `EMBED_MODEL` in `.env`.
