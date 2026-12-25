"""Pydantic v2 data models for the 4-stage Power BI (.pbix) MCP workflow."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class WorkflowStage(str, Enum):
    """Strict 4-stage lifecycle enforced by the MCP state machine."""

    INIT = "init"
    STAGE1_DISCOVERED = "stage1_discovered"
    STAGE1_ANSWERED = "stage1_answered"
    STAGE2_UNDERSTOOD = "stage2_understood"
    STAGE3_PLANNED = "stage3_planned"
    STAGE3_APPROVED = "stage3_approved"
    STAGE4_MODEL_APPLIED = "stage4_model_applied"
    STAGE4_COMPLETED = "stage4_completed"


# ---------------------------------------------------------------------------
# Strict native Power BI core visual whitelist (zero custom/fragile visuals)
# ---------------------------------------------------------------------------
NATIVE_VISUAL_TYPES: tuple[str, ...] = (
    "card",
    "multiRowCard",
    "clusteredColumnChart",
    "clusteredBarChart",
    "stackedColumnChart",
    "stackedBarChart",
    "hundredPercentStackedBarChart",
    "hundredPercentStackedColumnChart",
    "lineChart",
    "areaChart",
    "stackedAreaChart",
    "lineClusteredColumnComboChart",
    "lineStackedColumnComboChart",
    "donutChart",
    "pieChart",
    "treemap",
    "tableEx",
    "pivotTable",
    "slicer",
    "textbox",
    "shape",
)

NativeVisualType = Literal[
    "card",
    "multiRowCard",
    "clusteredColumnChart",
    "clusteredBarChart",
    "stackedColumnChart",
    "stackedBarChart",
    "hundredPercentStackedBarChart",
    "hundredPercentStackedColumnChart",
    "lineChart",
    "areaChart",
    "stackedAreaChart",
    "lineClusteredColumnComboChart",
    "lineStackedColumnComboChart",
    "donutChart",
    "pieChart",
    "treemap",
    "tableEx",
    "pivotTable",
    "slicer",
    "textbox",
    "shape",
]


# ---------------------------------------------------------------------------
# Semantic Model Inspection Schemas
# ---------------------------------------------------------------------------
class DesktopInstance(BaseModel):
    port: int
    workspace_path: str = ""
    database_name: str = ""
    window_title: str = ""
    pbix_path: str = ""
    install_type: str = "desktop"


class ColumnInfo(BaseModel):
    name: str
    data_type: str = "String"
    is_hidden: bool = False
    is_key: bool = False
    is_calculated: bool = False
    expression: str | None = None
    format_string: str | None = None
    summarize_by: str | None = None
    description: str | None = None


class MeasureInfo(BaseModel):
    name: str
    table: str
    expression: str
    format_string: str | None = None
    display_folder: str | None = None
    description: str | None = None
    is_hidden: bool = False


class RelationshipInfo(BaseModel):
    name: str = ""
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    is_active: bool = True
    cross_filtering_behavior: str = "OneDirection"
    from_cardinality: str = "Many"
    to_cardinality: str = "One"


class TableInfo(BaseModel):
    name: str
    is_hidden: bool = False
    is_calculated: bool = False
    expression: str | None = None
    row_count: int | None = None
    columns: list[ColumnInfo] = Field(default_factory=list)
    measures: list[MeasureInfo] = Field(default_factory=list)
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class ExistingReportSummary(BaseModel):
    pbix_path: str
    report_format: Literal["pbir", "legacy_layout", "empty", "unknown"] = "unknown"
    pages: list[dict[str, Any]] = Field(default_factory=list)
    has_security_bindings: bool = False
    has_custom_theme: bool = False


class ModelSnapshot(BaseModel):
    database_name: str = ""
    port: int | None = None
    pbix_path: str = ""
    tables: list[TableInfo] = Field(default_factory=list)
    relationships: list[RelationshipInfo] = Field(default_factory=list)
    report_summary: ExistingReportSummary | None = None
    captured_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Stage 1: Clarifying Questions & Answers
# ---------------------------------------------------------------------------
class ClarifyingQuestion(BaseModel):
    id: str
    category: Literal[
        "domain_goal",
        "grain_and_dates",
        "kpi_definitions",
        "currency_and_units",
        "audience_and_design",
        "data_anomalies",
    ]
    question_ar: str
    question_en: str
    why_needed: str
    detected_context: str = ""
    suggested_options: list[str] = Field(default_factory=list)


class Stage1DiscoveryResult(BaseModel):
    pbix_path: str
    connection_mode: Literal["live_desktop", "offline_pbix", "mock"] = "live_desktop"
    table_count: int
    total_columns: int
    existing_measures_count: int
    relationship_count: int
    existing_pages_count: int
    quick_summary: str
    questions: list[ClarifyingQuestion] = Field(default_factory=list)


class UserBusinessContext(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    additional_notes: str = ""
    preferred_language: Literal["ar", "en", "bilingual"] = "ar"
    currency_symbol: str = ""
    fiscal_year_start_month: int = 1
    target_audience: str = ""
    primary_goals: list[str] = Field(default_factory=list)
    submitted_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Stage 2: Deep Data Profiling & Domain Understanding
# ---------------------------------------------------------------------------
class ColumnProfile(BaseModel):
    table: str
    column: str
    data_type: str
    row_count: int = 0
    distinct_count: int = 0
    null_count: int = 0
    null_pct: float = 0.0
    min_value: Any = None
    max_value: Any = None
    sum_value: float | None = None
    avg_value: float | None = None
    top_values: list[dict[str, Any]] = Field(default_factory=list)
    semantic_role: Literal[
        "primary_key",
        "foreign_key",
        "date",
        "measure_candidate",
        "category",
        "geography",
        "status",
        "text_detail",
        "identifier",
    ] = "category"


class TableProfile(BaseModel):
    name: str
    row_count: int = 0
    table_role: Literal["fact", "dimension", "date", "measures_holder", "bridge", "unknown"] = "unknown"
    grain_hypothesis: str = ""
    column_profiles: list[ColumnProfile] = Field(default_factory=list)
    data_quality_flags: list[str] = Field(default_factory=list)


class Stage2Understanding(BaseModel):
    inferred_domain: str
    domain_confidence: float = Field(ge=0.0, le=1.0, default=0.8)
    business_narrative: str
    date_spine_status: str
    recommended_date_column: str | None = None
    star_schema_assessment: str
    table_profiles: list[TableProfile] = Field(default_factory=list)
    data_quality_issues: list[str] = Field(default_factory=list)
    recommended_modeling_actions: list[str] = Field(default_factory=list)
    recommended_analytical_angles: list[str] = Field(default_factory=list)
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Stage 3: Blueprint / Plan Specification & Preview Results
# ---------------------------------------------------------------------------
class PlannedCalculatedTable(BaseModel):
    name: str
    dax_expression: str
    purpose: str
    mark_as_date_table: bool = False
    date_column: str | None = None
    is_measures_table: bool = False


class PlannedCalculatedColumn(BaseModel):
    table: str
    name: str
    dax_expression: str
    data_type: str = "String"
    format_string: str | None = None
    purpose: str


class PlannedRelationship(BaseModel):
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    is_active: bool = True
    cross_filtering_behavior: Literal["OneDirection", "BothDirections"] = "OneDirection"
    purpose: str = ""


class PlannedMeasure(BaseModel):
    name: str
    table: str = "_Measures"
    dax_expression: str
    format_string: str = "#,##0"
    display_folder: str = "KPIs"
    business_definition: str
    why_included: str
    evaluated_value: Any = None
    formatted_preview_value: str | None = None


class FieldBinding(BaseModel):
    table: str
    field: str
    field_type: Literal["Measure", "Column"] = "Measure"
    aggregation: Literal["None", "Sum", "Avg", "Count", "CountNonNull", "Min", "Max"] = "None"
    display_name: str | None = None


class VisualPosition(BaseModel):
    x: float = Field(ge=0, le=1280)
    y: float = Field(ge=0, le=720)
    width: float = Field(gt=20, le=1280)
    height: float = Field(gt=20, le=720)
    z: int = 0


class PlannedVisual(BaseModel):
    id: str
    visual_type: NativeVisualType
    title: str
    subtitle: str = ""
    rationale: str = ""
    position: VisualPosition
    category: FieldBinding | None = None
    series: FieldBinding | None = None
    values: list[FieldBinding] = Field(default_factory=list)
    line_values: list[FieldBinding] = Field(default_factory=list)
    rows: list[FieldBinding] = Field(default_factory=list)
    columns: list[FieldBinding] = Field(default_factory=list)
    text_content: str | None = None
    sort_by: str | None = None
    sort_descending: bool = True
    top_n: int | None = None
    show_data_labels: bool = True
    slicer_style: Literal["Dropdown", "Basic", "Between", "Tile"] = "Dropdown"
    accent_color: str | None = None


class PlannedPage(BaseModel):
    id: str
    display_name: str
    purpose: str
    width: int = 1280
    height: int = 720
    background_color: str = "#F4F6F9"
    visuals: list[PlannedVisual] = Field(default_factory=list)


class DashboardTheme(BaseModel):
    name: str = "Executive Clean"
    primary_color: str = "#1B4F72"
    secondary_color: str = "#2E86C1"
    accent_color: str = "#1ABC9C"
    warning_color: str = "#F39C12"
    danger_color: str = "#E74C3C"
    background_color: str = "#F4F6F9"
    card_background: str = "#FFFFFF"
    text_primary: str = "#1C2833"
    text_secondary: str = "#566573"
    border_color: str = "#E5E8E8"
    font_family: str = "Segoe UI"
    data_colors: list[str] = Field(
        default_factory=lambda: [
            "#1B4F72",
            "#2E86C1",
            "#1ABC9C",
            "#F39C12",
            "#8E44AD",
            "#E74C3C",
            "#34495E",
            "#16A085",
        ]
    )


class DashboardPlan(BaseModel):
    plan_version: int = 1
    title: str
    executive_summary: str
    language: Literal["ar", "en", "bilingual"] = "ar"
    theme: DashboardTheme = Field(default_factory=DashboardTheme)
    calculated_tables: list[PlannedCalculatedTable] = Field(default_factory=list)
    calculated_columns: list[PlannedCalculatedColumn] = Field(default_factory=list)
    relationships: list[PlannedRelationship] = Field(default_factory=list)
    measures: list[PlannedMeasure] = Field(default_factory=list)
    pages: list[PlannedPage] = Field(default_factory=list)
    replace_existing_pages: bool = False

    @field_validator("pages")
    @classmethod
    def check_pages_not_empty(cls, v: list[PlannedPage]) -> list[PlannedPage]:
        if not v:
            raise ValueError("Dashboard plan must include at least one page.")
        return v


class VisualPreviewData(BaseModel):
    visual_id: str
    data_source: Literal["live_dax", "offline_estimate", "sample_fallback"] = "live_dax"
    scalar_value: Any = None
    formatted_value: str | None = None
    categories: list[str] = Field(default_factory=list)
    series: dict[str, list[float]] = Field(default_factory=dict)
    line_series: dict[str, list[float]] = Field(default_factory=dict)
    table_columns: list[str] = Field(default_factory=list)
    table_rows: list[list[Any]] = Field(default_factory=list)
    error: str | None = None


class Stage3PreviewArtifact(BaseModel):
    plan_version: int
    preview_images: list[dict[str, str]] = Field(default_factory=list)
    blueprint_markdown_path: str = ""
    measure_evaluations: list[dict[str, Any]] = Field(default_factory=list)
    layout_warnings: list[str] = Field(default_factory=list)
    dax_warnings: list[str] = Field(default_factory=list)
    binding_errors: list[str] = Field(default_factory=list)
    generated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ApprovalRecord(BaseModel):
    approved: bool
    plan_version: int
    reviewer_notes: str = ""
    approved_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Stage 4: Execution Tracking
# ---------------------------------------------------------------------------
class ExecutionReport(BaseModel):
    pbix_path: str
    backup_path: str = ""
    report_format_written: str = ""
    tables_created: list[str] = Field(default_factory=list)
    columns_created: list[str] = Field(default_factory=list)
    relationships_created: list[str] = Field(default_factory=list)
    measures_created: list[str] = Field(default_factory=list)
    measures_verified: list[dict[str, Any]] = Field(default_factory=list)
    pages_written: list[str] = Field(default_factory=list)
    visuals_written: int = 0
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    model_applied: bool = False
    report_applied: bool = False
    executed_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Master Session State
# ---------------------------------------------------------------------------
class WorkflowSession(BaseModel):
    session_id: str
    pbix_path: str
    desktop_port: int | None = None
    stage: WorkflowStage = WorkflowStage.INIT
    model_snapshot: ModelSnapshot | None = None
    stage1_discovery: Stage1DiscoveryResult | None = None
    business_context: UserBusinessContext | None = None
    stage2_understanding: Stage2Understanding | None = None
    stage3_plan: DashboardPlan | None = None
    stage3_preview: Stage3PreviewArtifact | None = None
    approval: ApprovalRecord | None = None
    stage4_execution: ExecutionReport | None = None
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
