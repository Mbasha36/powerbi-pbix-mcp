"""DAX static validation, safe formatting, and non-destructive DEFINE MEASURE query builder."""

from __future__ import annotations

import re
from typing import Iterable

from powerbi_pbix_mcp.models import (
    DashboardPlan,
    FieldBinding,
    ModelSnapshot,
    PlannedMeasure,
    PlannedVisual,
)

# Common hallucinated or SQL/Excel/Python functions that do NOT exist in DAX
FORBIDDEN_DAX_FUNCTIONS: dict[str, str] = {
    "COALESCE_SQL": "Use DAX COALESCE()",
    "IFNULL": "Use COALESCE() or IF(ISBLANK(...), ...)",
    "NVL": "Use COALESCE()",
    "ISNULL": "Use ISBLANK()",
    "CASE": "Use SWITCH() or IF()",
    "SUBSTRING": "Use MID()",
    "DATE_TRUNC": "Use STARTOFMONTH()/DATE(YEAR(...), MONTH(...), 1)",
    "COUNT_DISTINCT": "Use DISTINCTCOUNT()",
    "AVG": "Use AVERAGE()",
    "STR": "Use FORMAT()",
    "LEN_SQL": "Use LEN()",
}

# Unsafe division pattern like `/ SUM(` without DIVIDE()
RAW_DIVISION_RE = re.compile(r"\)\s*/\s*([A-Z_]+\(|\[)", re.IGNORECASE)


def quote_table(table_name: str) -> str:
    """Safely quote a Power BI table name for DAX."""
    escaped = table_name.replace("'", "''")
    return f"'{escaped}'"


def dax_col_ref(table: str, column: str) -> str:
    return f"{quote_table(table)}[{column}]"


def dax_measure_ref(measure_name: str) -> str:
    return f"[{measure_name}]"


def validate_dax_expression(name: str, expression: str) -> list[str]:
    """Perform fast static checks to catch common DAX errors and Power BI pitfalls."""
    warnings: list[str] = []
    expr = (expression or "").strip()
    if not expr:
        return [f"Measure '{name}' has an empty DAX expression."]

    # 1. Balanced parentheses & brackets & double quotes
    if expr.count("(") != expr.count(")"):
        warnings.append(f"Measure '{name}' has unbalanced parentheses `(` / `)`.")
    if expr.count("[") != expr.count("]"):
        warnings.append(f"Measure '{name}' has unbalanced square brackets `[` / `]`.")

    # 2. Check forbidden non-DAX functions
    for bad_fn, suggestion in FORBIDDEN_DAX_FUNCTIONS.items():
        if re.search(rf"\b{re.escape(bad_fn)}\s*\(", expr, re.IGNORECASE):
            warnings.append(
                f"Measure '{name}' uses non-DAX function `{bad_fn}()`. {suggestion}."
            )

    # 3. Check raw division instead of DIVIDE()
    if RAW_DIVISION_RE.search(expr) and "DIVIDE(" not in expr.upper():
        warnings.append(
            f"Measure '{name}' uses raw `/` division — prefer `DIVIDE(num, denom, 0)` to prevent Infinity/NaN in visuals."
        )

    # 4. Discourage slow/fragile patterns on large models
    if re.search(r"\bFILTER\s*\(\s*'[^']+'\s*,", expr, re.IGNORECASE):
        warnings.append(
            f"Measure '{name}' filters an entire table inside FILTER(). Prefer column predicates in CALCULATE() or FILTER(ALL(Table[Col]), ...) for best Power BI performance."
        )

    return warnings


def build_define_measures_block(
    measures: Iterable[PlannedMeasure],
    default_table: str,
    existing_tables: set[str],
) -> str:
    """Build a DAX DEFINE block so planned measures can be evaluated BEFORE modifying the PBIX model."""
    lines: list[str] = []
    for m in measures:
        target_table = m.table if m.table in existing_tables else default_table
        expr = m.dax_expression.strip()
        lines.append(f"    MEASURE {quote_table(target_table)}[{m.name}] = {expr}")
    if not lines:
        return ""
    return "DEFINE\n" + "\n".join(lines) + "\n"


