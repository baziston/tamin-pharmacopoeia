"""تست‌های آداپتور دریافت نسخه از سامانهٔ تأمین اجتماعی (با دادهٔ ناشناس‌سازی‌شده)."""
from __future__ import annotations

import io
import json
import sqlite3
import sys
import urllib.error
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from auth_utils import authenticate  # noqa: E402

from api.main import app  # noqa: E402
from db.models import Base, Drug  # noqa: E402
from tamin_adapter.client import (  # noqa: E402
    RetrievalOutcome,
    RetrievedItem,
    normalize_prescription_payload,
    retrieve_prescription,
)
from tamin_adapter.config import AdapterConfig, ConfigError, load_config  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body
        self.closed = False

    def getcode(self):
        return self.status

    def read(self):
        return self._body

    def close(self):
        self.closed = True


def _config(**overrides) -> AdapterConfig:
    data = {
        "url": "https://tamin.example.test/prescription",
        "method": "POST",
        "timeout": 5.0,
        "verify_tls": True,
        "headers": {},
        "field_map": None,
        "national_code_field": "national_code",
        "tracking_code_field": "tracking_code",
    }
    data.update(overrides)
    return AdapterConfig(**data)


# --------------------------------------------------------------------------- #
# تنظیمات
# --------------------------------------------------------------------------- #
def test_config_loads_session_and_field_map_from_files(tmp_path):
    session_file = tmp_path / "session.json"
    session_file.write_text(json.dumps({
        "Cookie": "session=secret-value",
        "X-Clinic": "sample",
    }), encoding="utf-8")
    field_map = tmp_path / "map.json"
    field_map.write_text(json.dumps({
        "header": {"doctor_name": "physician.name"},
        "items_path": "result.rows",
    }), encoding="utf-8")

    env = {
        "TAMIN_PRESCRIPTION_URL": "https://tamin.example.test/prescription",
        "TAMIN_PRESCRIPTION_METHOD": "get",
        "TAMIN_PRESCRIPTION_AUTH_MODE": "cookie",
        "TAMIN_PRESCRIPTION_SESSION_FILE": str(session_file),
        "TAMIN_PRESCRIPTION_FIELD_MAP": str(field_map),
        "TAMIN_PRESCRIPTION_TIMEOUT": "12",
        "TAMIN_PRESCRIPTION_NATIONAL_CODE_FIELD": "nationalId",
        "TAMIN_PRESCRIPTION_TRACKING_CODE_FIELD": "trackingCode",
    }
    config = load_config(env)
    assert config.url == "https://tamin.example.test/prescription"
    assert config.method == "GET"
    assert config.timeout == 12.0
    assert config.verify_tls is True
    assert config.headers["Cookie"] == "session=secret-value"
    assert config.headers["X-Clinic"] == "sample"
    assert config.field_map["items_path"] == "result.rows"
    assert config.national_code_field == "nationalId"
    assert config.tracking_code_field == "trackingCode"


def test_config_auth_modes_validate_required_credentials(tmp_path):
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_AUTH_MODE": "cookie"})
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_AUTH_MODE": "bearer"})
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_AUTH_MODE": "basic"})

    config = load_config({
        "TAMIN_PRESCRIPTION_AUTH_MODE": "bearer",
        "TAMIN_PRESCRIPTION_TOKEN": "token-123",
    })
    assert config.headers["Authorization"] == "Bearer token-123"
    assert "token-123" not in json.dumps(
        [config.url, config.method, config.field_map])  # توکن در پیام/کد نیست

    basic = load_config({
        "TAMIN_PRESCRIPTION_AUTH_MODE": "basic",
        "TAMIN_PRESCRIPTION_USERNAME": "user",
        "TAMIN_PRESCRIPTION_PASSWORD": "pass",
    })
    assert basic.headers["Authorization"].startswith("Basic ")


def test_config_invalid_session_or_field_map_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_SESSION_FILE": str(tmp_path / "missing.json")})
    bad = tmp_path / "bad.json"
    bad.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_SESSION_FILE": str(bad)})
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_FIELD_MAP": str(bad)})
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_METHOD": "DELETE"})
    with pytest.raises(ConfigError):
        load_config({"TAMIN_PRESCRIPTION_AUTH_MODE": "magic"})


