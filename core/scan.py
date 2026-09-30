"""Turning whatever a scanner or phone produced into a tag."""

import re
from urllib.parse import unquote

TAG_URL = re.compile(r"/t/([^/?#\s]+)", re.IGNORECASE)


def extract_tag(code):
    """Accept a bare tag ("it-00042") or a label URL ("http://inventory/t/IT-00042")."""
    code = (code or "").strip()
    match = TAG_URL.search(code)
    if match:
        code = unquote(match.group(1))
    return code.strip().upper()
