"""
firebase_config.py

Initializes Firebase Admin / Firestore and provides a generic,
domain-agnostic way to pull "the current knowledge base" out of
Firestore so it can be handed to Gemini as context.

This module does NOT know or assume anything about collection names,
document shapes, or field names. The developer creates and maintains
their own collections/documents/fields in Firestore; this module simply
discovers and serializes whatever is there.
"""

import json
import os

import firebase_admin
from firebase_admin import credentials, firestore

# ---------------------------------------------------------------------------
# Tunable limits to keep the retrieved knowledge base within a sane size
# for the LLM context window. Adjust if your dataset is larger/smaller.
# ---------------------------------------------------------------------------
MAX_COLLECTIONS = 25
MAX_DOCS_PER_COLLECTION = 100
MAX_KB_CHARACTERS = 60000  # hard safety cap on the serialized knowledge text

_FIREBASE_KEY_PATH = os.path.join(os.path.dirname(__file__), "firebase-key.json")

_db = None
_init_error = None


def _looks_like_placeholder(path: str) -> bool:
    """Detect whether firebase-key.json is still the template placeholder
    rather than a real service-account key."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("type") == "REPLACE_WITH_YOUR_FIREBASE_SERVICE_ACCOUNT"
    except Exception:
        return True


def init_firebase():
    """Initialize the Firebase Admin app + Firestore client exactly once.
    Safe to call multiple times. Stores any initialization error instead
    of raising, so the Flask app can start and report a clear message
    instead of crashing on import."""
    global _db, _init_error

    if _db is not None or _init_error is not None:
        return

    try:
        if not os.path.exists(_FIREBASE_KEY_PATH):
            raise FileNotFoundError(
                "firebase-key.json not found. Replace the placeholder file "
                "with your real Firebase service-account key."
            )

        if _looks_like_placeholder(_FIREBASE_KEY_PATH):
            raise ValueError(
                "firebase-key.json is still the placeholder template. "
                "Replace it with your real Firebase service-account key."
            )

        if not firebase_admin._apps:
            cred = credentials.Certificate(_FIREBASE_KEY_PATH)
            firebase_admin.initialize_app(cred)

        _db = firestore.client()
    except Exception as exc:  # noqa: BLE001
        _init_error = str(exc)


def is_ready():
    init_firebase()
    return _db is not None


def get_init_error():
    init_firebase()
    return _init_error


def _serialize_value(value):
    """Make Firestore value types (Timestamp, GeoPoint, DocumentReference,
    etc.) JSON-serializable."""
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # noqa: BLE001
            return str(value)
    if hasattr(value, "path"):  # DocumentReference
        return str(value.path)
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize_value(v) for v in value]
    return value


def fetch_knowledge_base_text():
    """
    Dynamically discovers all top-level Firestore collections and pulls a
    bounded number of documents from each, returning a single compact
    text block describing the current knowledge base. This text is handed
    to Gemini as the primary factual source for the user's domain.

    Returns:
        (knowledge_text: str, error: str | None)
    """
    init_firebase()

    if _db is None:
        return "", (_init_error or "Firestore is not initialized.")

    try:
        collections = list(_db.collections())
    except Exception as exc:  # noqa: BLE001
        return "", f"Failed to list Firestore collections: {exc}"

    if not collections:
        return "(The knowledge base is currently empty. No collections found.)", None

    lines = []
    total_len = 0

    for coll in collections[:MAX_COLLECTIONS]:
        if total_len >= MAX_KB_CHARACTERS:
            lines.append("... (further collections truncated due to size limits) ...")
            break

        lines.append(f"\n## Collection: {coll.id}")
        try:
            docs = list(coll.limit(MAX_DOCS_PER_COLLECTION).stream())
        except Exception as exc:  # noqa: BLE001
            lines.append(f"(error reading collection '{coll.id}': {exc})")
            continue

        if not docs:
            lines.append("(empty collection)")
            continue

        for doc in docs:
            data = _serialize_value(doc.to_dict() or {})
            try:
                doc_json = json.dumps(data, ensure_ascii=False, default=str)
            except Exception:  # noqa: BLE001
                doc_json = str(data)

            entry = f"- doc_id={doc.id}: {doc_json}"
            lines.append(entry)
            total_len += len(entry)

            if total_len >= MAX_KB_CHARACTERS:
                lines.append("... (further documents truncated due to size limits) ...")
                break

    knowledge_text = "\n".join(lines).strip()
    return knowledge_text, None