# --------------------------------------------------------------------------- #
# نگاشت پاسخ و کلاینت
# --------------------------------------------------------------------------- #
def test_normalize_payload_maps_values_and_unknowns():
    payload = {
        "patient_name": "بیمار نمونه",
        "date": "1405/01/10",
        "doctor": {"name": "دکتر نمونه", "specialty": "پزشکی عمومی"},
        "status": "فعال",
        "items": [
            {
                "code": "۰۱۲۷۹",
                "name": "داروی آزمایشی",
                "quantity": "۱۰",
                "is_electronic": "بله",
            },
            {},
        ],
    }
    result = normalize_prescription_payload(payload)
    assert result.patient_name == "بیمار نمونه"
    assert result.prescription_date == "1405/01/10"
    assert result.doctor_name == "دکتر نمونه"
    assert result.doctor_specialty == "پزشکی عمومی"
    assert result.upstream_status == "فعال"
    assert len(result.items) == 2
    first, second = result.items
    assert first.drug_code == "01279"
    assert first.drug_name == "داروی آزمایشی"
    assert first.quantity == Decimal("10")
    assert first.is_electronic is True
    assert second.drug_code == "نامشخص"
    assert second.drug_name == "نامشخص"
    assert second.quantity is None
    assert second.is_electronic is None


def test_normalize_payload_uses_custom_field_map():
    payload = {
        "physician": {"full_name": "دکتر آزمایشی"},
        "result": {"rows": [{"med": {"code": "A-1", "amount": "2"}}]},
    }
    field_map = {
        "header": {"doctor_name": "physician.full_name"},
        "items_path": "result.rows",
        "item": {"drug_code": "med.code", "quantity": "med.amount"},
    }
    result = normalize_prescription_payload(payload, field_map)
    assert result.doctor_name == "دکتر آزمایشی"
    assert result.patient_name == "نامشخص"
    assert result.items[0].drug_code == "A-1"
    assert result.items[0].quantity == Decimal("2")
    assert result.items[0].drug_name == "نامشخص"


def test_retrieve_success_builds_request_and_parses_response():
    captured = {}
    payload = {
        "patient_name": "بیمار نمونه",
        "doctor_name": "دکتر نمونه",
        "items": [{"code": "۰۱۲۷۹", "quantity": "3", "is_electronic": "خیر"}],
    }
    raw = json.dumps(payload, ensure_ascii=False)

    def opener(request, timeout, context):
        captured["method"] = request.get_method()
        captured["url"] = request.full_url
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        captured["context"] = context
        return FakeResponse(200, raw.encode("utf-8"))

    config = _config(headers={"Cookie": "session=secret-cookie"})
    outcome = retrieve_prescription("۰۴۹۹۳۷۰۸۹۹", "۱۲۳۴۵", config=config,
                                    opener=opener)
    assert outcome.status == "success"
    assert outcome.http_status == 200
    assert outcome.raw_response == raw
    assert len(outcome.items) == 1
    assert outcome.items[0].drug_code == "01279"
    assert outcome.items[0].quantity == Decimal("3")
    assert outcome.items[0].is_electronic is False
    assert outcome.patient_name == "بیمار نمونه"
    assert outcome.doctor_name == "دکتر نمونه"
    assert outcome.prescription_date == "نامشخص"
    assert outcome.message and "دریافت شد" in outcome.message
    assert "secret-cookie" not in outcome.message

    assert captured["method"] == "POST"
    assert captured["url"] == "https://tamin.example.test/prescription"
    assert captured["body"] == {
        "national_code": "0499370899", "tracking_code": "12345"}
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["cookie"] == "session=secret-cookie"
    assert captured["timeout"] == 5.0
    assert captured["context"] is None


def test_retrieve_get_method_uses_configured_query_fields():
    captured = {}

    def opener(request, timeout, context):
        captured["method"] = request.get_method()
        captured["url"] = request.full_url
        captured["data"] = request.data
        return FakeResponse(200, b'{"items": []}')

    config = _config(method="GET", national_code_field="nationalId",
                     tracking_code_field="trackingCode")
    outcome = retrieve_prescription("0499370899", "TRK-1", config=config,
                                    opener=opener)
    assert outcome.status == "success"
    assert outcome.items == ()
    assert captured["method"] == "GET"
    assert captured["data"] is None
    assert "nationalId=0499370899" in captured["url"]
    assert "trackingCode=TRK-1" in captured["url"]


@pytest.mark.parametrize("payload", [
    {"otp_required": True},
    {"captcha_required": True},
    {"status": "login_required"},
    {"challenge": "OTP"},
])
def test_challenge_payload_waits_for_manual_verification(payload):
    raw = json.dumps(payload, ensure_ascii=False)

    def opener(request, timeout, context):
        return FakeResponse(200, raw.encode("utf-8"))

    outcome = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                    opener=opener)
    assert outcome.status == "awaiting_manual"
    assert outcome.raw_response == raw
    assert outcome.items == ()
    assert any(word in outcome.message for word in ("ورود دستی", "یک‌بارمصرف", "نشست"))


