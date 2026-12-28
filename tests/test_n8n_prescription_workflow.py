"""تست ساختار Workflow آمادهٔ n8n برای روند نسخه (بدون نیاز به اجرای n8n)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORKFLOW_PATH = ROOT / "n8n" / "tamin-prescription-workflow.json"


def _load():
    return json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))


def _nodes_by_name(wf):
    return {node["name"]: node for node in wf["nodes"]}


def test_workflow_json_is_valid_and_has_unique_nodes():
    wf = _load()
    assert wf["name"]
    nodes = wf["nodes"]
    names = [node["name"] for node in nodes]
    assert len(names) == len(set(names))
    ids = [node["id"] for node in nodes]
    assert len(ids) == len(set(ids))
    assert wf["settings"]["executionOrder"] == "v1"

    webhook_ids = [node["webhookId"] for node in nodes if node.get("webhookId")]
    assert len(webhook_ids) == len(set(webhook_ids))


def test_form_trigger_has_required_persian_fields():
    wf = _load()
    trigger = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.formTrigger")
    params = trigger["parameters"]
    fields = {f["fieldLabel"]: f for f in params["formFields"]["values"]}
    assert set(fields) == {"کد ملی", "کد رهگیری نسخه"}
    for field in fields.values():
        assert field["fieldType"] == "text"
        assert field["requiredField"] is True
    assert params["options"]["path"] == "tamin-prescription"


def test_normalize_node_converts_persian_and_arabic_digits():
    wf = _load()
    code = next(
        n["parameters"]["jsCode"] for n in wf["nodes"]
        if n["type"] == "n8n-nodes-base.code"
        and "normalizeDigits" in n["parameters"]["jsCode"]
    )
    assert "0x06F0" in code and "0x06F9" in code
    assert "0x0660" in code
    assert "\\u0660" in code and "\\u0669" in code
    assert "national_code" in code and "tracking_code" in code
    assert "کد ملی" in code and "کد رهگیری نسخه" in code
    assert any(n["id"] == "normalize-input" for n in wf["nodes"])


def test_http_nodes_call_existing_api_with_env_base_url():
    wf = _load()
    http_nodes = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
    assert len(http_nodes) == 2
    post = next(n for n in http_nodes if n["parameters"].get("method") == "POST")
    get = next(n for n in http_nodes if n["parameters"].get("method") == "GET")

    assert "TAMIN_API_URL" in post["parameters"]["url"]
    assert "/api/v1/prescriptions" in post["parameters"]["url"]
    assert "national_code" in post["parameters"]["jsonBody"]
    assert "tracking_code" in post["parameters"]["jsonBody"]
    assert post["parameters"]["sendBody"] is True
    assert post["parameters"]["contentType"] == "json"
    assert post["parameters"]["specifyBody"] == "json"

    assert "TAMIN_API_URL" in get["parameters"]["url"]
    assert "/api/v1/prescriptions/" in get["parameters"]["url"]
    assert "/evaluation" in get["parameters"]["url"]

    for node in (post, get):
        response = node["parameters"]["options"]["response"]["response"]
        assert response["fullResponse"] is True
        assert response["neverError"] is True
        assert node["onError"] == "continueErrorOutput"


def test_if_branches_on_created_status_201():
    wf = _load()
    if_node = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.if")
    condition = if_node["parameters"]["conditions"]["conditions"][0]
    assert "statusCode" in condition["leftValue"]
    assert condition["rightValue"] == "201"
    assert condition["operator"]["operation"] == "equals"


def test_result_formatter_covers_success_validation_and_connection_error():
    wf = _load()
    formatter = next(
        n for n in wf["nodes"]
        if n["type"] == "n8n-nodes-base.code"
        and "result_html" in n["parameters"]["jsCode"]
    )
    code = formatter["parameters"]["jsCode"]
    for token in (
        "result_html", "TAMIN_API_URL", "سهم نهایی بیمار",
        "/prescriptions/", "خطای اعتبارسنجی نسخه", "خطای اتصال به سرویس",
        "statusCode", "body.detail", "body.prescription_id",
    ):
        assert token in code


def test_form_ending_shows_result_html():
    wf = _load()
    ending = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.form")
    params = ending["parameters"]
    assert params["operation"] == "completion"
    assert params["respondWith"] == "showText"
    assert "$json.result_html" in params["responseText"]


def test_connections_build_the_intended_flow():
    wf = _load()
    nodes = _nodes_by_name(wf)
    by_id = {node["id"]: node["name"] for node in wf["nodes"]}
    conns = wf["connections"]

    def targets(node_name, output_index=0):
        main = conns.get(node_name, {}).get("main", [])
        if output_index >= len(main):
            return []
        return [c["node"] for c in main[output_index]]

    trigger = by_id["form-trigger"]
    normalize = by_id["normalize-input"]
    create = by_id["create-prescription"]
    check = by_id["created-ok"]
    evaluate = by_id["get-evaluation"]
    formatter = by_id["format-outcome"]
    show = by_id["show-result"]

    assert targets(trigger) == [normalize]
    assert targets(normalize) == [create]
    # خروجی ۰ موفق (به IF) و خروجی ۱ خطای اتصال (به قالب‌بندی)
    assert targets(create, 0) == [check]
    assert targets(create, 1) == [formatter]
    # true و false هر دو به ادامهٔ درست می‌روند
    assert targets(check, 0) == [evaluate]
    assert targets(check, 1) == [formatter]
    # موفق و خطای اتصال GET هر دو به قالب‌بندی نتیجه می‌رسند
    assert targets(evaluate, 0) == [formatter]
    assert targets(evaluate, 1) == [formatter]
    assert targets(formatter) == [show]

    for targets_list in conns.values():
        for output in targets_list.get("main", []):
            for connection in output:
                assert connection["node"] in nodes
