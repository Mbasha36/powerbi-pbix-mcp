"""Stage 1 (Initial Discovery & Clarifying Questions) and Stage 2 (Deep Data Understanding)."""

from __future__ import annotations

import re
from typing import Any

from powerbi_pbix_mcp.dax_safety import dax_col_ref, quote_table
from powerbi_pbix_mcp.desktop_bridge import PowerBIBridgeProtocol
from powerbi_pbix_mcp.models import (
    ClarifyingQuestion,
    ColumnInfo,
    ColumnProfile,
    ModelSnapshot,
    Stage1DiscoveryResult,
    Stage2Understanding,
    TableInfo,
    TableProfile,
    UserBusinessContext,
)

DATE_KEYWORDS = ("date", "time", "day", "month", "year", "period", "created", "updated", "تاريخ")
MONEY_KEYWORDS = (
    "revenue", "sales", "amount", "price", "cost", "profit", "margin", "discount",
    "tax", "total", "budget", "salary", "expense", "payment", "invoice", "مبيعات", "ربح", "تكلفة",
)
STATUS_KEYWORDS = ("status", "state", "flag", "cancel", "return", "active", "stage", "type", "حالة")
GEO_KEYWORDS = ("country", "city", "region", "governorate", "state", "area", "branch", "store", "location", "فرع", "محافظة")
ID_KEYWORDS = ("id", "key", "code", "sku", "no", "num", "number", "رقم", "كود")

DOMAIN_SIGNALS: dict[str, tuple[str, ...]] = {
    "Sales & Commercial Analytics": ("sales", "order", "customer", "product", "revenue", "invoice", "discount", "territory", "rep", "مبيعات"),
    "Finance & P&L": ("account", "ledger", "gl", "budget", "actual", "expense", "journal", "balance", "cashflow", "costcenter", "حسابات"),
    "E-Commerce & Retail": ("cart", "checkout", "sku", "store", "basket", "return", "channel", "promo", "pos"),
    "Supply Chain & Inventory": ("inventory", "stock", "warehouse", "supplier", "vendor", "shipment", "delivery", "leadtime", "po", "مخزون"),
    "HR & Workforce": ("employee", "department", "salary", "hire", "attrition", "attendance", "leave", "payroll", "headcount", "موظف"),
    "Marketing & CRM": ("campaign", "lead", "opportunity", "funnel", "conversion", "click", "impression", "spend", "roas"),
    "Healthcare & Operations": ("patient", "doctor", "clinic", "visit", "diagnosis", "bed", "claim", "ticket", "sla"),
}


def _col_is_date(col: ColumnInfo) -> bool:
    dt = col.data_type.lower()
    if "date" in dt or "time" in dt:
        return True
    return any(k in col.name.lower() for k in DATE_KEYWORDS)


def _col_is_numeric(col: ColumnInfo) -> bool:
    dt = col.data_type.lower()
    return any(t in dt for t in ("int", "double", "decimal", "float", "currency", "number", "whole"))


def _classify_column_role(col: ColumnInfo, distinct_count: int, row_count: int) -> str:
    low = col.name.lower()
    if _col_is_date(col):
        return "date"
    if col.is_key or (row_count > 0 and distinct_count == row_count and any(low.endswith(k) or k in low for k in ID_KEYWORDS)):
        return "primary_key"
    if any(low.endswith(k) for k in ("id", "_id", "key", "_key", "code")):
        return "foreign_key" if not _col_is_numeric(col) or distinct_count < row_count else "identifier"
    if any(k in low for k in GEO_KEYWORDS):
        return "geography"
    if any(k in low for k in STATUS_KEYWORDS):
        return "status"
    if _col_is_numeric(col):
        return "measure_candidate"
    if row_count > 0 and distinct_count <= min(50, max(10, int(row_count * 0.25))):
        return "category"
    return "text_detail"