def test_http_401_returns_needs_session():
    def opener(request, timeout, context):
        error = urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", {},
            io.BytesIO(b'{"message":"login required"}'))
        raise error

    outcome = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                    opener=opener)
    assert outcome.status == "needs_session"
    assert outcome.http_status == 401
    assert "نشست" in outcome.message
    assert outcome.raw_response and "login required" in outcome.raw_response


def test_http_500_returns_failed_with_detail():
    def opener(request, timeout, context):
        return FakeResponse(500, b'{"detail": "service busy"}')

    outcome = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                    opener=opener)
    assert outcome.status == "failed"
    assert outcome.http_status == 500
    assert "500" in outcome.message and "service busy" in outcome.message
    assert outcome.raw_response is not None


def test_network_error_and_invalid_json_are_reported():
    def network_error(request, timeout, context):
        raise urllib.error.URLError("connection refused")

    failed = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                   opener=network_error)
    assert failed.status == "failed"
    assert "اتصال" in failed.message
    assert failed.raw_response is None

    def html_response(request, timeout, context):
        return FakeResponse(200, b"<html>not json</html>")

    invalid = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                    opener=html_response)
    assert invalid.status == "failed"
    assert "JSON" in invalid.message
    assert invalid.raw_response == "<html>not json</html>"


def test_missing_items_list_or_missing_url_fails_clearly():
    def opener(request, timeout, context):
        return FakeResponse(200, b'{"patient_name": "x"}')

    outcome = retrieve_prescription("0499370899", "TRK-1", config=_config(),
                                    opener=opener)
    assert outcome.status == "failed"
    assert "ساختار پاسخ" in outcome.message
    assert outcome.raw_response is not None

    no_url = retrieve_prescription("0499370899", "TRK-1",
                                   config=_config(url=None))
    assert no_url.status == "failed"
    assert "TAMIN_PRESCRIPTION_URL" in no_url.message


# --------------------------------------------------------------------------- #
# API و صفحهٔ نسخه
# --------------------------------------------------------------------------- #
def _make_db(db: Path) -> None:
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
            price_without_subsidy=19437, org_share_percent=70.0,
            gov_subsidy=1563, org_accepted_total=21000,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "retrieval.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    monkeypatch.setenv("TAMIN_PRESCRIPTION_URL", "")
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-TAMIN-SAMPLE",
    })
    assert r.status_code == 201
    return r.json()["id"]


def _success_outcome() -> RetrievalOutcome:
    return RetrievalOutcome(
        status="success",
        message="نسخه از سامانهٔ تأمین دریافت شد؛ ۲ قلم در نسخه ثبت شد.",
        raw_response='{"sample": true, "items": [{"code": "01279"}]}',
        http_status=200,
        items=(
            RetrievedItem(drug_code="01279", drug_name="داروی نمونه",
                          quantity=Decimal("10"), is_electronic=True),
            RetrievedItem(drug_code="99999", drug_name="نامشخص",
                          quantity=None, is_electronic=None),
        ),
        patient_name="بیمار نمونه",
        prescription_date="1405/01/10",
        doctor_name="دکتر نمونه",
        doctor_specialty="پزشکی عمومی",
        upstream_status="فعال",
    )


