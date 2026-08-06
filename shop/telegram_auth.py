"""
Verification of Telegram WebApp `initData` payloads.

Reference: https://core.telegram.org/bots/webapps#validating-data-received-via-the-web-app
"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from django.conf import settings


class TelegramAuthError(ValueError):
    """Raised whenever an initData payload cannot be trusted."""


def _build_secret_key(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()


def validate_init_data(init_data: str) -> dict:
    """
    Validate the `initData` string Telegram injects into the WebApp and
    return the decoded fields (including the nested `user` dict) on success.

    Raises TelegramAuthError if the payload is missing, malformed, has an
    invalid signature, or has expired.
    """
    if not init_data or not isinstance(init_data, str):
        raise TelegramAuthError("initData is required.")

    if not settings.TELEGRAM_BOT_TOKEN:
        raise TelegramAuthError("Server is missing TELEGRAM_BOT_TOKEN configuration.")

    pairs = parse_qsl(init_data, strict_parsing=True, keep_blank_values=True)
    data = dict(pairs)

    received_hash = data.pop("hash", None)
    if not received_hash:
        raise TelegramAuthError("initData is missing the hash field.")

    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret_key = _build_secret_key(settings.TELEGRAM_BOT_TOKEN)
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        raise TelegramAuthError("Invalid Telegram signature.")

    auth_date = data.get("auth_date")
    if not auth_date or not auth_date.isdigit():
        raise TelegramAuthError("initData is missing a valid auth_date.")

    age = time.time() - int(auth_date)
    if age > settings.TELEGRAM_AUTH_MAX_AGE:
        raise TelegramAuthError("initData has expired, please reopen the app.")
    if age < -60:
        raise TelegramAuthError("initData auth_date is in the future.")

    user_raw = data.get("user")
    if not user_raw:
        raise TelegramAuthError("initData is missing the user field.")

    try:
        data["user"] = json.loads(user_raw)
    except (TypeError, ValueError) as exc:
        raise TelegramAuthError("initData user field is not valid JSON.") from exc

    if "id" not in data["user"]:
        raise TelegramAuthError("Telegram user payload is missing an id.")

    return data