# ---------------------------------------------------------------------------
# STAGE 1: Initial Inspection & Targeted Clarifying Questions
# ---------------------------------------------------------------------------
def build_stage1_discovery(
    snapshot: ModelSnapshot,
    connection_mode: str = "live_desktop",
) -> Stage1DiscoveryResult:
    """Inspect a model for the first time and produce smart clarifying questions about gaps."""
    visible_tables = [t for t in snapshot.tables if not t.is_hidden]
    total_cols = sum(len(t.columns) for t in visible_tables)
    total_measures = sum(len(t.measures) for t in snapshot.tables)
    existing_pages = len(snapshot.report_summary.pages) if snapshot.report_summary else 0

    date_cols: list[str] = []
    money_cols: list[str] = []
    status_cols: list[str] = []

    for tbl in visible_tables:
        for col in tbl.columns:
            ref = f"{tbl.name}[{col.name}]"
            low = col.name.lower()
            if _col_is_date(col):
                date_cols.append(ref)
            if _col_is_numeric(col) and any(k in low for k in MONEY_KEYWORDS):
                money_cols.append(ref)
            if any(k in low for k in STATUS_KEYWORDS):
                status_cols.append(ref)

    questions: list[ClarifyingQuestion] = []

    # Q1: Business goal & primary audience (always essential)
    questions.append(
        ClarifyingQuestion(
            id="q_business_goal",
            category="domain_goal",
            question_ar="إيه الهدف الأساسي من الداشبورد، ومين الجمهور اللي هيستخدمها (إدارة عليا، مدير مبيعات، فريق تشغيل، مالية)؟ وإيه أهم ٣ قرارات لازم الداشبورد تساعدهم ياخدوها؟",
            question_en="What is the primary goal of this dashboard, who is the target audience (Executive, Sales, Ops, Finance), and what are the top 3 decisions it must answer?",
            why_needed="Determines page hierarchy, executive KPIs vs operational detail tables, and level of granularity.",
            detected_context=f"Tables detected: {', '.join(t.name for t in visible_tables[:8])}",
            suggested_options=[
                "إدارة عليا (Executive Overview + Trends + KPIs)",
                "تحليل مبيعات وتجاري (Sales Performance & Products/Regions)",
                "متابعة تشغيلية تفصيلية (Operational Monitoring & Drill-down)",
                "تحليل مالي وربحية (Financial & Margin Analysis)",
            ],
        )
    )

    # Q2: Multiple date columns disambiguation
    if len(date_cols) > 1:
        questions.append(
            ClarifyingQuestion(
                id="q_primary_date",
                category="grain_and_dates",
                question_ar=f"لقيت أكتر من عمود تاريخ في الداتا ({', '.join(date_cols[:6])}). أنهي تاريخ هو المرجع الرسمي لحساب الأرقام الشهرية والسنوية؟ وهل السنة المالية بتبدأ من يناير ولا شهر تاني؟",
                question_en=f"Multiple date columns were found ({', '.join(date_cols[:6])}). Which date is the official primary axis for KPIs/trends, and what month does your fiscal year start?",
                why_needed="Choosing the wrong date column (e.g., ShipDate vs OrderDate) shifts monthly/YTD numbers silently.",
                detected_context=", ".join(date_cols[:6]),
                suggested_options=date_cols[:4],
            )
        )
    elif len(date_cols) == 1:
        questions.append(
            ClarifyingQuestion(
                id="q_fiscal_calendar",
                category="grain_and_dates",
                question_ar=f"عمود التاريخ الأساسي هو {date_cols[0]}. هل السنة المالية بتبدأ من يناير، وهل محتاج مقارنات زمنية زي YoY / MoM / YTD؟",
                question_en=f"Primary date column appears to be {date_cols[0]}. Does your fiscal year start in January, and do you want YoY / MoM / YTD time-intelligence measures?",
                why_needed="Controls whether to build a dedicated Date table and time-intelligence DAX measures.",
                detected_context=date_cols[0],
                suggested_options=["يناير + مقارنات YoY و MoM و YTD", "يوليو (سنة مالية) + مقارنات زمنية", "تاريخ عادي بدون مقارنات زمنية"],
            )
        )

    # Q3: Currency, tax/VAT, discounts & financial rules
    if money_cols:
        questions.append(
            ClarifyingQuestion(
                id="q_currency_and_net",
                category="currency_and_units",
                question_ar=f"فيه أعمدة مالية ({', '.join(money_cols[:6])}). إيه العملة الرسمية للعرض؟ وهل الأرقام دي صافية (Net) ولا شاملة ضريبة/خصم؟",
                question_en=f"Monetary columns detected ({', '.join(money_cols[:6])}). What currency should be formatted, and are values Net or Gross (before/after tax & discounts)?",
                why_needed="Prevents wrong currency formatting and ensures Net Revenue / Gross Margin formulas match company accounting.",
                detected_context=", ".join(money_cols[:6]),
                suggested_options=["EGP (جنيه مصري) — صافي", "SAR (ريال سعودي) — صافي", "USD ($) — صافي", "محتاج نحسب الصافي بعد خصم الضريبة/الخصومات"],
            )
        )

    # Q4: Status / Cancelled / Returns exclusion logic
    if status_cols:
        questions.append(
            ClarifyingQuestion(
                id="q_status_exclusions",
                category="data_anomalies",
                question_ar=f"لقيت أعمدة حالة ({', '.join(status_cols[:5])}). هل فيه حالات معينة (زي Cancelled أو Returned أو Pending) لازم نستبعدها من حسابات المبيعات/الأرباح الرئيسية؟",
                question_en=f"Status/flag columns detected ({', '.join(status_cols[:5])}). Should specific statuses (e.g., Cancelled, Returned, Draft) be excluded from core KPIs?",
                why_needed="Business rules around cancelled/returned records cannot be reliably guessed from schema alone.",
                detected_context=", ".join(status_cols[:5]),
                suggested_options=["استبعاد الملغي والمرتجع من صافي المبيعات مع قياس نسبة المرتجعات منفصلة", "حساب كل السجلات كما هي بدون استبعاد"],
            )
        )

    # Q5: Custom KPI definitions & targets
    questions.append(
        ClarifyingQuestion(
            id="q_kpi_targets",
            category="kpi_definitions",
            question_ar="هل في قياسات (KPIs) محددة بمعادلات خاصة بشركتك أو أرقام مستهدفة (Targets / Benchmarks) عايز نقارن بيها الأداء الفعلي؟",
            question_en="Are there specific company-defined KPIs, custom formulas, or Targets/Benchmarks we should compare actual performance against?",
            why_needed="Ensures planned DAX measures reflect official business KPIs and target variance rules.",
            detected_context=f"Existing measures in model: {total_measures}",
            suggested_options=["اقترح لي أفضل KPIs قياسية بناءً على الداتا", "عندي معادلات و Targets محددة هبعتها لك"],
        )
    )

    # Q6: Language, page count & visual style
    questions.append(
        ClarifyingQuestion(
            id="q_design_and_language",
            category="audience_and_design",
            question_ar="تحب لغة الداشبورد تكون إيه (عربي، إنجليزي، ولا ثنائي)، وكام صفحة تقريباً، وهل فيه ألوان معينة (Brand Colors) أو Theme (فاتح / داكن) مفضل؟",
            question_en="What dashboard language (Arabic, English, Bilingual), approximate number of pages, and color theme (Light Executive / Dark Modern / Brand colors) do you prefer?",
            why_needed="Shapes titles, number formatting, page architecture, and custom Power BI theme JSON.",
            detected_context=f"Existing report pages: {existing_pages}",
            suggested_options=[
                "إنجليزي — Executive Light (أزرق احترافي وخلفية فاتحة) — 2 إلى 3 صفحات",
                "عربي — Executive Light (أزرق احترافي وخلفية فاتحة) — 2 إلى 3 صفحات",
                "إنجليزي — Dark Executive Theme — صفحتين",
            ],
        )
    )

    table_summary = ", ".join(
        f"{t.name} ({len(t.columns)} cols)" for t in visible_tables[:10]
    )
    quick_summary = (
        f"Discovered {len(visible_tables)} visible tables ({total_cols} columns), "
        f"{len(snapshot.relationships)} relationships, {total_measures} existing measures, "
        f"and {existing_pages} existing report pages. Tables: {table_summary}."
    )

    return Stage1DiscoveryResult(
        pbix_path=snapshot.pbix_path,
        connection_mode=connection_mode,  # type: ignore[arg-type]
        table_count=len(visible_tables),
        total_columns=total_cols,
        existing_measures_count=total_measures,
        relationship_count=len(snapshot.relationships),
        existing_pages_count=existing_pages,
        quick_summary=quick_summary,
        questions=questions,
    )


