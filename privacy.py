from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote_plus

from data_paths import protected_data_roots


REDACTED_VALUE = "[敏感值已省略]"
REDACTED_LINE = "[检测到敏感内容，已省略]"

_CHINESE_SENSITIVE_KEYS = r"密码|口令|验证码|动态码|支付码|安全码"
# Match concepts only in the free-text fallback. Keep assignments, URL
# parameters and all other redaction checks intact, including on the same line.
_CONCEPT = re.compile(r"密码学(?![a-zA-Z0-9_=：:])|验证码(?:的)?(?:识别|生成|验证|工作)原理")
_ENGLISH_SENSITIVE_KEYS = (
    r"password|passwd|passcode|otp|verification\s*code|pin|cvv|cookie|authorization|bearer|"
    r"access[_ -]?token|refresh[_ -]?token|api[_ -]?key|client[_ -]?secret|private[_ -]?key|secret"
)
SENSITIVE_KEY_PATTERN = re.compile(
    rf"(?:{_CHINESE_SENSITIVE_KEYS}|(?<![A-Za-z0-9])(?:{_ENGLISH_SENSITIVE_KEYS})(?![A-Za-z0-9]))",
    flags=re.I,
)
SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"(?P<prefix>(?:[\"']?"
    rf"(?:{_CHINESE_SENSITIVE_KEYS}|(?<![A-Za-z0-9])(?:{_ENGLISH_SENSITIVE_KEYS})(?![A-Za-z0-9]))"
    r"[\"']?\s*(?:=|:)\s*))(?P<value>.*)$",
    flags=re.I,
)
CHINESE_ID_PATTERN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
CARD_NUMBER_PATTERN = re.compile(
    r"(?<!\d)(?!(?:19|20)\d{2}[- ]\d{1,2}[- ]\d{1,2}\b)(?:\d[ -]?){13,19}(?!\d)"
)
# Candidates only.  A long run of these characters is just as often a link,
# a model name, a long identifier or a Markdown table rule, so every match is
# judged by ``_redact_long_secrets`` before anything is hidden.
LONG_SECRET_PATTERN = re.compile(r"(?<![\w-])[A-Za-z0-9_\-./+=]{24,}(?![\w-])")
LONG_SECRET_PLACEHOLDER = "[疑似密钥已省略]"
_SECRET_PIECE_SEPARATORS = re.compile(r"([/.])")
_SECRET_INNER_PUNCTUATION = re.compile(r"[-_+=]")
_HEX_SECRET_PATTERN = re.compile(r"[0-9a-f]{32,}|[0-9A-F]{32,}")
_RANDOM_PIECE_MIN_LENGTH = 20
# Identifiers split into real words (``XMLHttpRequestEventTarget`` ->
# XML/Http/Request/Event/Target, about five characters each).  Generated keys
# split into one-to-three character fragments.  Calibrated on long mixed-case
# names from the Python standard library against random base64/urlsafe keys:
# under 0.2% of names and about 0.6% of keys land on the wrong side.
_WORD_TOKEN_PATTERN = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_RANDOM_MEAN_TOKEN_LENGTH = 3.2
_SHORT_PART_LENGTH = 6
PASSWORD_GLYPH_PATTERN = re.compile(r"[•●▪*]{4,}")
JWT_PATTERN = re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?![\w-])")
KNOWN_TOKEN_PATTERN = re.compile(
    r"(?<![\w-])(?:"
    r"sk-(?:proj-)?[A-Za-z0-9_-]{12,}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|"
    r"AKIA[A-Z0-9]{16}|"
    r"AIza[A-Za-z0-9_-]{20,}"
    r")(?![\w-])"
)
URL_CREDENTIAL_PATTERN = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<user>[^\s:/@]+):(?P<password>[^\s/@]+)@"
)
URL_PATTERN = re.compile(r"\bhttps?://[^\s<>\"'，。！？；、]+", re.I)
URL_TRAILING_PUNCTUATION = frozenset(".,;:!?，。！？；、)]}")
SENSITIVE_QUERY_KEYS = frozenset(
    {
        "token",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "session",
        "sessionid",
        "sessiontoken",
        "code",
        "authcode",
        "oauthcode",
        "sig",
        "signature",
        "auth",
        "authorization",
        "key",
        "apikey",
        "accesskey",
        "secretkey",
        "publickey",
        "clientsecret",
        "password",
        "passwd",
        "credential",
        "credentials",
        "jwt",
    }
)
PRIVATE_KEY_BEGIN_PATTERN = re.compile(r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----", re.I)
PRIVATE_KEY_END_PATTERN = re.compile(r"-----END(?: [A-Z0-9]+)* PRIVATE KEY-----", re.I)

SENSITIVE_DIRECTORY_NAMES = frozenset(
    {".aws", ".azure", ".docker", ".gnupg", ".kube", ".ssh", "private"}
)
SENSITIVE_EXACT_FILE_NAMES = frozenset(
    {
        ".git-credentials",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "api_token",
        "credentials.json",
        "glossa_api_token",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
        "secrets.json",
    }
)
SENSITIVE_FILE_SUFFIXES = frozenset(
    {".jks", ".key", ".kdbx", ".keystore", ".p12", ".pem", ".pfx"}
)


def _line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith(("\r", "\n")):
        return line[:-1], line[-1]
    return line, ""


def _indentation(line: str) -> str:
    match = re.match(r"\s*", line)
    return match.group(0) if match else ""


def _is_sensitive_query_key(raw_key: str) -> bool:
    try:
        decoded = unquote_plus(raw_key)
    except (TypeError, ValueError):
        decoded = raw_key
    normalized = re.sub(r"[^a-z0-9]", "", decoded.casefold())
    if normalized in SENSITIVE_QUERY_KEYS:
        return True
    words = [word for word in re.split(r"[^a-z0-9]+", decoded.casefold()) if word]
    if words and words[-1] in {"token", "session", "code", "sig", "signature", "auth", "key"}:
        return True
    # Signed-cloud URLs commonly namespace these names (for example
    # X-Amz-Signature).  Restrict suffix matching to unambiguous credential
    # words so an unrelated key such as ``monkey`` is not redacted.
    return normalized.endswith(("accesstoken", "refreshtoken", "sessiontoken", "signature"))


def _redact_url_query(url: str) -> tuple[str, bool]:
    candidate = url
    suffix = ""
    while candidate and candidate[-1] in URL_TRAILING_PUNCTUATION:
        suffix = candidate[-1] + suffix
        candidate = candidate[:-1]

    query_start = candidate.find("?")
    if query_start < 0:
        return url, False
    fragment_start = candidate.find("#", query_start + 1)
    if fragment_start < 0:
        fragment_start = len(candidate)

    query = candidate[query_start + 1 : fragment_start]
    parts = re.split(r"([&;])", query)
    found = False
    for index in range(0, len(parts), 2):
        field = parts[index]
        if "=" not in field:
            continue
        key, value = field.split("=", 1)
        if not _is_sensitive_query_key(key):
            continue
        parts[index] = f"{key}={REDACTED_VALUE}"
        found = found or bool(value)

    if not found:
        return url, False
    redacted_query = "".join(parts)
    return (
        candidate[: query_start + 1]
        + redacted_query
        + candidate[fragment_start:]
        + suffix,
        True,
    )


def _redact_sensitive_url_queries(text: str) -> tuple[str, bool]:
    found = False

    def replace(match: re.Match[str]) -> str:
        nonlocal found
        redacted, changed = _redact_url_query(match.group(0))
        found = found or changed
        return redacted

    return URL_PATTERN.sub(replace, text), found


def _looks_random(piece: str) -> bool:
    """Mixed case that does not break into words, the way generated keys look."""

    parts = [part for part in _SECRET_INNER_PUNCTUATION.split(piece) if part]
    core = "".join(parts)
    if len(core) < _RANDOM_PIECE_MIN_LENGTH:
        return False
    if not any(c.isupper() for c in core) or not any(c.islower() for c in core):
        return False
    # "-" and "_" already mark word boundaries ("DeepSeek-R1-Distill-Qwen-32B",
    # "EVP_PKEY_CTX_set_rsa_oaep_md"), so a short part such as "R1" or "32B"
    # is one word rather than three fragments.
    part_tokens = [
        1 if len(part) <= _SHORT_PART_LENGTH else len(_WORD_TOKEN_PATTERN.findall(part))
        for part in parts
    ]
    if len(parts) >= 3 and max(part_tokens) <= 2:
        return False
    return len(core) / max(1, sum(part_tokens)) < _RANDOM_MEAN_TOKEN_LENGTH


def _looks_like_hex_secret(piece: str) -> bool:
    if not _HEX_SECRET_PATTERN.fullmatch(piece):
        return False
    digit_share = sum(character.isdigit() for character in piece) / len(piece)
    return 0.2 <= digit_share <= 0.9


def _redact_long_secrets(text: str) -> str:
    """Hide generated keys inside long runs, keeping links and identifiers intact.

    A run is split on ``/`` and ``.`` so a path or URL is judged one segment
    at a time and only the random-looking segment is replaced.  Hex digests
    are left alone inside links (commit and content hashes), and standard
    base64 that happens to contain ``/`` is judged as a whole outside links.
    """

    url_spans = [match.span() for match in URL_PATTERN.finditer(text)]

    def replace(match: re.Match[str]) -> str:
        candidate = match.group(0)
        in_url = any(start <= match.start() < end for start, end in url_spans)
        pieces = _SECRET_PIECE_SEPARATORS.split(candidate)
        changed = False
        for index in range(0, len(pieces), 2):
            piece = pieces[index]
            if _looks_random(piece) or (not in_url and _looks_like_hex_secret(piece)):
                pieces[index] = LONG_SECRET_PLACEHOLDER
                changed = True
        if in_url:
            # Keep the host and path readable; only the key segment goes.
            return "".join(pieces) if changed else candidate
        if changed:
            # Outside a link a "/" may be part of the key itself (base64),
            # so hide the whole run rather than leave a fragment behind.
            return LONG_SECRET_PLACEHOLDER
        if "/" in candidate and "." not in candidate and _looks_random(candidate.replace("/", "")):
            return LONG_SECRET_PLACEHOLDER
        return candidate

    return LONG_SECRET_PATTERN.sub(replace, text)


def _mask_urls_for_key_detection(text: str) -> str:
    """Hide URL query keys while preserving character offsets for assignments."""

    return URL_PATTERN.sub(lambda match: " " * len(match.group(0)), text)


def redact_sensitive_text(text: str) -> tuple[str, bool]:
    """Redact credentials while preserving indentation, blank lines, and newlines."""

    normalized = str(text or "").replace("\x00", "")
    output: list[str] = []
    found_sensitive = False
    private_key_block = False
    redact_next_value = False

    for raw_line in normalized.splitlines(keepends=True):
        body, ending = _line_ending(raw_line)
        stripped = body.strip()
        indent = _indentation(body)

        if private_key_block:
            output.append(f"{indent}[私钥块内容已省略]{ending}")
            found_sensitive = True
            if PRIVATE_KEY_END_PATTERN.search(body):
                private_key_block = False
            continue

        if PRIVATE_KEY_BEGIN_PATTERN.search(body):
            private_key_block = True
            found_sensitive = True
            output.append(f"{indent}[私钥块内容已省略]{ending}")
            continue

        if redact_next_value and stripped:
            output.append(f"{indent}{REDACTED_VALUE}{ending}")
            found_sensitive = True
            redact_next_value = False
            continue
        if not stripped:
            output.append(body + ending)
            continue

        detection_body = _mask_urls_for_key_detection(body)
        assignment = SENSITIVE_ASSIGNMENT_PATTERN.search(detection_body)
        if assignment is not None:
            prefix, _ = _redact_sensitive_url_queries(body[: assignment.start("value")])
            value = assignment.group("value").strip()
            output.append(f"{prefix}{REDACTED_VALUE}{ending}")
            found_sensitive = True
            if not value or value in {'""', "''", "|", ">"}:
                redact_next_value = True
            continue

        if SENSITIVE_KEY_PATTERN.search(_CONCEPT.sub(" ", detection_body)):
            output.append(f"{indent}{REDACTED_LINE}{ending}")
            found_sensitive = True
            continue

        replaced, url_sensitive = _redact_sensitive_url_queries(body)
        found_sensitive = found_sensitive or url_sensitive
        replaced = CHINESE_ID_PATTERN.sub("[身份证号已省略]", replaced)
        replaced = CARD_NUMBER_PATTERN.sub("[银行卡号已省略]", replaced)
        replaced = PASSWORD_GLYPH_PATTERN.sub("[密码框内容已省略]", replaced)
        replaced = URL_CREDENTIAL_PATTERN.sub(r"\g<scheme>[登录凭据已省略]@", replaced)
        replaced = JWT_PATTERN.sub("[JWT 已省略]", replaced)
        replaced = KNOWN_TOKEN_PATTERN.sub("[访问令牌已省略]", replaced)
        replaced = _redact_long_secrets(replaced)
        if replaced != body:
            found_sensitive = True
        output.append(replaced + ending)

    # ``splitlines`` returns no rows for an empty string and keeps no synthetic
    # trailing line, which is exactly what callers need.
    return "".join(output), found_sensitive


def _sensitive_path_reason_unresolved(path: Path) -> str | None:
    parts = [part.casefold() for part in path.parts]
    if any(part in SENSITIVE_DIRECTORY_NAMES for part in parts):
        return "sensitive_directory"

    name = path.name.casefold()
    if name == ".env" or name.startswith(".env."):
        return "environment_file"
    if name in SENSITIVE_EXACT_FILE_NAMES:
        return "credential_file"
    if name.startswith(("client_secret", "service_account", "service-account")):
        return "credential_file"
    if name.endswith((".local.json", ".secrets.json", ".secret.json")):
        return "local_secret_config"
    if path.suffix.casefold() in SENSITIVE_FILE_SUFFIXES:
        return "private_key_or_keystore"
    return None


def sensitive_path_reason(path: Path) -> str | None:
    """Classify sensitive original and resolved paths, including junction aliases."""

    original = Path(path).absolute()
    resolved = resolved_read_path(original)
    reason = _sensitive_path_reason_unresolved(original) or _sensitive_path_reason_unresolved(resolved)
    if reason:
        return reason
    roots = protected_data_roots()
    if any(candidate.is_relative_to(root) for candidate in (original, resolved) for root in roots):
        return "protected_app_data"
    return None


def resolved_read_path(path: Path) -> Path:
    try:
        return Path(path).resolve(strict=False)
    except OSError:
        return Path(path).absolute()
