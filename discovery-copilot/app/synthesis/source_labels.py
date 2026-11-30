"""Human-readable source labels for Discovery's public answers."""

import re
from urllib.parse import unquote


_STORAGE_PREFIX = re.compile(r"^(?:[a-f0-9]{64}|[a-f0-9]{32}|[a-f0-9]{16})_", re.IGNORECASE)
_STORAGE_HASH_NAME = re.compile(r"^[a-f0-9]{16,64}(?:\.pdf)?$", re.IGNORECASE)
_INTERNAL_ID = r"(?:(?:card|chunk|doc|evl|claim|pack)[_-][a-f0-9]{12,}(?:[_-][\w-]+)?|doc_slide_[\w-]+)"


def source_filename(name: str | None) -> str:
    """Display the original filename when known, with storage decoration removed."""
    basename = unquote((name or "").replace("\\", "/").rsplit("/", 1)[-1]).strip()
    cleaned = _STORAGE_PREFIX.sub("", basename)
    if cleaned != basename or "_-_" in cleaned:
        cleaned = " ".join(cleaned.replace("_", " ").split())
    if not cleaned or _STORAGE_HASH_NAME.fullmatch(cleaned) or re.fullmatch(_INTERNAL_ID, cleaned.rsplit(".", 1)[0]):
        return "Source document"
    return cleaned


def public_citation_text(text: str, labels: dict[str, str]) -> str:
    """Replace known internal IDs and stored names, hiding unresolved citation IDs."""
    known = [re.escape(key) for key in sorted(labels, key=len, reverse=True) if key]
    pattern = r"(?<![\w-])(?:" + "|".join([*known, _INTERNAL_ID]) + r")(?![\w-])"
    return re.sub(pattern, lambda match: labels.get(match.group(), "Source document"), text)