# ---------------------------------------------------------------------------
# STAGE 2: Exhaustive Deep Data Profiling & Domain Synthesis
# ---------------------------------------------------------------------------
def run_deep_data_understanding(
    snapshot: ModelSnapshot,
    business_context: UserBusinessContext | None,
    bridge: PowerBIBridgeProtocol | None = None,
    max_profiled_cols_per_table: int = 18,
) -> Stage2Understanding:
    """Deeply profile every table & column using live DAX queries (or offline samples) and synthesize full domain understanding."""
    visible_tables = [t for t in snapshot.tables if not t.is_hidden]
    rel_from_tables = {r.from_table for r in snapshot.relationships}
    rel_to_tables = {r.to_table for r in snapshot.relationships}

    table_profiles: list[TableProfile] = []
    global_quality_issues: list[str] = []
    date_candidates: list[str] = []

    for tbl in visible_tables:
        row_count = tbl.row_count or 0
        if bridge is not None and snapshot.port is not None:
            try:
                rc_res = bridge.execute_dax(
                    f"EVALUATE ROW(\"rc\", COUNTROWS({quote_table(tbl.name)}))",
                    port=snapshot.port,
                    max_rows=1,
                )
                if rc_res.get("rows"):
                    val = list(rc_res["rows"][0].values())[0]
                    row_count = int(val or 0)
            except Exception:
                pass

        col_profiles: list[ColumnProfile] = []
        table_flags: list[str] = []
        if row_count == 0 and not tbl.measures:
            table_flags.append(f"Table '{tbl.name}' appears to have 0 rows.")

        for col in tbl.columns[:max_profiled_cols_per_table]:
            if col.is_hidden:
                continue
            prof = _profile_single_column(
                tbl=tbl,
                col=col,
                row_count=row_count,
                snapshot=snapshot,
                bridge=bridge,
            )
            col_profiles.append(prof)
            if prof.semantic_role == "date":
                date_candidates.append(f"{tbl.name}[{col.name}]")
            if prof.null_pct >= 20.0:
                flag = f"{tbl.name}[{col.name}] has {prof.null_pct:.1f}% blank/null values."
                table_flags.append(flag)
                global_quality_issues.append(flag)

        role = _infer_table_role(tbl, row_count, col_profiles, rel_from_tables, rel_to_tables)
        pk_cols = [c.column for c in col_profiles if c.semantic_role == "primary_key"]
        grain = (
            f"One row per unique {', '.join(pk_cols)}"
            if pk_cols
            else (
                "Transactional / event grain (multiple rows per key)"
                if role == "fact"
                else "Reference / lookup entity"
            )
        )
        table_profiles.append(
            TableProfile(
                name=tbl.name,
                row_count=row_count,
                table_role=role,  # type: ignore[arg-type]
                grain_hypothesis=grain,
                column_profiles=col_profiles,
                data_quality_flags=table_flags,
            )
        )

    # Infer business domain from schema + Stage 1 user answers
    domain, confidence = _infer_business_domain(visible_tables, business_context)

    # Assess Star Schema & Date Spine
    has_date_table = any(tp.table_role == "date" for tp in table_profiles)
    fact_tables = [tp.name for tp in table_profiles if tp.table_role == "fact"]
    dim_tables = [tp.name for tp in table_profiles if tp.table_role == "dimension"]

    if not snapshot.relationships and len(visible_tables) > 1:
        global_quality_issues.append(
            "No relationships defined between tables; visuals combining fields from multiple tables will not cross-filter."
        )
    inactive_rels = [r for r in snapshot.relationships if not r.is_active]
    if inactive_rels:
        global_quality_issues.append(
            f"{len(inactive_rels)} inactive relationship(s) exist; time-role measures may need USERELATIONSHIP()."
        )

    date_spine_status = (
        "Dedicated Date dimension table already exists."
        if has_date_table
        else (
            f"No dedicated Date table found; recommend creating a calculated 'DimDate' table linked to {date_candidates[0]}."
            if date_candidates
            else "No date columns detected in the model."
        )
    )

    star_assessment = (
        f"Identified {len(fact_tables)} fact table(s) ({', '.join(fact_tables) or 'none'}), "
        f"{len(dim_tables)} dimension table(s) ({', '.join(dim_tables) or 'none'}), "
        f"and {len(snapshot.relationships)} relationship(s)."
    )

    modeling_recs: list[str] = []
    if not has_date_table and date_candidates:
        modeling_recs.append(
            f"Create calculated 'DimDate' calendar table (CALENDARAUTO / CALENDAR) and link {date_candidates[0]} -> DimDate[Date]."
        )
    if not any(t.name.startswith("_") or "measure" in t.name.lower() for t in snapshot.tables):
        modeling_recs.append(
            "Create a dedicated '_Measures' display table with organized Display Folders (KPIs, Time Intelligence, Ratios)."
        )
    if not snapshot.relationships and len(visible_tables) > 1:
        modeling_recs.append("Establish One-to-Many single-direction relationships from dimension keys to fact foreign keys.")
    modeling_recs.append("Use explicit DAX measures with DIVIDE() and clean format strings for every visual.")

    angles = _recommend_analytical_angles(domain, table_profiles, date_candidates)
    narrative = _build_business_narrative(
        domain=domain,
        table_profiles=table_profiles,
        business_context=business_context,
        date_candidates=date_candidates,
    )

    return Stage2Understanding(
        inferred_domain=domain,
        domain_confidence=confidence,
        business_narrative=narrative,
        date_spine_status=date_spine_status,
        recommended_date_column=date_candidates[0] if date_candidates else None,
        star_schema_assessment=star_assessment,
        table_profiles=table_profiles,
        data_quality_issues=global_quality_issues,
        recommended_modeling_actions=modeling_recs,
        recommended_analytical_angles=angles,
    )