def _field_to_dax_value_expr(binding: FieldBinding) -> str:
    if binding.field_type == "Measure":
        return dax_measure_ref(binding.field)
    col = dax_col_ref(binding.table, binding.field)
    agg = binding.aggregation
    if agg in ("Sum", "None"):
        return f"SUM({col})"
    if agg == "Avg":
        return f"AVERAGE({col})"
    if agg == "Count":
        return f"COUNTROWS(VALUES({col}))"
    if agg == "CountNonNull":
        return f"COUNT({col})"
    if agg == "Min":
        return f"MIN({col})"
    if agg == "Max":
        return f"MAX({col})"
    return f"SUM({col})"


def build_measure_eval_dax(
    measure: PlannedMeasure,
    all_planned_measures: list[PlannedMeasure],
    default_table: str,
    existing_tables: set[str],
) -> str:
    """Build a non-destructive DAX query evaluating a single planned measure."""
    define_block = build_define_measures_block(
        all_planned_measures, default_table, existing_tables
    )
    return (
        f"{define_block}"
        f"EVALUATE\n"
        f"ROW(\"__value\", {dax_measure_ref(measure.name)})"
    )


def build_visual_preview_dax(
    visual: PlannedVisual,
    all_planned_measures: list[PlannedMeasure],
    default_table: str,
    existing_tables: set[str],
) -> str | None:
    """Build a non-destructive DAX query to fetch REAL numbers for any planned visual."""
    if visual.visual_type in ("textbox", "shape"):
        return None

    define_block = build_define_measures_block(
        all_planned_measures, default_table, existing_tables
    )

    # KPI Card or Multi-Row Card
    if visual.visual_type in ("card", "multiRowCard"):
        if not visual.values:
            return None
        row_pairs = []
        for idx, val in enumerate(visual.values):
            alias = (val.display_name or val.field).replace('"', '""')
            row_pairs.append(f'"{alias}", {_field_to_dax_value_expr(val)}')
        return f"{define_block}EVALUATE\nROW({', '.join(row_pairs)})"

    # Slicer: distinct top values of the slicer column
    if visual.visual_type == "slicer":
        target = visual.category or (visual.values[0] if visual.values else None)
        if target is None:
            return None
        col = dax_col_ref(target.table, target.field)
        return (
            f"EVALUATE\n"
            f"TOPN(12, VALUES({col}), {col}, ASC)"
        )

    # Table / Matrix
    if visual.visual_type in ("tableEx", "pivotTable"):
        group_cols: list[FieldBinding] = []
        if visual.visual_type == "pivotTable":
            group_cols.extend(visual.rows)
            group_cols.extend(visual.columns)
        else:
            if visual.category:
                group_cols.append(visual.category)
            group_cols.extend([v for v in visual.values if v.field_type == "Column"])
        measures = [v for v in visual.values if v.field_type == "Measure"]
        if not group_cols and not measures:
            return None
        col_refs = [dax_col_ref(c.table, c.field) for c in group_cols]
        meas_pairs = [
            f'"{(m.display_name or m.field).replace(chr(34), chr(34)*2)}", {_field_to_dax_value_expr(m)}'
            for m in measures
        ]
        args = ", ".join(col_refs + meas_pairs)
        top_n = visual.top_n or 15
        if measures:
            order_col = f'"{(measures[0].display_name or measures[0].field).replace(chr(34), chr(34)*2)}"'
            order_dir = "DESC" if visual.sort_descending else "ASC"
            return (
                f"{define_block}EVALUATE\n"
                f"TOPN({top_n}, SUMMARIZECOLUMNS({args}), [{measures[0].field}], {order_dir})"
                if not col_refs
                else f"{define_block}EVALUATE\n"
                f"VAR _tbl = SUMMARIZECOLUMNS({args})\n"
                f"RETURN TOPN({top_n}, _tbl, {order_col}, {order_dir})"
            )
        return f"{define_block}EVALUATE\nTOPN({top_n}, SUMMARIZECOLUMNS({args}))"

    # Charts (Bar, Column, Line, Area, Combo, Donut, Pie, Treemap)
    all_vals = list(visual.values) + list(visual.line_values)
    if not visual.category or not all_vals:
        return None
    cat_ref = dax_col_ref(visual.category.table, visual.category.field)
    group_refs = [cat_ref]
    if visual.series:
        group_refs.append(dax_col_ref(visual.series.table, visual.series.field))

    meas_pairs = []
    for v in all_vals:
        alias = (v.display_name or v.field).replace('"', '""')
        meas_pairs.append(f'"{alias}", {_field_to_dax_value_expr(v)}')

    args = ", ".join(group_refs + meas_pairs)
    is_time_chart = visual.visual_type in ("lineChart", "areaChart", "stackedAreaChart")
    top_n = visual.top_n or (24 if is_time_chart else 10)
    if is_time_chart:
        return (
            f"{define_block}EVALUATE\n"
            f"VAR _tbl = SUMMARIZECOLUMNS({args})\n"
            f"RETURN TOPN({top_n}, _tbl, {cat_ref}, ASC)"
        )
    primary_alias = (all_vals[0].display_name or all_vals[0].field).replace('"', '""')
    order_dir = "DESC" if visual.sort_descending else "ASC"
    return (
        f"{define_block}EVALUATE\n"
        f"VAR _tbl = SUMMARIZECOLUMNS({args})\n"
        f"RETURN TOPN({top_n}, _tbl, \"{primary_alias}\", {order_dir})"
    )