def test_retrieve_endpoint_stores_raw_and_items_and_evaluates(client, monkeypatch):
    c, db = client
    pid = _new_prescription(c)
    calls = {"n": 0}

    def fake_retrieve(national_code, tracking_code):
        calls["n"] += 1
        assert national_code == VALID_NATIONAL_CODE
        assert tracking_code == "TRK-TAMIN-SAMPLE"
        return _success_outcome()

    monkeypatch.setattr("api.main.fetch_tamin_prescription", fake_retrieve)

    r = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "retrieved"
    assert body["status_label"] == "دریافت‌شده"
    retrieval = body["retrieval"]
    assert retrieval["message"].startswith("نسخه از سامانهٔ تأمین دریافت شد")
    assert retrieval["retrieved_at"] is not None
    assert retrieval["patient_name"] == "بیمار نمونه"
    assert retrieval["prescription_date"] == "1405/01/10"
    assert retrieval["doctor_name"] == "دکتر نمونه"
    assert retrieval["doctor_specialty"] == "پزشکی عمومی"
    assert retrieval["upstream_status"] == "فعال"
    assert retrieval["has_raw_response"] is True

    assert len(body["items"]) == 2
    first, second = body["items"]
    assert first["drug_code"] == "01279"
    assert first["quantity"] == 10.0
    assert first["base_insurance"]["calculable"] is True
    assert first["base_insurance"]["total_rial"] == 210000
    assert first["supplementary"]["final_patient_share_rial"] == 58311
    assert second["drug_code"] == "99999"
    assert second["base_insurance"]["calculable"] is False

    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT status, raw_response, patient_name, doctor_name, retrieval_message,"
        " retrieved_at FROM prescription WHERE id = ?", (pid,)).fetchone()
    assert row[0] == "retrieved"
    assert row[1] == _success_outcome().raw_response
    assert row[2] == "بیمار نمونه"
    assert row[3] == "دکتر نمونه"
    assert row[4] == _success_outcome().message
    assert row[5] is not None
    items = con.execute(
        "SELECT drug_code, drug_name, quantity, is_electronic FROM prescription_item"
        " WHERE prescription_id = ? ORDER BY id", (pid,)).fetchall()
    con.close()
    assert items[0][:2] == ("01279", "داروی نمونه")
    assert float(items[0][2]) == 10.0
    assert bool(items[0][3]) is True
    assert items[1][:2] == ("99999", "نامشخص")
    assert items[1][2] is None and items[1][3] is None

    # دریافت دوباره نباید اقلام تکراری بسازد یا دوباره سرویس را صدا بزند
    again = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert again.status_code == 200
    assert calls["n"] == 1
    assert len(again.json()["items"]) == 2


def test_retrieve_endpoint_waits_for_manual_then_retries(client, monkeypatch):
    c, db = client
    pid = _new_prescription(c)
    state = {"step": 0}

    def fake_retrieve(national_code, tracking_code):
        state["step"] += 1
        if state["step"] == 1:
            return RetrievalOutcome(
                status="awaiting_manual",
                message="سامانهٔ تأمین کد یک‌بارمصرف را درخواست کرده است.",
                raw_response='{"otp_required": true}',
                http_status=200,
            )
        return _success_outcome()

    monkeypatch.setattr("api.main.fetch_tamin_prescription", fake_retrieve)

    first = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "awaiting_manual"
    assert body["status_label"] == "منتظر ورود دستی"
    assert "یک‌بارمصرف" in body["retrieval"]["message"]
    assert body["items"] == []
    assert body["retrieval"]["retrieved_at"] is None
    assert body["retrieval"]["has_raw_response"] is True

    con = sqlite3.connect(db)
    row = con.execute("SELECT status, retrieval_message FROM prescription WHERE id=?",
                      (pid,)).fetchone()
    con.close()
    assert row[0] == "awaiting_manual"
    assert "یک‌بارمصرف" in row[1]

    second = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert second.status_code == 200
    body = second.json()
    assert body["status"] == "retrieved"
    assert len(body["items"]) == 2


def test_retrieve_endpoint_failure_status_and_missing_prescription(client, monkeypatch):
    c, db = client
    pid = _new_prescription(c)

    monkeypatch.setattr(
        "api.main.fetch_tamin_prescription",
        lambda national_code, tracking_code: RetrievalOutcome(
            status="failed",
            message="اتصال به سرویس دریافت نسخه برقرار نشد؛ اتصال شبکه را بررسی کنید.",
            raw_response=None,
            http_status=None,
        ),
    )
    r = c.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "retrieval_failed"
    assert body["status_label"] == "خطای دریافت"
    assert "اتصال" in body["retrieval"]["message"]
    assert body["retrieval"]["has_raw_response"] is False

    assert c.post("/api/v1/prescriptions/999/retrieve").status_code == 404


def test_prescription_evaluation_and_page_include_retrieval_state(client):
    c, _ = client
    pid = _new_prescription(c)

    evaluation = c.get(f"/api/v1/prescriptions/{pid}/evaluation").json()
    assert evaluation["status"] == "pending_retrieval"
    assert evaluation["retrieval"]["message"] is None
    assert evaluation["retrieval"]["retrieved_at"] is None
    assert evaluation["retrieval"]["has_raw_response"] is False

    html = c.get(f"/prescriptions/{pid}").text
    assert 'id="retrieve-btn"' in html
    assert 'id="retrieval-message"' in html
    assert "/retrieve" in html
    assert "دریافت نسخه از تأمین اجتماعی" in html
    assert "تلاش دوباره برای دریافت" in html
    assert "awaiting_manual" in html