def _profile_single_column(
    tbl: TableInfo,
    col: ColumnInfo,
    row_count: int,
    snapshot: ModelSnapshot,
    bridge: PowerBIBridgeProtocol | None,
) -> ColumnProfile:
    distinct_count = 0
    null_count = 0
    min_val: Any = None
    max_val: Any = None
    sum_val: float | None = None
    avg_val: float | None = None
    top_values: list[dict[str, Any]] = []

    is_num = _col_is_numeric(col)
    is_dt = _col_is_date(col)

    if bridge is not None and snapshot.port is not None and row_count > 0:
        cref = dax_col_ref(tbl.name, col.name)
        tref = quote_table(tbl.name)
        metrics = [
            f'"dc", DISTINCTCOUNT({cref})',
            f'"blanks", COUNTBLANK({cref})',
        ]
        if is_num:
            metrics.extend(
                [
                    f'"mn", MIN({cref})',
                    f'"mx", MAX({cref})',
                    f'"sm", SUM({cref})',
                    f'"av", AVERAGE({cref})',
                ]
            )
        elif is_dt:
            metrics.extend([f'"mn", MIN({cref})', f'"mx", MAX({cref})'])

        try:
            res = bridge.execute_dax(
                f"EVALUATE ROW({', '.join(metrics)})",
                port=snapshot.port,
                max_rows=1,
            )
            if res.get("rows"):
                row = res["rows"][0]
                distinct_count = int(_pick(row, "dc") or 0)
                null_count = int(_pick(row, "blanks") or 0)
                min_val = _pick(row, "mn")
                max_val = _pick(row, "mx")
                if is_num:
                    raw_sm = _pick(row, "sm")
                    raw_av = _pick(row, "av")
                    sum_val = float(raw_sm) if raw_sm is not None else None
                    avg_val = float(raw_av) if raw_av is not None else None
        except Exception:
            pass

        # Top values for categorical/status/geo columns
        if not is_num and not is_dt and 0 < distinct_count <= 200:
            try:
                tv_res = bridge.execute_dax(
                    f"EVALUATE TOPN(5, SUMMARIZECOLUMNS({cref}, \"_cnt\", COUNTROWS({tref})), [_cnt], DESC)",
                    port=snapshot.port,
                    max_rows=5,
                )
                for r in tv_res.get("rows", []):
                    vals = list(r.values())
                    if len(vals) >= 2:
                        top_values.append({"value": vals[0], "count": vals[1]})
            except Exception:
                pass
    elif tbl.sample_rows:
        # Offline fallback from sample rows
        vals = [r.get(col.name) for r in tbl.sample_rows]
        non_null = [v for v in vals if v is not None and v != ""]
        null_count = len(vals) - len(non_null)
        distinct_count = len({str(v) for v in non_null})
        if non_null:
            if is_num:
                nums = []
                for v in non_null:
                    try:
                        nums.append(float(v))
                    except (TypeError, ValueError):
                        pass
                if nums:
                    min_val, max_val = min(nums), max(nums)
                    sum_val = sum(nums)
                    avg_val = sum_val / len(nums)
            else:
                freq: dict[str, int] = {}
                for v in non_null:
                    s = str(v)
                    freq[s] = freq.get(s, 0) + 1
                top_values = [
                    {"value": k, "count": c}
                    for k, c in sorted(freq.items(), key=lambda x: -x[1])[:5]
                ]

    denom = row_count if row_count > 0 else max(len(tbl.sample_rows), 1)
    null_pct = round((null_count / denom) * 100.0, 2) if denom > 0 else 0.0
    role = _classify_column_role(col, distinct_count, row_count)

    return ColumnProfile(
        table=tbl.name,
        column=col.name,
        data_type=col.data_type,
        row_count=row_count,
        distinct_count=distinct_count,
        null_count=null_count,
        null_pct=null_pct,
        min_value=min_val,
        max_value=max_val,
        sum_value=sum_val,
        avg_value=avg_val,
        top_values=top_values,
        semantic_role=role,  # type: ignore[arg-type]
    )


