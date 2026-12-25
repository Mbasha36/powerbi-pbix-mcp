"""Shared test fixtures: synthetic PBIX archives (PBIR & Legacy) and FakeDesktopBridge."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from powerbi_pbix_mcp.models import (
    ColumnInfo,
    DashboardPlan,
    DesktopInstance,
    MeasureInfo,
    ModelSnapshot,
    RelationshipInfo,
    TableInfo,
)


def make_pbir_pbix(path: Path) -> Path:
    """Create a realistic PBIR-inside-PBIX archive (Power BI Desktop 2026 default format)."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DataModel", b"FAKE_VERTIPAQ_DATAMODEL_BINARY_BYTES_1234567890")
        zf.writestr("SecurityBindings", b"FAKE_SECURITY_SIGNATURE")
        zf.writestr("Version", "1.28".encode("utf-16-le"))
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "Report/definition/version.json",
            json.dumps(
                {
                    "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/versionMetadata/1.0.0/schema.json",
                    "version": "2.0.0",
                }
            ),
        )
        zf.writestr(
            "Report/definition/report.json",
            json.dumps(
                {
                    "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/report/2.0.0/schema.json",
                    "themeCollection": {
                        "baseTheme": {
                            "name": "CY24SU10",
                            "reportVersionAtImport": {"visual": "2.1.0", "report": "2.0.0", "page": "2.0.0"},
                            "type": "SharedResources",
                        }
                    },
                    "resourcePackages": [],
                }
            ),
        )
        zf.writestr(
            "Report/definition/pages/pages.json",
            json.dumps(
                {
                    "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.0.0/schema.json",
                    "pageOrder": ["ReportSectionExisting"],
                    "activePageName": "ReportSectionExisting",
                }
            ),
        )
        zf.writestr(
            "Report/definition/pages/ReportSectionExisting/page.json",
            json.dumps(
                {
                    "$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.0.0/schema.json",
                    "name": "ReportSectionExisting",
                    "displayName": "Page 1",
                    "displayOption": "FitToPage",
                    "height": 720,
                    "width": 1280,
                }
            ),
        )
    return path