def format_numeric_value(value: object, format_string: str | None = None) -> str:
    """Format a live numeric result similarly to Power BI format strings."""
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)

    fmt = (format_string or "").strip()
    if "%" in fmt:
        # Power BI stores percentages as decimals (0.184 -> 18.4%)
        return f"{num * 100:,.1f}%"

    # Detect currency prefix
    currency = ""
    for sym in ("EGP ", "SAR ", "AED ", "USD ", "$", "€", "£"):
        if fmt.startswith(sym) or f'"{sym.strip()}"' in fmt:
            currency = sym
            break

    abs_n = abs(num)
    if abs_n >= 1_000_000_000:
        return f"{currency}{num / 1_000_000_000:,.2f}B"
    if abs_n >= 1_000_000:
        return f"{currency}{num / 1_000_000:,.2f}M"
    if abs_n >= 10_000:
        return f"{currency}{num / 1_000:,.1f}K"
    if "." in fmt:
        return f"{currency}{num:,.2f}"
    return f"{currency}{num:,.0f}"


def validate_plan_bindings(plan: DashboardPlan, snapshot: ModelSnapshot) -> list[str]:
    """Verify every visual field binding points to a real or planned table/column/measure."""
    errors: list[str] = []

    known_tables: dict[str, set[str]] = {}
    known_measures: set[str] = set()

    for t in snapshot.tables:
        known_tables[t.name] = {c.name for c in t.columns}
        for m in t.measures:
            known_measures.add(m.name)

    for ct in plan.calculated_tables:
        known_tables.setdefault(ct.name, set())
        if ct.mark_as_date_table:
            # Standard calendar columns commonly generated in Date table
            known_tables[ct.name].update(
                {"Date", "Year", "Quarter", "Month", "MonthName", "MonthNumber", "YearMonth", "Day", "Weekday"}
            )
    for cc in plan.calculated_columns:
        known_tables.setdefault(cc.table, set()).add(cc.name)
    for pm in plan.measures:
        known_tables.setdefault(pm.table, set())
        known_measures.add(pm.name)

    def _check_binding(page_name: str, vis_id: str, b: FieldBinding) -> None:
        if b.field_type == "Measure":
            if b.field not in known_measures:
                errors.append(
                    f"[{page_name}/{vis_id}] Measure '{b.field}' does not exist in model or planned measures."
                )
        else:
            if b.table not in known_tables:
                errors.append(
                    f"[{page_name}/{vis_id}] Table '{b.table}' does not exist in model or planned tables."
                )
            elif known_tables[b.table] and b.field not in known_tables[b.table]:
                errors.append(
                    f"[{page_name}/{vis_id}] Column '{b.table}[{b.field}]' does not exist in model or planned columns."
                )

    for page in plan.pages:
        for vis in page.visuals:
            for b in [
                *([vis.category] if vis.category else []),
                *([vis.series] if vis.series else []),
                *vis.values,
                *vis.line_values,
                *vis.rows,
                *vis.columns,
            ]:
                _check_binding(page.display_name, vis.id, b)

    return errors