def _pick(row: dict[str, Any], key_suffix: str) -> Any:
    for k, v in row.items():
        if k == key_suffix or k.endswith(f"[{key_suffix}]"):
            return v
    return None


def _infer_table_role(
    tbl: TableInfo,
    row_count: int,
    col_profiles: list[ColumnProfile],
    rel_from_tables: set[str],
    rel_to_tables: set[str],
) -> str:
    low = tbl.name.lower()
    if tbl.measures and len(tbl.columns) <= 1:
        return "measures_holder"
    if any(k in low for k in ("date", "calendar", "dimdate", "dim_date")):
        return "date"
    if low.startswith("fact") or tbl.name in rel_from_tables and tbl.name not in rel_to_tables:
        return "fact"
    if low.startswith("dim") or tbl.name in rel_to_tables and tbl.name not in rel_from_tables:
        return "dimension"
    measure_cands = sum(1 for c in col_profiles if c.semantic_role == "measure_candidate")
    date_cols = sum(1 for c in col_profiles if c.semantic_role == "date")
    if measure_cands >= 2 and (date_cols >= 1 or row_count >= 50):
        return "fact"
    return "dimension"


def _infer_business_domain(
    tables: list[TableInfo],
    ctx: UserBusinessContext | None,
) -> tuple[str, float]:
    corpus_parts = []
    for t in tables:
        corpus_parts.append(t.name.lower())
        for c in t.columns:
            corpus_parts.append(c.name.lower())
    if ctx:
        corpus_parts.append(ctx.additional_notes.lower())
        corpus_parts.append(ctx.target_audience.lower())
        corpus_parts.extend(v.lower() for v in ctx.answers.values())
    corpus = " ".join(corpus_parts)

    best_domain = "General Business Analytics"
    best_score = 0
    for dom, keywords in DOMAIN_SIGNALS.items():
        score = sum(1 for kw in keywords if re.search(rf"{re.escape(kw)}", corpus))
        if score > best_score:
            best_score = score
            best_domain = dom

    conf = min(0.98, 0.45 + best_score * 0.1) if best_score > 0 else 0.55
    return best_domain, round(conf, 2)


