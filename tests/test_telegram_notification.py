"""تست‌های اعلان تلگرام برای موارد نیازمند اقدام."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from api import telegram_notifier  # noqa: E402
from api.main import app  # noqa: E402
from auth_utils import authenticate  # noqa: E402
from db.models import Base, Drug  # noqa: E402
from tamin_adapter.client import RetrievalOutcome, RetrievedItem  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"
TRACKING_CODE = "TRK-TELEGRAM-PRIVATE-77"
TOKEN = "123456:FAKE-TELEGRAM-TOKEN"
CHAT_ID = "-1009876543210"
PUBLIC_URL = "https://tamin.example.ir"


class FakeTransport:
    """انتقال‌دهندهٔ ساختگی تلگرام؛ درخواست‌ها را ثبت می‌کند و به شبکه وصل نمی‌شود."""

    def __init__(self, status_code: int = 200, error: Exception | None = None):
        self.calls: list[dict] = []
        self.status_code = status_code
        self.error = error

    def __call__(self, url: str, payload: dict, timeout: float):
        if self.error is not None:
            raise self.error
        self.calls.append({"url": url, "payload": payload, "timeout": timeout})
        return self.status_code, b'{"ok": true}'


def _make_db(db: Path) -> None:
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=1, e_prescription_only=0, special_disease=0,
            price_without_subsidy=19437, org_share_percent=70.0,
            gov_subsidy=1563, org_accepted_total=21000,
        ))
        session.add(Drug(
            code="01280", name="VERAPAMIL 2.5 mg INJECTION", insured="است",
            prescribe_cap="10", prescribe_cap_num=10.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
            price_without_subsidy=2500000, org_share_percent=70.0,
            gov_subsidy=290000, org_accepted_total=2790000,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = tmp_path / "telegram.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    monkeypatch.setenv("TAMIN_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TAMIN_TELEGRAM_CHAT_ID", CHAT_ID)
    monkeypatch.setenv("TAMIN_PUBLIC_URL", PUBLIC_URL)
    fake = FakeTransport()
    monkeypatch.setattr(telegram_notifier, "_post_json", fake)
    client = authenticate(TestClient(app), monkeypatch)
    return client, fake


def _new_prescription(c: TestClient) -> int:
    response = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": TRACKING_CODE,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _add_item(c: TestClient, pid: int, drug_code: str):
    return c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": drug_code, "quantity": "1", "is_electronic": True,
    })


def _assert_safe_message(text: str, pid: int, status_label: str) -> None:
    assert f"نسخه شماره {pid}" in text
    assert f"وضعیت: {status_label}" in text
    assert f"{PUBLIC_URL}/prescriptions/{pid}" in text
    assert VALID_NATIONAL_CODE not in text
    assert TRACKING_CODE not in text
    assert "بیمار محرمانه" not in text


def test_notifier_silently_skips_when_unconfigured():
    fake = FakeTransport()
    assert telegram_notifier.send_action_notification(
        5, "منتظر ورود دستی", base_url=PUBLIC_URL,
        transport=fake, env={}) is False
    assert fake.calls == []
    # نبود یکی از دو متغیر هم به معنی تنظیم‌نبودن است
    assert telegram_notifier.send_action_notification(
        5, "منتظر ورود دستی", base_url=PUBLIC_URL, transport=fake,
        env={"TAMIN_TELEGRAM_BOT_TOKEN": TOKEN}) is False
    assert telegram_notifier.send_action_notification(
        5, "منتظر ورود دستی", base_url=PUBLIC_URL, transport=fake,
        env={"TAMIN_TELEGRAM_CHAT_ID": CHAT_ID}) is False
    assert fake.calls == []


def test_notifier_message_contains_only_number_status_and_link(monkeypatch):
    fake = FakeTransport()
    monkeypatch.setattr(telegram_notifier, "_post_json", fake)
    ok = telegram_notifier.send_action_notification(
        7, "خطای دریافت", base_url=PUBLIC_URL + "/",
        env={"TAMIN_TELEGRAM_BOT_TOKEN": TOKEN,
             "TAMIN_TELEGRAM_CHAT_ID": CHAT_ID},
    )
    assert ok is True
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = call["payload"]
    assert payload["chat_id"] == CHAT_ID
    assert payload["text"] == (
        "نسخه شماره 7\n"
        "وضعیت: خطای دریافت\n"
        f"{PUBLIC_URL}/prescriptions/7"
    )


def test_notifier_returns_false_on_non_2xx_or_transport_error():
    env_vars = {
        "TAMIN_TELEGRAM_BOT_TOKEN": TOKEN,
        "TAMIN_TELEGRAM_CHAT_ID": CHAT_ID,
    }
    failing_status = FakeTransport(status_code=500)
    assert telegram_notifier.send_action_notification(
        8, "خطای دریافت", base_url=PUBLIC_URL,
        transport=failing_status, env=env_vars) is False
    broken = FakeTransport(error=RuntimeError("network down"))
    assert telegram_notifier.send_action_notification(
        8, "خطای دریافت", base_url=PUBLIC_URL,
        transport=broken, env=env_vars) is False


def test_retrieval_action_outcomes_notify_without_patient_identity(env,
                                                                   monkeypatch):
    c, fake = env
    pid = _new_prescription(c)

    outcomes = [
        ("awaiting_manual", "منتظر ورود دستی"),
        ("needs_session", "نیازمند نشست معتبر"),
        ("failed", "خطای دریافت"),
    ]
    for status, _label in outcomes:
        monkeypatch.setattr(
            "api.main.fetch_tamin_prescription",
            lambda national_code, tracking_code, s=status: RetrievalOutcome(
                status=s, message="پیام سرویس", raw_response="{}",
                http_status=200, patient_name="بیمار محرمانه",
            ),
        )
        response = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
        assert response.status_code == 200, response.text

    assert len(fake.calls) == 3
    for call, (_status, label) in zip(fake.calls, outcomes):
        assert call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        payload = call["payload"]
        assert payload["chat_id"] == CHAT_ID
        assert len(payload["text"].splitlines()) == 3
        _assert_safe_message(payload["text"], pid, label)


def test_retrieval_success_with_human_review_item_notifies(env, monkeypatch):
    c, fake = env
    pid = _new_prescription(c)
    outcome = RetrievalOutcome(
        status="success", message="دریافت شد", raw_response="{}",
        http_status=200,
        patient_name="بیمار محرمانه",
        items=(RetrievedItem(
            drug_code="01279", drug_name="VERAPAMIL 40 mg TABLET",
            quantity=Decimal("1"), is_electronic=True,
        ),),
    )
    monkeypatch.setattr("api.main.fetch_tamin_prescription",
                        lambda national_code, tracking_code: outcome)
    response = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "retrieved"
    assert any(item["status"] == "human_review" for item in body["items"])

    assert len(fake.calls) == 1
    text = fake.calls[0]["payload"]["text"]
    assert len(text.splitlines()) == 3
    _assert_safe_message(text, pid, "نیازمند بررسی انسانی")


def test_retrieval_success_without_review_items_is_silent(env, monkeypatch):
    c, fake = env
    pid = _new_prescription(c)
    outcome = RetrievalOutcome(
        status="success", message="دریافت شد", raw_response="{}",
        http_status=200,
        items=(RetrievedItem(
            drug_code="01280", drug_name="VERAPAMIL 2.5 mg INJECTION",
            quantity=Decimal("1"), is_electronic=True,
        ),),
    )
    monkeypatch.setattr("api.main.fetch_tamin_prescription",
                        lambda national_code, tracking_code: outcome)
    response = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert response.status_code == 200, response.text
    assert all(item["status"] != "human_review"
               for item in response.json()["items"])
    assert fake.calls == []


def test_human_review_item_added_notifies_but_confirmed_item_does_not(env):
    c, fake = env
    pid = _new_prescription(c)

    confirmed = _add_item(c, pid, "01280")
    assert confirmed.status_code == 201, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert fake.calls == []

    review = _add_item(c, pid, "01279")
    assert review.status_code == 201, review.text
    assert review.json()["status"] == "human_review"
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert call["payload"]["chat_id"] == CHAT_ID
    text = call["payload"]["text"]
    assert len(text.splitlines()) == 3
    _assert_safe_message(text, pid, "نیازمند بررسی انسانی")


def test_notifications_skipped_when_unset_and_failures_do_not_break_flow(
        env, monkeypatch):
    c, fake = env
    monkeypatch.delenv("TAMIN_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TAMIN_TELEGRAM_CHAT_ID", raising=False)
    pid = _new_prescription(c)
    review = _add_item(c, pid, "01279")
    assert review.status_code == 201, review.text
    assert fake.calls == []

    # با تنظیمات کامل ولی خطای شبکه، جریان نسخه نباید متوقف شود
    monkeypatch.setenv("TAMIN_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TAMIN_TELEGRAM_CHAT_ID", CHAT_ID)
    monkeypatch.setattr(telegram_notifier, "_post_json",
                        FakeTransport(error=RuntimeError("network down")))
    second = _add_item(c, pid, "01279")
    assert second.status_code == 201, second.text
    monkeypatch.setattr(
        "api.main.fetch_tamin_prescription",
        lambda national_code, tracking_code: RetrievalOutcome(
            status="awaiting_manual", message="ورود دستی", raw_response="{}",
            http_status=200,
        ),
    )
    retrieval = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert retrieval.status_code == 200, retrieval.text
    assert retrieval.json()["status"] == "awaiting_manual"
