"""Thin wrapper around the Gemini SDK (embeddings + generation) with retries."""
from __future__ import annotations

import os
import time

import mimetypes
from pathlib import Path

from google import genai
from google.genai import types

import config
import random

_client = None
_embedder = None
EMBED_BATCH = 50
RETRYABLE = {429, 500, 502, 503, 504}


def client() -> genai.Client:
    global _client
    if _client is None:
        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set. Put it in the .env file.")
        _client = genai.Client(api_key=key)
    return _client


def _retry(fn, attempts: int = 2):
    delay = 1.0
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:                    # SDK raises errors.APIError subclasses
            code = getattr(exc, "code", None)
            if code not in RETRYABLE or i == attempts - 1:
                raise
            time.sleep(delay + random.random())
            delay *= 2


def embed_texts(texts: list[str], task_type: str) -> list[list[float]]:
    """Embed documents and queries using the configured embedding backend."""
    if config.EMBED_PROVIDER == "sentence_transformers":
        global _embedder
        if _embedder is None:
            from sentence_transformers import SentenceTransformer
            _embedder = SentenceTransformer(config.EMBED_MODEL)

        return _embedder.encode(
            texts,
            batch_size=EMBED_BATCH,
            normalize_embeddings=True,
            convert_to_numpy=True,
        ).tolist()
    if config.EMBED_PROVIDER != "gemini":
        raise ValueError(f"unsupported embedding provider: {config.EMBED_PROVIDER}")

    embed_dim = int(os.getenv("EMBED_DIM", "768"))
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        batch = texts[start:start + EMBED_BATCH]
        resp = _retry(lambda: client().models.embed_content(
            model=config.EMBED_MODEL,
            contents=batch,
            config=types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=embed_dim,
            ),
        ))
        vectors.extend([list(e.values) for e in resp.embeddings])
    return vectors

def warmup_embeddings() -> None:
    """Load the local embedding model before the first user question."""
    if config.EMBED_PROVIDER == "sentence_transformers":
        embed_texts(["warmup"], "RETRIEVAL_QUERY")

# def generate(system_instruction: str, prompt: str) -> str:
#     resp = _retry(lambda: client().models.generate_content(
#         model=config.CHAT_MODEL,
#         contents=prompt,
#         config=types.GenerateContentConfig(
#             system_instruction=system_instruction,
#             temperature=0.2,
#         ),
#     ))
#     return (resp.text or "").strip()

def generate_stream(
        system_instruction: str, 
        prompt: str,
        image_paths: list[str] | None = None,
    ):

    """Yield generated text chunks as soon as Gemini returns them."""
    yielded = False

    try:
        contents = [types.Part.from_text(text=prompt)]
        for image_path in image_paths or []:
            path = Path(image_path)
            if not path.is_file():
                continue
            mime_type, _ = mimetypes.guess_type(str(path))
            if not mime_type or not mime_type.startswith("image/"):
                continue

            try:
                contents.append(
                    types.Part.from_bytes(
                        data=path.read_bytes(),
                        mime_type=mime_type,
                    )
                )
            except OSError:
                continue

        stream = client().models.generate_content_stream(
            model=config.CHAT_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.2,
                max_output_tokens=500,
            ),
        )
        for chunk in stream:
            text = getattr(chunk, "text", "") or ""
            if text:
                yielded = True
                yield text
        return
    
    except Exception as exc:
        code = getattr(exc, "code", None)
        # Do not retry after displaying partial output.
        if yielded or code not in RETRYABLE:
            raise
        time.sleep(1.0 + random.random())