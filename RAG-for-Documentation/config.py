"""Central configuration. Override anything through the .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_PATH = BASE_DIR / "data"
DB_PATH = BASE_DIR / "chroma_db"
MANIFEST_PATH = DB_PATH / "manifest.json"   # lives with the index so they stay in sync
AUTH_PATH = BASE_DIR / "auth" / "users.json"
AUDIT_LOG = BASE_DIR / "logs" / "audit.jsonl"
COLLECTION_NAME = "project_docs"

EMBED_PROVIDER = os.getenv("EMBED_PROVIDER", "sentence_transformers")
EMBED_MODEL = os.getenv("EMBED_MODEL", "all-MiniLM-L6-v2")
CHAT_MODEL = os.getenv("CHAT_MODEL", "gemini-3.8-flash")

CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "900"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "150"))
TOP_K = int(os.getenv("TOP_K", "6"))
MAX_DISTANCE = float(os.getenv("MAX_DISTANCE", "0.75"))   # cosine distance cut-off
MAX_QUESTION_CHARS = 2000
REQUIRE_PERMISSION_METADATA = os.getenv("REQUIRE_PERMISSION_METADATA", "1") == "1"