def make_legacy_pbix(path: Path) -> Path:
    """Create a realistic Legacy Report/Layout-inside-PBIX archive (UTF-16LE JSON)."""
    layout = {
        "id": 0,
        "resourcePackages": [],
        "sections": [
            {
                "name": "ReportSection001",
                "displayName": "Page 1",
                "filters": "[]",
                "ordinal": 0,
                "visualContainers": [],
                "config": "{}",
                "displayOption": 1,
                "width": 1280,
                "height": 720,
            }
        ],
        "config": json.dumps({"activeSectionIndex": 0}),
        "layoutOptimization": 0,
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("DataModel", b"FAKE_LEGACY_DATAMODEL_BINARY_BYTES_9876543210")
        zf.writestr("SecurityBindings", b"FAKE_LEGACY_SIGNATURE")
        zf.writestr("Version", "1.26".encode("utf-16-le"))
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("Report/Layout", json.dumps(layout).encode("utf-16-le"))
    return path


class FakeDesktopBridge:
    """Deterministic in-memory mock of Power BI Desktop TOM & ADOMD for CI testing."""

    def __init__(self, pbix_path: str = "", port: int = 54321, locked: bool = False) -> None:
        self.pbix_path = pbix_path
        self.port = port
        self.locked = locked
        self.applied_plans: list[DashboardPlan] = []
        self.opened_paths: list[str] = []

    def discover_instances(self) -> list[DesktopInstance]:
        return [
            DesktopInstance(
                port=self.port,
                window_title="Sales_Analytics.pbix - Power BI Desktop",
                pbix_path=self.pbix_path,
                install_type="desktop",
            )
        ]

    def inspect_model(self, port: int | None = None, pbix_path: str | None = None) -> ModelSnapshot:
        return ModelSnapshot(
            database_name="Sales_Model_GUID",
            port=port or self.port,
            pbix_path=pbix_path or self.pbix_path,
            tables=[
                TableInfo(
                    name="Sales",
                    row_count=12500,
                    columns=[
                        ColumnInfo(name="OrderID", data_type="Int64", is_key=True),
                        ColumnInfo(name="OrderDate", data_type="DateTime"),
                        ColumnInfo(name="ShipDate", data_type="DateTime"),
                        ColumnInfo(name="ProductID", data_type="Int64"),
                        ColumnInfo(name="Region", data_type="String"),
                        ColumnInfo(name="OrderStatus", data_type="String"),
                        ColumnInfo(name="Revenue", data_type="Decimal"),
                        ColumnInfo(name="Cost", data_type="Decimal"),
                        ColumnInfo(name="Quantity", data_type="Int64"),
                    ],
                    measures=[
                        MeasureInfo(name="Existing Raw Sum", table="Sales", expression="SUM(Sales[Revenue])")
                    ],
                ),
                TableInfo(
                    name="Products",
                    row_count=85,
                    columns=[
                        ColumnInfo(name="ProductID", data_type="Int64", is_key=True),
                        ColumnInfo(name="ProductName", data_type="String"),
                        ColumnInfo(name="Category", data_type="String"),
                    ],
                ),
            ],
            relationships=[
                RelationshipInfo(
                    name="Sales_Products",
                    from_table="Sales",
                    from_column="ProductID",
                    to_table="Products",
                    to_column="ProductID",
                    is_active=True,
                )
            ],
        )

    def execute_dax(self, dax: str, port: int | None = None, max_rows: int = 500) -> dict[str, Any]:
        up = dax.upper()
        if "COUNTROWS('SALES')" in up and "SUMMARIZECOLUMNS" not in up:
            return {"ok": True, "columns": ["[rc]"], "rows": [{"[rc]": 12500}], "row_count": 1}
        if "COUNTROWS('PRODUCTS')" in up and "SUMMARIZECOLUMNS" not in up:
            return {"ok": True, "columns": ["[rc]"], "rows": [{"[rc]": 85}], "row_count": 1}
        if '"dc"' in dax.lower():
            return {
                "ok": True,
                "columns": ["[dc]", "[blanks]", "[mn]", "[mx]", "[sm]", "[av]"],
                "rows": [
                    {
                        "[dc]": 42,
                        "[blanks]": 5,
                        "[mn]": 100.0,
                        "[mx]": 9500.0,
                        "[sm]": 14250000.0,
                        "[av]": 1140.0,
                    }
                ],
                "row_count": 1,
            }
        if "VALUES('SALES'[REGION])" in up:
            return {
                "ok": True,
                "columns": ["Sales[Region]"],
                "rows": [
                    {"Sales[Region]": "Cairo"},
                    {"Sales[Region]": "Alexandria"},
                    {"Sales[Region]": "Giza"},
                    {"Sales[Region]": "Delta"},
                ],
                "row_count": 4,
            }
        if "SUMMARIZECOLUMNS" in up and "CATEGORY" in up:
            return {
                "ok": True,
                "columns": ["Products[Category]", "[Total Revenue]", "[Profit Margin %]"],
                "rows": [
                    {"Products[Category]": "Electronics", "[Total Revenue]": 6200000, "[Profit Margin %]": 0.28},
                    {"Products[Category]": "Home Appliances", "[Total Revenue]": 3950000, "[Profit Margin %]": 0.24},
                    {"Products[Category]": "Accessories", "[Total Revenue]": 2400000, "[Profit Margin %]": 0.35},
                    {"Products[Category]": "Office", "[Total Revenue]": 1700000, "[Profit Margin %]": 0.22},
                ],
                "row_count": 4,
            }
        if "SUMMARIZECOLUMNS" in up and "REGION" in up:
            return {
                "ok": True,
                "columns": ["Sales[Region]", "[Total Revenue]"],
                "rows": [
                    {"Sales[Region]": "Cairo", "[Total Revenue]": 5800000},
                    {"Sales[Region]": "Alexandria", "[Total Revenue]": 3450000},
                    {"Sales[Region]": "Giza", "[Total Revenue]": 2900000},
                    {"Sales[Region]": "Delta", "[Total Revenue]": 2100000},
                ],
                "row_count": 4,
            }
        if "SUMMARIZECOLUMNS" in up and "ORDERDATE" in up:
            return {
                "ok": True,
                "columns": ["Sales[OrderDate]", "[Total Revenue]"],
                "rows": [
                    {"Sales[OrderDate]": "2026-01", "[Total Revenue]": 1850000},
                    {"Sales[OrderDate]": "2026-02", "[Total Revenue]": 2120000},
                    {"Sales[OrderDate]": "2026-03", "[Total Revenue]": 2480000},
                    {"Sales[OrderDate]": "2026-04", "[Total Revenue]": 2310000},
                    {"Sales[OrderDate]": "2026-05", "[Total Revenue]": 2640000},
                    {"Sales[OrderDate]": "2026-06", "[Total Revenue]": 2850000},
                ],
                "row_count": 6,
            }
        eval_part = up.split("EVALUATE", 1)[-1]
        if "[PROFIT MARGIN %]" in eval_part:
            return {"ok": True, "columns": ["[__value]"], "rows": [{"[__value]": 0.274}], "row_count": 1}
        if "[TOTAL ORDERS]" in eval_part:
            return {"ok": True, "columns": ["[__value]"], "rows": [{"[__value]": 12500}], "row_count": 1}
        if "[TOTAL PROFIT]" in eval_part:
            return {"ok": True, "columns": ["[__value]"], "rows": [{"[__value]": 3904500.0}], "row_count": 1}
        return {"ok": True, "columns": ["[__value]"], "rows": [{"[__value]": 14250000.0}], "row_count": 1}

    def apply_model_changes(self, plan: DashboardPlan, port: int) -> dict[str, Any]:
        self.applied_plans.append(plan)
        return {
            "ok": True,
            "tables_created": [t.name for t in plan.calculated_tables],
            "columns_created": [f"{c.table}[{c.name}]" for c in plan.calculated_columns],
            "relationships_created": [
                f"{r.from_table}[{r.from_column}] -> {r.to_table}[{r.to_column}]"
                for r in plan.relationships
            ],
            "measures_created": [m.name for m in plan.measures],
            "warnings": [],
        }

    def check_file_lock(self, pbix_path: str) -> dict[str, Any]:
        return {"ok": True, "exists": Path(pbix_path).exists(), "locked": self.locked}

    def open_pbix(self, pbix_path: str) -> dict[str, Any]:
        self.opened_paths.append(pbix_path)
        return {"ok": True, "opened": pbix_path}


@pytest.fixture
def sample_plan_dict() -> dict[str, Any]:
    return {
        "title": "Executive Sales Performance Dashboard",
        "executive_summary": "Complete executive commercial dashboard tracking Revenue, Profit, Margin %, and Regional & Category trends.",
        "language": "bilingual",
        "calculated_tables": [
            {
                "name": "_Measures",
                "dax_expression": 'ROW("_Placeholder", 1)',
                "purpose": "Dedicated clean container table for all business KPIs and DAX measures.",
                "is_measures_table": True,
            }
        ],
        "measures": [
            {
                "name": "Total Revenue",
                "table": "_Measures",
                "dax_expression": "SUM('Sales'[Revenue])",
                "format_string": "EGP #,##0",
                "display_folder": "01 - Core KPIs",
                "business_definition": "Total net sales revenue in EGP.",
                "why_included": "Primary top-line performance metric requested by executive audience.",
            },
            {
                "name": "Total Profit",
                "table": "_Measures",
                "dax_expression": "SUM('Sales'[Revenue]) - SUM('Sales'[Cost])",
                "format_string": "EGP #,##0",
                "display_folder": "01 - Core KPIs",
                "business_definition": "Gross profit calculated as Revenue minus Cost.",
                "why_included": "Tracks commercial profitability alongside top-line volume.",
            },
            {
                "name": "Profit Margin %",
                "table": "_Measures",
                "dax_expression": "DIVIDE([Total Profit], [Total Revenue], 0)",
                "format_string": "0.0%",
                "display_folder": "02 - Ratios",
                "business_definition": "Share of revenue retained as gross profit.",
                "why_included": "Highlights pricing discipline and category profitability.",
            },
            {
                "name": "Total Orders",
                "table": "_Measures",
                "dax_expression": "DISTINCTCOUNT('Sales'[OrderID])",
                "format_string": "#,##0",
                "display_folder": "01 - Core KPIs",
                "business_definition": "Unique count of completed orders.",
                "why_included": "Separates volume growth from average ticket expansion.",
            },
        ],
        "pages": [
            {
                "id": "exec_overview",
                "display_name": "ملخص المبيعات - Executive Overview",
                "purpose": "High-level KPI cards, monthly revenue trend, category mix, and regional breakdown.",
                "visuals": [
                    {
                        "id": "hdr_title",
                        "visual_type": "textbox",
                        "title": "Executive Sales Dashboard",
                        "text_content": "لوحة متابعة المبيعات التنفيذية | Executive Sales Overview",
                        "subtitle": "Net Performance in EGP",
                        "position": {"x": 16, "y": 12, "width": 920, "height": 56},
                    },
                    {
                        "id": "slicer_region",
                        "visual_type": "slicer",
                        "title": "Region",
                        "rationale": "Allows executives to filter all visuals by geographic region.",
                        "position": {"x": 952, "y": 12, "width": 312, "height": 56},
                        "category": {"table": "Sales", "field": "Region", "field_type": "Column"},
                    },
                    {
                        "id": "kpi_revenue",
                        "visual_type": "card",
                        "title": "إجمالي الإيرادات (Total Revenue)",
                        "rationale": "Headline top-line KPI.",
                        "position": {"x": 16, "y": 80, "width": 300, "height": 110},
                        "values": [{"table": "_Measures", "field": "Total Revenue", "field_type": "Measure"}],
                    },
                    {
                        "id": "kpi_profit",
                        "visual_type": "card",
                        "title": "صافي الربح (Total Profit)",
                        "rationale": "Headline profitability KPI.",
                        "position": {"x": 332, "y": 80, "width": 300, "height": 110},
                        "values": [{"table": "_Measures", "field": "Total Profit", "field_type": "Measure"}],
                    },
                    {
                        "id": "kpi_margin",
                        "visual_type": "card",
                        "title": "هامش الربح (Margin %)",
                        "rationale": "Profitability efficiency KPI.",
                        "position": {"x": 648, "y": 80, "width": 300, "height": 110},
                        "values": [{"table": "_Measures", "field": "Profit Margin %", "field_type": "Measure"}],
                    },
                    {
                        "id": "kpi_orders",
                        "visual_type": "card",
                        "title": "عدد الطلبات (Total Orders)",
                        "rationale": "Order volume KPI.",
                        "position": {"x": 964, "y": 80, "width": 300, "height": 110},
                        "values": [{"table": "_Measures", "field": "Total Orders", "field_type": "Measure"}],
                    },
                    {
                        "id": "chart_trend",
                        "visual_type": "areaChart",
                        "title": "Revenue Trend Over Time",
                        "rationale": "Shows growth trajectory and seasonality.",
                        "position": {"x": 16, "y": 204, "width": 616, "height": 244},
                        "category": {"table": "Sales", "field": "OrderDate", "field_type": "Column"},
                        "values": [{"table": "_Measures", "field": "Total Revenue", "field_type": "Measure"}],
                    },
                    {
                        "id": "chart_category",
                        "visual_type": "lineClusteredColumnComboChart",
                        "title": "Revenue & Margin % by Category",
                        "rationale": "Compares top-line contribution vs profitability per product category.",
                        "position": {"x": 648, "y": 204, "width": 616, "height": 244},
                        "category": {"table": "Products", "field": "Category", "field_type": "Column"},
                        "values": [{"table": "_Measures", "field": "Total Revenue", "field_type": "Measure"}],
                        "line_values": [{"table": "_Measures", "field": "Profit Margin %", "field_type": "Measure"}],
                    },
                    {
                        "id": "chart_region",
                        "visual_type": "clusteredBarChart",
                        "title": "Revenue by Region",
                        "rationale": "Ranks geographic markets cleanly.",
                        "position": {"x": 16, "y": 462, "width": 616, "height": 244},
                        "category": {"table": "Sales", "field": "Region", "field_type": "Column"},
                        "values": [{"table": "_Measures", "field": "Total Revenue", "field_type": "Measure"}],
                    },
                    {
                        "id": "tbl_category",
                        "visual_type": "tableEx",
                        "title": "Category Performance Detail",
                        "rationale": "Provides exact numbers for drill-down review.",
                        "position": {"x": 648, "y": 462, "width": 616, "height": 244},
                        "category": {"table": "Products", "field": "Category", "field_type": "Column"},
                        "values": [
                            {"table": "_Measures", "field": "Total Revenue", "field_type": "Measure"},
                            {"table": "_Measures", "field": "Profit Margin %", "field_type": "Measure"},
                        ],
                    },
                ],
            }
        ],
    }
