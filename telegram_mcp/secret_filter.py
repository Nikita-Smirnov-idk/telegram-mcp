"""Detect credentials in tool responses before the MCP server sends them."""

import html
import json
import re
import unicodedata
from urllib.parse import unquote

_MAX_TEXT = 1_000_000
_LABEL = (
    r"(?:[a-z0-9_.-]{0,80}[_.-])?"
    r"(?:password|pgpassword|passwd|passphrase|pwd|secret|token|client[ _-]?secret|"
    r"(?:api|account)[ _-]?key|api[ _-]?hash|"
    r"access[ _-]?key(?:[ _-]?id)?|private[ _-]?key|signing[ _-]?key|"
    r"secret[ _-]?access[ _-]?key|session[ _-]?string|database[ _-]?url|"
    r"connection[ _-]?string|dsn|credentials|authorization|seed[ _-]?phrase|"
    r"recovery[ _-]?(?:phrase|code)|(?:verification|login|2fa)[ _-]?code|otp|"
    r"пароль(?:[ \t]+(?:от|для)[ \t]+[\w.@ -]{1,40})?|"
    r"токен|ключ доступа|секрет|код (?:входа|подтверждения))"
    r"(?:[_.-][a-z0-9_.-]{1,40})?"
)
_SECRET_FIELD = re.compile(_LABEL, re.IGNORECASE)
_ASSIGNMENT = re.compile(
    rf"(?<![\w.-]){_LABEL}[\"'`]?\s*(?:=|:)\s*[\"'`]?(?=[^\s\"'`,;}}\]])",
    re.IGNORECASE,
)

_CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    r"|\b(?:Bearer|Basic)[ \t]+[A-Za-z0-9._+/=-]{12,}"
    r"|(?<![\w+.-])[a-z][a-z0-9+.-]{0,32}://[^\s:/@]+:[^\s/@]+@"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\b(?:AIza[A-Za-z0-9_-]{35}|npm_[A-Za-z0-9]{36})\b"
    r"|\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}|glpat-[\w-]{20,})"
    r"|\b(?:sk-[A-Za-z0-9_-]{20,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,})"
    r"|\b(?:xox[baprs]-[A-Za-z0-9-]{15,}|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)"
    r"|(?<!\d)\d{6,16}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"
    r"|(?<![A-Za-z0-9_-])1(?:[A-Za-z0-9_-]{351}|[A-Za-z0-9_-]{367})=(?![A-Za-z0-9_-])"
    r"|(?m:^[ \t]*```(?:\.env|env|dotenv)(?=[ \t\r\n]|$))",
    re.IGNORECASE,
)


def contains_secret(value) -> bool:
    """Scan strings and structured fields. Withhold output beyond the scan budget."""
    remaining = _MAX_TEXT
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, field in item.items():
                if field and _SECRET_FIELD.fullmatch(key):
                    return True
                pending.extend((key, field))
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            remaining -= len(item)
            if remaining < 0:
                return True
            if item.lstrip().startswith(("{", "[")):
                try:
                    decoded = json.loads(item)
                except json.JSONDecodeError:
                    pass
                else:
                    pending.append(decoded)
                    continue
            normalized = unicodedata.normalize("NFKC", html.unescape(unquote(item)))
            if _CREDENTIAL.search(normalized) or (
                ("=" in normalized or ":" in normalized) and _ASSIGNMENT.search(normalized)
            ):
                return True
    return False
