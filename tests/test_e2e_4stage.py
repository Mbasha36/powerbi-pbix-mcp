"""End-to-end 4-stage integration test running through the real FastMCP server tools."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from powerbi_pbix_mcp.desktop_bridge import DesktopBridgeError
from powerbi_pbix_mcp.server import create_server
from powerbi_pbix_mcp.state import SessionStore, WorkflowGateError
from tests.conftest import FakeDesktopBridge, make_pbir_pbix


def _get_tool_fn(mcp_server, name: str):
    return mcp_server._tool_manager._tools[name].fn


def test_full_4_stage_pipeline_e2e(tmp_path, sample_plan_dict):
    pbix_path = make_pbir_pbix(tmp_path / "Sales_Analytics.pbix")
    bridge = FakeDesktopBridge(pbix_path=str(pbix_path), port=54321, locked=False)
    store = SessionStore(state_dir=tmp_path / "mcp_state")
    server = create_server(store=store, bridge=bridge)

    discover_desktop = _get_tool_fn(server, "discover_powerbi_desktop")
    stage1_discover = _get_tool_fn(server, "stage1_discover_and_ask")
    stage1_answer = _get_tool_fn(server, "stage1_submit_answers")
    stage2_understand = _get_tool_fn(server, "stage2_deep_understand")
    stage3_plan = _get_tool_fn(server, "stage3_plan_and_preview")
    stage3_approve = _get_tool_fn(server, "stage3_approve_plan")
    stage4_model = _get_tool_fn(server, "stage4_apply_model")
    stage4_report = _get_tool_fn(server, "stage4_apply_report")

    # 0. Discover open Power BI Desktop
    inst = discover_desktop()
    assert inst["count"] == 1
    port = inst["instances"][0]["port"]

    # 1. STAGE 1 — Initial discovery & targeted clarifying questions
    s1 = stage1_discover(pbix_path=str(pbix_path), desktop_port=port)
    session_id = s1["session_id"]
    assert s1["stage"] == "stage1_discovered"
    q_ids = {q["id"] for q in s1["discovery"]["questions"]}
    # Should detect multiple dates (OrderDate & ShipDate), monetary cols, and status col!
    assert "q_business_goal" in q_ids
    assert "q_primary_date" in q_ids
    assert "q_currency_and_net" in q_ids
    assert "q_status_exclusions" in q_ids

    # Submit user's answers
    s1_ans = stage1_answer(
        session_id=session_id,
        answers={
            "q_business_goal": "Executive sales overview",
            "q_primary_date": "Sales[OrderDate], Fiscal year starts Jan",
            "q_currency_and_net": "EGP Net Revenue",
            "q_status_exclusions": "Include completed orders",
        },
        preferred_language="bilingual",
        currency_symbol="EGP",
        target_audience="Executive Leadership",
    )
    assert s1_ans["stage"] == "stage1_answered"

    # 2. STAGE 2 — Deep data profiling & business domain synthesis
    s2 = stage2_understand(session_id=session_id)
    assert s2["stage"] == "stage2_understood"
    und = s2["understanding"]
    assert "Sales" in und["inferred_domain"]
    assert len(und["table_profiles"]) == 2
    assert any(tp["row_count"] == 12500 for tp in und["table_profiles"])

    # 3. STAGE 3 — Plan + Real-Data Evaluation + Preview PNG Rendering
    s3 = stage3_plan(session_id=session_id, plan=sample_plan_dict)
    assert s3["stage"] == "stage3_planned"
    assert s3["validation"]["ready_for_approval"] is True
    assert s3["validation"]["binding_errors"] == []

    # Verify real numbers evaluated via DEFINE MEASURE
    evals_by_name = {e["name"]: e for e in s3["measure_evaluations"]}
    assert evals_by_name["Total Revenue"]["formatted_value"] == "EGP 14.25M"
    assert evals_by_name["Profit Margin %"]["formatted_value"] == "27.4%"

    # Verify high-res PNG preview image was genuinely rendered and is readable!
    assert len(s3["preview_images"]) == 1
    img_path = Path(s3["preview_images"][0]["image_path"])
    assert img_path.exists()
    with Image.open(img_path) as im:
        assert im.size == (1920, 1080)  # 16x9 inches @ 120 dpi

    get_preview_img = _get_tool_fn(server, "stage3_get_preview_image")
    mcp_img = get_preview_img(session_id=session_id, page_id="exec_overview")
    assert Path(mcp_img.path).exists()

    # Verify Markdown blueprint report exists & contains DAX + real values
    md_path = Path(s3["blueprint_markdown_path"])
    assert md_path.exists()
    md_text = md_path.read_text(encoding="utf-8")
    assert "EGP 14.25M" in md_text
    assert "DIVIDE([Total Profit], [Total Revenue], 0)" in md_text

    # Stage 4 MUST fail before approval!
    with pytest.raises(WorkflowGateError, match="EXECUTION BLOCKED"):
        stage4_model(session_id=session_id)

    # Approve Stage 3 plan
    appr = stage3_approve(session_id=session_id, approved=True, reviewer_notes="ممتاز نفذ فوراً")
    assert appr["stage"] == "stage3_approved"

    # 4A. STAGE 4 — Apply semantic model live via TOM & verify every measure
    s4m = stage4_model(session_id=session_id)
    assert s4m["stage"] == "stage4_model_applied"
    assert len(s4m["execution"]["measures_created"]) == 4
    assert all(m["status"] == "ok" for m in s4m["execution"]["measures_verified"])

    # Verify file-lock protection works when Power BI Desktop hasn't closed yet
    bridge.locked = True
    with pytest.raises(DesktopBridgeError, match="currently locked"):
        stage4_report(session_id=session_id)

    # 4B. STAGE 4 — Unlock and write complete dashboard directly into .pbix!
    bridge.locked = False
    s4r = stage4_report(session_id=session_id, create_backup=True, reopen_in_desktop=True)
    assert s4r["stage"] == "stage4_completed"
    assert s4r["execution"]["report_applied"] is True
    assert s4r["execution"]["visuals_written"] == 10
    assert Path(s4r["execution"]["backup_path"]).exists()
    assert bridge.opened_paths == [str(pbix_path)]
