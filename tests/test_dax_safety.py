"""Tests for DAX static safety validator, DEFINE MEASURE query builder, and binding validation."""

from __future__ import annotations

from powerbi_pbix_mcp.dax_safety import (
    build_measure_eval_dax,
    format_numeric_value,
    validate_dax_expression,
    validate_plan_bindings,
)
from powerbi_pbix_mcp.models import DashboardPlan, PlannedMeasure
from tests.conftest import FakeDesktopBridge


def test_dax_static_validator_catches_pitfalls():
    good = validate_dax_expression("Margin %", "DIVIDE([Total Profit], [Total Revenue], 0)")
    assert good == []

    bad_parens = validate_dax_expression("Broken", "SUM('Sales'[Revenue]")
    assert any("unbalanced parentheses" in w for w in bad_parens)

    bad_sql = validate_dax_expression("SqlLeak", "IFNULL(SUM('Sales'[Revenue]), 0)")
    assert any("IFNULL" in w for w in bad_sql)

    raw_div = validate_dax_expression("UnsafeDiv", "SUM('Sales'[Profit]) / SUM('Sales'[Revenue])")
    assert any("DIVIDE" in w for w in raw_div)


def test_define_measure_eval_query_non_destructive():
    measures = [
        PlannedMeasure(
            name="Total Revenue",
            table="_Measures",
            dax_expression="SUM('Sales'[Revenue])",
            business_definition="Net sales",
            why_included="Top KPI",
        ),
        PlannedMeasure(
            name="Profit Margin %",
            table="_Measures",
            dax_expression="DIVIDE([Total Profit], [Total Revenue], 0)",
            business_definition="Margin",
            why_included="Efficiency",
        ),
    ]
    dax = build_measure_eval_dax(
        measures[0],
        measures,
        default_table="Sales",
        existing_tables={"Sales", "Products"},
    )
    assert "DEFINE" in dax
    assert "MEASURE 'Sales'[Total Revenue] = SUM('Sales'[Revenue])" in dax
    assert 'EVALUATE\nROW("__value", [Total Revenue])' in dax


def test_format_numeric_value():
    assert format_numeric_value(14_250_000, "EGP #,##0") == "EGP 14.25M"
    assert format_numeric_value(0.274, "0.0%") == "27.4%"
    assert format_numeric_value(12_500, "#,##0") == "12.5K"
    assert format_numeric_value(None, "#,##0") == "—"


def test_validate_plan_bindings_catches_missing_fields(sample_plan_dict):
    snap = FakeDesktopBridge().inspect_model()
    valid_plan = DashboardPlan.model_validate(sample_plan_dict)
    assert validate_plan_bindings(valid_plan, snap) == []

    # Break one binding intentionally
    sample_plan_dict["pages"][0]["visuals"][2]["values"][0]["field"] = "NonExistentMeasure"
    bad_plan = DashboardPlan.model_validate(sample_plan_dict)
    errs = validate_plan_bindings(bad_plan, snap)
    assert len(errs) == 1
    assert "NonExistentMeasure" in errs[0]
