"""بارگذاری تنظیمات آداپتور از متغیرهای محیطی یا فایل‌های تنظیمات/نشست.

هیچ رمز یا نشستی در کد ذخیره نمی‌شود؛ همه از محیط یا فایل نشست خوانده می‌شود
و در پیام خطاها یا لاگ‌ها نمایش داده نمی‌شود.
"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class AdapterConfig:
    url: str | None
    method: str
    timeout: float
    verify_tls: bool
    headers: dict[str, str]
    field_map: dict | None
    national_code_field: str
    tracking_code_field: str


_VALID_METHODS = {"POST", "GET"}
_VALID_AUTH_MODES = {"auto", "none", "cookie", "bearer", "basic"}


def _read_json_file(path_text: str, label: str):
    path = Path(path_text)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"فایل {label} پیدا نشد.") from None
    except (OSError, ValueError):
        raise ConfigError(f"فایل {label} قابل خواندن نیست.") from None


def load_config(env: Mapping[str, str] | None = None) -> AdapterConfig:
    env = env if env is not None else os.environ

    url = (env.get("TAMIN_PRESCRIPTION_URL") or "").strip() or None
    method = (env.get("TAMIN_PRESCRIPTION_METHOD") or "POST").strip().upper()
    if method not in _VALID_METHODS:
        raise ConfigError("روش درخواست تنظیم‌شده معتبر نیست (TAMIN_PRESCRIPTION_METHOD).")

    try:
        timeout = float(env.get("TAMIN_PRESCRIPTION_TIMEOUT") or "20")
        if timeout <= 0:
            raise ValueError
    except ValueError:
        timeout = 20.0

    verify_raw = (env.get("TAMIN_PRESCRIPTION_VERIFY_TLS") or "1").strip().lower()
    verify_tls = verify_raw not in {"0", "false", "no", "off"}

    auth_mode = (env.get("TAMIN_PRESCRIPTION_AUTH_MODE") or "auto").strip().lower()
    if auth_mode not in _VALID_AUTH_MODES:
        raise ConfigError("روش ورود تنظیم‌شده معتبر نیست (TAMIN_PRESCRIPTION_AUTH_MODE).")

    headers: dict[str, str] = {}
    if auth_mode != "none":
        session_file = (env.get("TAMIN_PRESCRIPTION_SESSION_FILE") or "").strip()
        if session_file:
            data = _read_json_file(session_file, "نشست سامانهٔ تأمین")
            if not isinstance(data, dict):
                raise ConfigError("فایل نشست سامانهٔ تأمین باید یک شیء JSON باشد.")
            for key, value in data.items():
                if value is not None and str(value).strip():
                    headers[str(key)] = str(value)

        cookie = (env.get("TAMIN_PRESCRIPTION_COOKIE") or "").strip()
        if cookie and "Cookie" not in headers and "cookie" not in headers:
            headers["Cookie"] = cookie

        token = (env.get("TAMIN_PRESCRIPTION_TOKEN") or "").strip()
        if token and "Authorization" not in headers:
            headers["Authorization"] = f"Bearer {token}"

        username = (env.get("TAMIN_PRESCRIPTION_USERNAME") or "").strip()
        password = env.get("TAMIN_PRESCRIPTION_PASSWORD") or ""
        if username and password and "Authorization" not in headers:
            raw = f"{username}:{password}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")

        lower_keys = {key.lower() for key in headers}
        if auth_mode == "cookie" and "cookie" not in lower_keys:
            raise ConfigError("برای روش ورود cookie، اطلاعات نشست (Cookie) تنظیم نشده است.")
        if auth_mode == "bearer" and "authorization" not in lower_keys:
            raise ConfigError("برای روش ورود bearer، توکن نشست تنظیم نشده است.")
        if auth_mode == "basic":
            has_basic = (username and password) or "authorization" in lower_keys
            if not has_basic:
                raise ConfigError("برای روش ورود basic، نام کاربری و رمز تنظیم نشده است.")

    field_map = None
    field_map_path = (env.get("TAMIN_PRESCRIPTION_FIELD_MAP") or "").strip()
    if field_map_path:
        data = _read_json_file(field_map_path, "نقشهٔ فیلدهای پاسخ")
        if not isinstance(data, dict):
            raise ConfigError("فایل نقشهٔ فیلدها باید یک شیء JSON باشد.")
        field_map = data

    national_field = (env.get("TAMIN_PRESCRIPTION_NATIONAL_CODE_FIELD")
                      or "national_code").strip() or "national_code"
    tracking_field = (env.get("TAMIN_PRESCRIPTION_TRACKING_CODE_FIELD")
                      or "tracking_code").strip() or "tracking_code"

    return AdapterConfig(
        url=url,
        method=method,
        timeout=timeout,
        verify_tls=verify_tls,
        headers=headers,
        field_map=field_map,
        national_code_field=national_field,
        tracking_code_field=tracking_field,
    )
