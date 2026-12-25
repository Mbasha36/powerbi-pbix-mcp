"""Tests for direct .pbix reading, validation, and writing (BOTH PBIR-inside-PBIX and Legacy Report/Layout)."""

from __future__ import annotations

import json
import zipfile

from powerbi_pbix_mcp.models import DashboardPlan
from powerbi_pbix_mcp.pbix_engine import (
    inspect_pbix_report,
    validate_layout_overlaps,
    write_dashboard_to_pbix,
)
from tests.conftest import make_legacy_pbix, make_pbir_pbix


def test_write_pbir_pbix_roundtrip(tmp_path, sample_plan_dict):
    pbix = make_pbir_pbix(tmp_path / "modern_2026.pbix")
    before = inspect_pbix_report(pbix)
    assert before.report_format == "pbir"
    assert before.has_security_bindings is True
    assert len(before.pages) == 1

    plan = DashboardPlan.model_validate(sample_plan_dict)
    assert validate_layout_overlaps(plan) == []

    res = write_dashboard_to_pbix(pbix, plan, create_backup=True)
    assert res["report_format_written"] == "pbir"
    assert res["visuals_written"] == 10
    assert res["backup_path"] and (tmp_path / res["backup_path"]).exists()

    after = inspect_pbix_report(pbix)
    assert after.report_format == "pbir"
    assert after.has_security_bindings is False
    assert after.has_custom_theme is True
    assert len(after.pages) == 2  # preserved Page 1 + added Executive Overview

    # Verify DataModel was preserved byte-for-byte & all generated PBIR JSONs parse cleanly (UTF-8 no BOM)
    with zipfile.ZipFile(pbix, "r") as zf:
        assert zf.read("DataModel") == b"FAKE_VERTIPAQ_DATAMODEL_BINARY_BYTES_1234567890"
        assert "SecurityBindings" not in zf.namelist()
        vis_files = [n for n in zf.namelist() if n.endswith("/visual.json")]
        assert len(vis_files) == 10
        for vf in vis_files:
            raw = zf.read(vf)
            assert not raw.startswith(b"\xef\xbb\xbf"), "PBIR JSON must be UTF-8 without BOM"
            doc = json.loads(raw.decode("utf-8"))
            assert "visual" in doc and "visualType" in doc["visual"]
            assert "position" in doc


def test_write_legacy_layout_pbix_roundtrip(tmp_path, sample_plan_dict):
    pbix = make_legacy_pbix(tmp_path / "legacy_report.pbix")
    before = inspect_pbix_report(pbix)
    assert before.report_format == "legacy_layout"
    assert before.has_security_bindings is True

    plan = DashboardPlan.model_validate(sample_plan_dict)
    res = write_dashboard_to_pbix(pbix, plan, create_backup=True)
    assert res["report_format_written"] == "legacy_layout"
    assert res["visuals_written"] == 10

    after = inspect_pbix_report(pbix)
    assert after.report_format == "legacy_layout"
    assert after.has_security_bindings is False
    assert after.has_custom_theme is True
    assert len(after.pages) == 2

    with zipfile.ZipFile(pbix, "r") as zf:
        assert zf.read("DataModel") == b"FAKE_LEGACY_DATAMODEL_BINARY_BYTES_9876543210"
        assert "SecurityBindings" not in zf.namelist()
        raw_layout = zf.read("Report/Layout")
        # Must decode cleanly as UTF-16LE without BOM
        layout = json.loads(raw_layout.decode("utf-16-le"))
        new_sec = layout["sections"][-1]
        assert new_sec["displayName"] == "ملخص المبيعات - Executive Overview"
        assert len(new_sec["visualContainers"]) == 10
        # Verify inner stringified config parses cleanly for every visual
        for vc in new_sec["visualContainers"]:
            cfg = json.loads(vc["config"])
            assert "singleVisual" in cfg
            assert "visualType" in cfg["singleVisual"]


def test_overlap_detector_catches_colliding_visuals(sample_plan_dict):
    # Force two KPI cards onto the exact same coordinates
    sample_plan_dict["pages"][0]["visuals"][3]["position"] = {
        "x": 16,
        "y": 80,
        "width": 300,
        "height": 110,
    }
    plan = DashboardPlan.model_validate(sample_plan_dict)
    warnings = validate_layout_overlaps(plan)
    assert any("overlap" in w for w in warnings)
