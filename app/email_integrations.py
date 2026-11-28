import hashlib
import hmac
import time

INBOUND_WEBHOOK_TOLERANCE_SECONDS = 300
MIN_INBOUND_WEBHOOK_SECRET_LENGTH = 32


def verify_inbound_signature(
    secret: str,
    timestamp_header: str | None,
    signature_header: str | None,
    body: bytes,
    *,
    now_epoch: int | None = None,
) -> bool:
    if (
        timestamp_header is None
        or signature_header is None
        or not timestamp_header.isascii()
        or not timestamp_header.isdecimal()
        or not signature_header.isascii()
    ):
        return False
    try:
        timestamp = int(timestamp_header)
    except ValueError:
        return False
    if str(timestamp) != timestamp_header:
        return False

    now = int(time.time()) if now_epoch is None else now_epoch
    if abs(now - timestamp) > INBOUND_WEBHOOK_TOLERANCE_SECONDS:
        return False

    signed_content = timestamp_header.encode("ascii") + b"." + body
    digest = hmac.new(
        secret.encode("utf-8"), signed_content, hashlib.sha256
    ).hexdigest()
    expected_signature = f"sha256={digest}"
    return hmac.compare_digest(expected_signature, signature_header)
