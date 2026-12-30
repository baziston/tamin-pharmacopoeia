"""اعلان تلگرام برای موارد نیازمند اقدام (اختیاری و بی‌صدا در نبود تنظیمات).

توکن ربات و Chat ID از متغیرهای محیطی TAMIN_TELEGRAM_BOT_TOKEN و
TAMIN_TELEGRAM_CHAT_ID خوانده می‌شوند و هرگز در کد یا پیام ذخیره نمی‌شوند.
متن پیام فقط شمارهٔ نسخه، وضعیت و لینک صفحهٔ نسخه را دارد؛ نام بیمار، کد ملی
و کد رهگیری در آن نمی‌آید. ارسال بهترین‌تلاش است و خطای شبکه مانع ادامهٔ کار
نمی‌شود.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

Transport = Callable[[str, dict[str, object], float], tuple[int, bytes]]

TELEGRAM_API_URL = "https://api.telegram.org/bot{token}/sendMessage"
REQUEST_TIMEOUT_SECONDS = 5.0


def telegram_settings(
    env: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """توکن و Chat ID را از محیط می‌خواند؛ اگر هر کدام خالی باشد None."""
    source = os.environ if env is None else env
    token = (source.get("TAMIN_TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (source.get("TAMIN_TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return None
    return token, chat_id


def _post_json(
    url: str,
    payload: dict[str, object],
    timeout: float,
) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def build_action_message(
    prescription_id: int,
    status_label: str,
    base_url: str,
) -> str:
    link = f"{base_url.rstrip('/')}/prescriptions/{prescription_id}"
    return f"نسخه شماره {prescription_id}\nوضعیت: {status_label}\n{link}"


def send_action_notification(
    prescription_id: int,
    status_label: str,
    *,
    base_url: str,
    transport: Transport | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """ارسال پیام اعلان؛ اگر تنظیمات نباشد بدون ارسال False برمی‌گرداند."""
    settings = telegram_settings(env)
    if settings is None:
        return False
    token, chat_id = settings
    text = build_action_message(prescription_id, status_label, base_url)
    payload: dict[str, object] = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    sender = transport or _post_json
    try:
        status_code, _body = sender(
            TELEGRAM_API_URL.format(token=token),
            payload,
            REQUEST_TIMEOUT_SECONDS,
        )
    except Exception:  # noqa: BLE001 - اعلان نباید جریان نسخه را متوقف کند
        return False
    return 200 <= int(status_code) < 300