def _recommend_analytical_angles(
    domain: str,
    profiles: list[TableProfile],
    date_candidates: list[str],
) -> list[str]:
    angles = [f"Executive KPI Summary tailored for {domain}"]
    if date_candidates:
        angles.append(f"Time-Series Trend & Period-over-Period Growth (MoM / YoY / YTD) on {date_candidates[0]}")
    has_geo = any(
        c.semantic_role == "geography" for tp in profiles for c in tp.column_profiles
    )
    if has_geo:
        angles.append("Geographic / Branch / Region Performance Comparison")
    angles.append("Top-N Contributors & Pareto (80/20) Breakdown by Primary Categories")
    angles.append("Interactive Detail Table with Cross-Filtering Slicers")
    return angles


def _build_business_narrative(
    domain: str,
    table_profiles: list[TableProfile],
    business_context: UserBusinessContext | None,
    date_candidates: list[str],
) -> str:
    facts = [f"{tp.name} ({tp.row_count:,} rows)" for tp in table_profiles if tp.table_role == "fact"]
    dims = [f"{tp.name} ({tp.row_count:,} rows)" for tp in table_profiles if tp.table_role == "dimension"]
    parts = [
        f"This semantic model represents a **{domain}** dataset.",
        f"Core fact table(s): {', '.join(facts) or 'inferred from main transactional table'}.",
        f"Supporting dimension table(s): {', '.join(dims) or 'embedded attributes'}.",
    ]
    if date_candidates:
        parts.append(f"Time axis available via {', '.join(date_candidates[:3])}.")
    if business_context and business_context.answers:
        parts.append(
            f"User business context incorporated ({len(business_context.answers)} clarifying answer(s), "
            f"language={business_context.preferred_language}, audience={business_context.target_audience or 'Executive/Business'})."
        )
    return " ".join(parts)
