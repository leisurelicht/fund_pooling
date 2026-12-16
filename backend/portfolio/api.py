"""Request fingerprints for idempotent portfolio writes."""

import hashlib
import json
from typing import Any


def fingerprint(data: dict[str, Any]) -> str:
    """Keep normalized submitted facts so an omitted field remains distinct on a keyed retry."""
    facts = {k: v for k, v in data.items() if k not in {"client_request_id", "version"}}
    normalized = json.dumps(facts, sort_keys=True, default=str)
    return hashlib.sha256(normalized.encode()).hexdigest()
