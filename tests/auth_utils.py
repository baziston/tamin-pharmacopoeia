"""کمک‌کنندهٔ تست‌ها برای ورود با حساب مدیر آزمایشی."""
from __future__ import annotations

TEST_ADMIN_USERNAME = "test_pharmacist"
TEST_ADMIN_PASSWORD = "Test-Password-123!"
TEST_ADMIN_FULL_NAME = "کاربر آزمایشی"


def authenticate(client, monkeypatch):
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("TAMIN_ADMIN_FULL_NAME", TEST_ADMIN_FULL_NAME)
    response = client.post("/api/v1/auth/login", json={
        "username": TEST_ADMIN_USERNAME,
        "password": TEST_ADMIN_PASSWORD,
    })
    assert response.status_code == 200, response.text
    return client
