"""Stage 3 Real-Data Evaluator, High-Res Dashboard Preview PNG Renderer, and Blueprint Reporter."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")  # Headless rendering safe on Windows & Linux servers
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
from matplotlib.ticker import FuncFormatter

from powerbi_pbix_mcp.dax_safety import (
    build_measure_eval_dax,
    build_visual_preview_dax,
    format_numeric_value,
    validate_dax_expression,
    validate_plan_bindings,
)
from powerbi_pbix_mcp.desktop_bridge import PowerBIBridgeProtocol
from powerbi_pbix_mcp.models import (
    DashboardPlan,
    DashboardTheme,
    ModelSnapshot,
    PlannedPage,
    PlannedVisual,
    Stage3PreviewArtifact,
    VisualPreviewData,
)
from powerbi_pbix_mcp.pbix_engine import validate_layout_overlaps


def _shape_text(text: str) -> str:
    """Properly reshape Arabic/RTL text for Matplotlib rendering if present."""
    if not text:
        return ""
    has_arabic = any("\u0600" <= ch <= "\u06FF" or "\u0750" <= ch <= "\u077F" for ch in text)
    if not has_arabic:
        return text
    try:
        import arabic_reshaper  # type: ignore
        from bidi.algorithm import get_display  # type: ignore

        reshaped = arabic_reshaper.reshape(text)
        return str(get_display(reshaped))
    except Exception:
        return text


def _truncate(text: str, max_len: int = 18) -> str:
    s = str(text)
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


# ---------------------------------------------------------------------------
# Live / Offline Real-Data Evaluation (Non-Destructive via DEFINE MEASURE)
# ---------------------------------------------------------------------------
def evaluate_plan_with_real_data(
    plan: DashboardPlan,
    snapshot: ModelSnapshot,
    bridge: PowerBIBridgeProtocol | None = None,
) -> tuple[list[dict[str, Any]], dict[str, VisualPreviewData], list[str]]:
    """
    Evaluate every planned measure & visual against the live Power BI Desktop model
    using non-destructive `DEFINE MEASURE ... EVALUATE ...` DAX queries.
    """
    dax_warnings: list[str] = []
    measure_evals: list[dict[str, Any]] = []
    visual_data: dict[str, VisualPreviewData] = {}

    existing_tables = {t.name for t in snapshot.tables if not t.is_hidden}
    default_table = next(iter(existing_tables), "Table")

    measure_format_map = {m.name: m.format_string for m in plan.measures}
    for t in snapshot.tables:
        for m in t.measures:
            measure_format_map.setdefault(m.name, m.format_string or "#,##0")

    # 1. Static DAX check + live evaluation of each planned measure
    for m in plan.measures:
        dax_warnings.extend(validate_dax_expression(m.name, m.dax_expression))
        eval_val: Any = None
        fmt_val = "—"
        status = "static_only"
        err_msg: str | None = None

        if bridge is not None and snapshot.port is not None:
            dax = build_measure_eval_dax(m, plan.measures, default_table, existing_tables)
            try:
                res = bridge.execute_dax(dax, port=snapshot.port, max_rows=1)
                rows = res.get("rows") or []
                if rows:
                    eval_val = list(rows[0].values())[0]
                    fmt_val = format_numeric_value(eval_val, m.format_string)
                    status = "live_verified"
            except Exception as exc:
                status = "dax_error"
                err_msg = str(exc)
                dax_warnings.append(f"Live DAX validation failed for [{m.name}]: {exc}")

        m.evaluated_value = eval_val
        m.formatted_preview_value = fmt_val
        measure_evals.append(
            {
                "name": m.name,
                "table": m.table,
                "display_folder": m.display_folder,
                "format_string": m.format_string,
                "evaluated_value": eval_val,
                "formatted_value": fmt_val,
                "status": status,
                "error": err_msg,
            }
        )

    # 2. Evaluate each visual's real chart data
    for page in plan.pages:
        for vis in page.visuals:
            vdata = _evaluate_single_visual(
                vis=vis,
                plan=plan,
                snapshot=snapshot,
                bridge=bridge,
                default_table=default_table,
                existing_tables=existing_tables,
                measure_format_map=measure_format_map,
            )
            visual_data[vis.id] = vdata

    return measure_evals, visual_data, dax_warnings


def _evaluate_single_visual(
    vis: PlannedVisual,
    plan: DashboardPlan,
    snapshot: ModelSnapshot,
    bridge: PowerBIBridgeProtocol | None,
    default_table: str,
    existing_tables: set[str],
    measure_format_map: dict[str, str],
) -> VisualPreviewData:
    if vis.visual_type in ("textbox", "shape"):
        return VisualPreviewData(visual_id=vis.id, data_source="live_dax")

    if bridge is not None and snapshot.port is not None:
        dax = build_visual_preview_dax(vis, plan.measures, default_table, existing_tables)
        if dax:
            try:
                res = bridge.execute_dax(dax, port=snapshot.port, max_rows=50)
                rows = res.get("rows") or []
                cols = res.get("columns") or (list(rows[0].keys()) if rows else [])
                return _rows_to_visual_data(vis, cols, rows, measure_format_map)
            except Exception as exc:
                return VisualPreviewData(
                    visual_id=vis.id,
                    data_source="live_dax",
                    error=str(exc),
                )

    return VisualPreviewData(
        visual_id=vis.id,
        data_source="offline_estimate",
        formatted_value="Pending Live Desktop",
    )


def _clean_col_label(raw_col: str) -> str:
    if "[" in raw_col and raw_col.endswith("]"):
        return raw_col.split("[", 1)[1][:-1]
    return raw_col


def _rows_to_visual_data(
    vis: PlannedVisual,
    cols: list[str],
    rows: list[dict[str, Any]],
    measure_format_map: dict[str, str],
) -> VisualPreviewData:
    if not rows:
        return VisualPreviewData(visual_id=vis.id, data_source="live_dax", formatted_value="No Data")

    if vis.visual_type == "card":
        val = list(rows[0].values())[0]
        fmt = measure_format_map.get(vis.values[0].field, "#,##0") if vis.values else "#,##0"
        return VisualPreviewData(
            visual_id=vis.id,
            data_source="live_dax",
            scalar_value=val,
            formatted_value=format_numeric_value(val, fmt),
        )

    if vis.visual_type == "multiRowCard":
        clean_cols = [_clean_col_label(c) for c in cols]
        formatted_row = []
        for idx, c in enumerate(cols):
            raw_v = rows[0].get(c)
            fmt = (
                measure_format_map.get(vis.values[idx].field, "#,##0")
                if idx < len(vis.values)
                else "#,##0"
            )
            formatted_row.append(format_numeric_value(raw_v, fmt))
        return VisualPreviewData(
            visual_id=vis.id,
            data_source="live_dax",
            table_columns=clean_cols,
            table_rows=[formatted_row],
        )

    if vis.visual_type == "slicer":
        cats = [str(list(r.values())[0]) for r in rows if list(r.values())[0] is not None]
        return VisualPreviewData(visual_id=vis.id, data_source="live_dax", categories=cats)

    if vis.visual_type in ("tableEx", "pivotTable"):
        clean_cols = [_clean_col_label(c) for c in cols]
        table_rows = []
        for r in rows[:12]:
            out_r = []
            for c in cols:
                v = r.get(c)
                if isinstance(v, (int, float)):
                    lbl = _clean_col_label(c)
                    out_r.append(format_numeric_value(v, measure_format_map.get(lbl, "#,##0")))
                else:
                    out_r.append("" if v is None else str(v))
            table_rows.append(out_r)
        return VisualPreviewData(
            visual_id=vis.id,
            data_source="live_dax",
            table_columns=clean_cols,
            table_rows=table_rows,
        )

    # Chart visuals (Category in col 0, numeric values in remaining cols)
    cat_col = cols[0]
    val_cols = cols[1:]
    categories = [str(r.get(cat_col, "")) for r in rows]
    n_primary = max(1, len(vis.values))
    series: dict[str, list[float]] = {}
    line_series: dict[str, list[float]] = {}

    for idx, vc in enumerate(val_cols):
        label = _clean_col_label(vc)
        nums = []
        for r in rows:
            raw = r.get(vc)
            try:
                nums.append(float(raw) if raw is not None else 0.0)
            except (TypeError, ValueError):
                nums.append(0.0)
        if vis.line_values and idx >= n_primary:
            line_series[label] = nums
        else:
            series[label] = nums

    return VisualPreviewData(
        visual_id=vis.id,
        data_source="live_dax",
        categories=categories,
        series=series,
        line_series=line_series,
    )


# ---------------------------------------------------------------------------
# High-Resolution Dashboard Mockup Image Renderer (1600x900 PNG per Page)
# ---------------------------------------------------------------------------
def render_page_preview_png(
    page: PlannedPage,
    theme: DashboardTheme,
    visual_data: dict[str, VisualPreviewData],
    output_path: Path,
    plan_version: int = 1,
) -> Path:
    """Render a crisp 16:9 Power BI dashboard preview image populated with REAL data."""
    fig = plt.figure(figsize=(16, 9), dpi=120, facecolor=page.background_color or theme.background_color)
    # Top status ribbon
    ribbon_ax = fig.add_axes([0.0, 0.955, 1.0, 0.045], facecolor=theme.primary_color)
    ribbon_ax.set_xticks([])
    ribbon_ax.set_yticks([])
    for sp in ribbon_ax.spines.values():
        sp.set_visible(False)
    ribbon_text = _shape_text(
        f"Power BI Preview (Real Data) — {page.display_name}  |  Plan v{plan_version}  |  Pending Approval"
    )
    ribbon_ax.text(
        0.015,
        0.5,
        ribbon_text,
        color="#FFFFFF",
        fontsize=10.5,
        fontweight="bold",
        va="center",
        ha="left",
    )

    canvas_top = 0.945
    canvas_bottom = 0.015
    canvas_h = canvas_top - canvas_bottom
    canvas_left = 0.01
    canvas_w = 0.98

    # Sort visuals by z-order so background shapes draw underneath cards/charts
    sorted_visuals = sorted(page.visuals, key=lambda v: (0 if v.visual_type == "shape" else 1, v.position.z))

    for vis in sorted_visuals:
        vx = canvas_left + (vis.position.x / page.width) * canvas_w
        vw = (vis.position.width / page.width) * canvas_w
        vh = (vis.position.height / page.height) * canvas_h
        # Power BI y=0 is TOP, Matplotlib y=0 is BOTTOM
        vy = canvas_top - ((vis.position.y + vis.position.height) / page.height) * canvas_h

        vw = max(0.02, min(vw, 1.0 - vx))
        vh = max(0.02, min(vh, 1.0 - max(0.0, vy)))
        vy = max(0.005, vy)

        vdata = visual_data.get(vis.id, VisualPreviewData(visual_id=vis.id))
        _draw_visual_widget(fig, (vx, vy, vw, vh), vis, vdata, theme)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=120, facecolor=fig.get_facecolor())
    plt.close(fig)
    return output_path


def _draw_card_container(
    fig: plt.Figure,
    rect: tuple[float, float, float, float],
    theme: DashboardTheme,
    bg_color: str | None = None,
    border: bool = True,
) -> plt.Axes:
    ax = fig.add_axes(rect, facecolor="none")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    patch = FancyBboxPatch(
        (0.005, 0.01),
        0.99,
        0.98,
        boxstyle="round,pad=0.01,rounding_size=0.03",
        facecolor=bg_color or theme.card_background,
        edgecolor=theme.border_color if border else "none",
        linewidth=1.1 if border else 0,
        transform=ax.transAxes,
    )
    ax.add_patch(patch)
    return ax


def _draw_visual_widget(
    fig: plt.Figure,
    rect: tuple[float, float, float, float],
    vis: PlannedVisual,
    vdata: VisualPreviewData,
    theme: DashboardTheme,
) -> None:
    vx, vy, vw, vh = rect
    vt = vis.visual_type

    if vt == "shape":
        _draw_card_container(
            fig, rect, theme, bg_color=vis.accent_color or theme.primary_color, border=False
        )
        return

    if vt == "textbox":
        ax = _draw_card_container(fig, rect, theme, bg_color=theme.card_background, border=False)
        ax.text(
            0.02,
            0.55,
            _shape_text(vis.text_content or vis.title),
            color=vis.accent_color or theme.primary_color,
            fontsize=15,
            fontweight="bold",
            va="center",
            ha="left",
        )
        if vis.subtitle:
            ax.text(
                0.02,
                0.18,
                _shape_text(vis.subtitle),
                color=theme.text_secondary,
                fontsize=9,
                va="center",
                ha="left",
            )
        return

    if vt == "card":
        ax = _draw_card_container(fig, rect, theme)
        # Top accent stripe
        stripe = mpatches.Rectangle(
            (0.01, 0.91), 0.98, 0.08, facecolor=vis.accent_color or theme.primary_color, edgecolor="none"
        )
        ax.add_patch(stripe)
        val_txt = vdata.formatted_value or "—"
        if vdata.error:
            val_txt = "DAX ERR"
        ax.text(
            0.5,
            0.56,
            _shape_text(str(val_txt)),
            color=vis.accent_color or theme.primary_color,
            fontsize=20,
            fontweight="bold",
            ha="center",
            va="center",
        )
        ax.text(
            0.5,
            0.20,
            _shape_text(vis.title),
            color=theme.text_secondary,
            fontsize=9.5,
            fontweight="bold",
            ha="center",
            va="center",
        )
        return

    if vt == "multiRowCard":
        ax = _draw_card_container(fig, rect, theme)
        ax.text(0.04, 0.86, _shape_text(vis.title), color=theme.text_primary, fontsize=10, fontweight="bold")
        cols = vdata.table_columns or [v.display_name or v.field for v in vis.values]
        vals = vdata.table_rows[0] if vdata.table_rows else ["—"] * len(cols)
        n = max(1, len(cols))
        for idx, (c_lbl, c_val) in enumerate(zip(cols, vals)):
            xp = (idx + 0.5) / n
            ax.text(xp, 0.48, _shape_text(str(c_val)), color=theme.primary_color, fontsize=14, fontweight="bold", ha="center")
            ax.text(xp, 0.22, _shape_text(_truncate(c_lbl, 16)), color=theme.text_secondary, fontsize=8.5, ha="center")
        return

    if vt == "slicer":
        ax = _draw_card_container(fig, rect, theme)
        ax.text(0.06, 0.72, _shape_text(vis.title), color=theme.text_secondary, fontsize=8.5, fontweight="bold")
        preview_items = ", ".join(vdata.categories[:3]) if vdata.categories else "All"
        box = FancyBboxPatch(
            (0.05, 0.14),
            0.90,
            0.44,
            boxstyle="round,pad=0.01,rounding_size=0.06",
            facecolor=theme.background_color,
            edgecolor=theme.border_color,
            linewidth=1.0,
        )
        ax.add_patch(box)
        ax.text(0.09, 0.36, _shape_text(_truncate(f"All  ({preview_items})", 28)), color=theme.text_primary, fontsize=8.5, va="center")
        ax.text(0.91, 0.36, "▾", color=theme.text_secondary, fontsize=10, va="center", ha="right")
        return

    # Container frame + title for Charts / Tables
    frame_ax = _draw_card_container(fig, rect, theme)
    frame_ax.text(
        0.03,
        0.92,
        _shape_text(vis.title),
        color=theme.text_primary,
        fontsize=10.5,
        fontweight="bold",
        va="top",
        ha="left",
    )
    if vis.subtitle:
        frame_ax.text(
            0.03,
            0.84,
            _shape_text(vis.subtitle),
            color=theme.text_secondary,
            fontsize=8,
            va="top",
            ha="left",
        )

    if vdata.error:
        frame_ax.text(0.5, 0.45, f"Query warning:\n{_truncate(vdata.error, 70)}", color=theme.danger_color, fontsize=8.5, ha="center", va="center")
        return

    if vt in ("tableEx", "pivotTable"):
        _draw_table_inside(frame_ax, vdata, theme)
        return

    # Inner chart axes inside container
    pad_l = vw * 0.11
    pad_r = vw * 0.05
    pad_b = vh * 0.18
    pad_t = vh * 0.22
    chart_rect = (vx + pad_l, vy + pad_b, max(0.02, vw - pad_l - pad_r), max(0.02, vh - pad_b - pad_t))
    ax = fig.add_axes(chart_rect, facecolor=theme.card_background)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(theme.border_color)
    ax.spines["bottom"].set_color(theme.border_color)
    ax.tick_params(colors=theme.text_secondary, labelsize=7.5)

    cats = [_shape_text(_truncate(c, 14)) for c in vdata.categories]
    if not cats or not vdata.series:
        ax.axis("off")
        ax.text(0.5, 0.5, "No rows returned", color=theme.text_secondary, fontsize=9, ha="center", va="center")
        return

    colors = theme.data_colors
    series_items = list(vdata.series.items())

    if vt in ("donutChart", "pieChart"):
        ax.axis("off")
        vals = [max(0.0, v) for v in series_items[0][1]]
        if sum(vals) <= 0:
            ax.text(0.5, 0.5, "All values zero", ha="center", va="center", fontsize=9)
            return
        wedgeprops = {"width": 0.42, "edgecolor": "white"} if vt == "donutChart" else {"edgecolor": "white"}
        ax.pie(
            vals[:7],
            labels=cats[:7],
            colors=colors[: len(vals[:7])],
            autopct="%1.0f%%",
            pctdistance=0.76,
            textprops={"fontsize": 7.5, "color": theme.text_primary},
            wedgeprops=wedgeprops,
        )
        return

    if vt == "treemap":
        ax.axis("off")
        vals = [max(0.01, abs(v)) for v in series_items[0][1][:8]]
        total = sum(vals) or 1.0
        cur_x = 0.0
        for idx, (lbl, val) in enumerate(zip(cats[:8], vals)):
            w_frac = val / total
            ax.add_patch(
                mpatches.Rectangle(
                    (cur_x, 0.05), max(0.01, w_frac - 0.01), 0.90,
                    facecolor=colors[idx % len(colors)], edgecolor="white", linewidth=1.2
                )
            )
            if w_frac > 0.09:
                ax.text(
                    cur_x + w_frac / 2, 0.5,
                    f"{lbl}\n{format_numeric_value(val)}",
                    color="white", fontsize=7.5, fontweight="bold", ha="center", va="center"
                )
            cur_x += w_frac
        return

    x = list(range(len(cats)))

    num_fmt = FuncFormatter(lambda val, _pos: format_numeric_value(val))

    if vt in ("clusteredBarChart", "stackedBarChart", "hundredPercentStackedBarChart"):
        left = [0.0] * len(cats)
        for s_idx, (s_name, s_vals) in enumerate(series_items):
            ax.barh(x, s_vals, left=left if "stacked" in vt.lower() else None, color=colors[s_idx % len(colors)], height=0.6, label=_shape_text(s_name))
            if "stacked" in vt.lower():
                left = [a + b for a, b in zip(left, s_vals)]
        ax.set_yticks(x)
        ax.set_yticklabels(cats)
        ax.invert_yaxis()
        ax.xaxis.set_major_formatter(num_fmt)
        max_bar = max((max(v) for _, v in series_items if v), default=1.0)
        if max_bar > 0 and "stacked" not in vt.lower():
            ax.set_xlim(0, max_bar * 1.18)
        if vis.show_data_labels and len(series_items) == 1:
            for idx, v in enumerate(series_items[0][1]):
                ax.text(v, idx, f" {format_numeric_value(v)}", va="center", ha="left", fontsize=7.5, color=theme.text_primary)
        ax.grid(axis="x", linestyle="--", alpha=0.35, color=theme.border_color)
        return

    if vt in ("lineChart", "areaChart", "stackedAreaChart"):
        for s_idx, (s_name, s_vals) in enumerate(series_items):
            col_c = colors[s_idx % len(colors)]
            ax.plot(x, s_vals, marker="o", markersize=3.5, linewidth=2.0, color=col_c, label=_shape_text(s_name))
            if "area" in vt.lower():
                ax.fill_between(x, s_vals, alpha=0.18, color=col_c)
        step = max(1, math.ceil(len(cats) / 8))
        ax.set_xticks(x[::step])
        ax.set_xticklabels(cats[::step], rotation=25, ha="right")
        ax.yaxis.set_major_formatter(num_fmt)
        ax.grid(axis="y", linestyle="--", alpha=0.35, color=theme.border_color)
        if len(series_items) > 1:
            ax.legend(fontsize=7, frameon=False)
        return

    if vt in ("lineClusteredColumnComboChart", "lineStackedColumnComboChart"):
        ax.bar(x, series_items[0][1], color=colors[0], width=0.55, label=_shape_text(series_items[0][0]))
        ax.set_xticks(x)
        ax.set_xticklabels(cats, rotation=22, ha="right")
        ax.yaxis.set_major_formatter(num_fmt)
        ax.grid(axis="y", linestyle="--", alpha=0.35, color=theme.border_color)
        if vdata.line_series:
            ax2 = ax.twinx()
            ax2.spines["top"].set_visible(False)
            for l_idx, (l_name, l_vals) in enumerate(vdata.line_series.items()):
                ax2.plot(x, l_vals, marker="o", linewidth=2.2, color=colors[(l_idx + 2) % len(colors)], label=_shape_text(l_name))
                if "%" in l_name or (l_vals and all(-1.5 <= lv <= 1.5 for lv in l_vals)):
                    ax2.yaxis.set_major_formatter(FuncFormatter(lambda val, _pos: f"{val * 100:.0f}%"))
                else:
                    ax2.yaxis.set_major_formatter(num_fmt)
            ax2.tick_params(colors=theme.text_secondary, labelsize=7.2)
        return

    # Default: Clustered / Stacked Column Chart
    n_s = len(series_items)
    width = 0.72 / max(1, n_s)
    bottom = [0.0] * len(cats)
    for s_idx, (s_name, s_vals) in enumerate(series_items):
        if "stacked" in vt.lower():
            ax.bar(x, s_vals, bottom=bottom, width=0.62, color=colors[s_idx % len(colors)], label=_shape_text(s_name))
            bottom = [a + b for a, b in zip(bottom, s_vals)]
        else:
            offset = (s_idx - (n_s - 1) / 2.0) * width
            bars = ax.bar([xi + offset for xi in x], s_vals, width=width * 0.92, color=colors[s_idx % len(colors)], label=_shape_text(s_name))
            if vis.show_data_labels and n_s == 1:
                for b in bars:
                    h = b.get_height()
                    ax.text(b.get_x() + b.get_width() / 2, h, format_numeric_value(h), ha="center", va="bottom", fontsize=7.0, color=theme.text_primary)
    ax.set_xticks(x)
    ax.set_xticklabels(cats, rotation=22, ha="right")
    ax.yaxis.set_major_formatter(num_fmt)
    ax.grid(axis="y", linestyle="--", alpha=0.35, color=theme.border_color)
    if n_s > 1:
        ax.legend(fontsize=7, frameon=False)


def _draw_table_inside(ax: plt.Axes, vdata: VisualPreviewData, theme: DashboardTheme) -> None:
    cols = vdata.table_columns[:6]
    rows = vdata.table_rows[:8]
    if not cols:
        ax.text(0.5, 0.45, "Table Preview (no columns)", color=theme.text_secondary, fontsize=9, ha="center")
        return
    n_cols = len(cols)
    # Header row
    ax.add_patch(mpatches.Rectangle((0.03, 0.74), 0.94, 0.11, facecolor=theme.primary_color, edgecolor="none"))
    for c_idx, col_name in enumerate(cols):
        xp = 0.04 + (c_idx / n_cols) * 0.92
        ax.text(xp, 0.795, _shape_text(_truncate(col_name, 14)), color="#FFFFFF", fontsize=7.8, fontweight="bold", va="center")
    # Data rows
    row_h = 0.68 / max(1, len(rows))
    for r_idx, r in enumerate(rows):
        y_top = 0.73 - (r_idx + 1) * row_h
        if r_idx % 2 == 1:
            ax.add_patch(mpatches.Rectangle((0.03, y_top), 0.94, row_h, facecolor=theme.background_color, edgecolor="none"))
        for c_idx, val in enumerate(r[:n_cols]):
            xp = 0.04 + (c_idx / n_cols) * 0.92
            ax.text(xp, y_top + row_h / 2, _shape_text(_truncate(str(val), 15)), color=theme.text_primary, fontsize=7.5, va="center")


# ---------------------------------------------------------------------------
# Full Stage 3 Preview + Markdown Blueprint Generator
# ---------------------------------------------------------------------------
def generate_stage3_preview_bundle(
    plan: DashboardPlan,
    snapshot: ModelSnapshot,
    artifact_dir: Path,
    bridge: PowerBIBridgeProtocol | None = None,
) -> Stage3PreviewArtifact:
    """Validate plan, compute real numbers via live DAX, render PNG previews, and write full Markdown blueprint."""
    binding_errors = validate_plan_bindings(plan, snapshot)
    layout_warnings = validate_layout_overlaps(plan)
    measure_evals, visual_data, dax_warnings = evaluate_plan_with_real_data(
        plan=plan, snapshot=snapshot, bridge=bridge
    )

    preview_images: list[dict[str, str]] = []
    for idx, page in enumerate(plan.pages, start=1):
        img_name = f"plan_v{plan.plan_version}_page{idx}_{page.id}.png"
        img_path = artifact_dir / img_name
        render_page_preview_png(
            page=page,
            theme=plan.theme,
            visual_data=visual_data,
            output_path=img_path,
            plan_version=plan.plan_version,
        )
        preview_images.append(
            {
                "page_id": page.id,
                "page_name": page.display_name,
                "image_path": str(img_path),
            }
        )

    md_path = artifact_dir / f"plan_v{plan.plan_version}_blueprint.md"
    md_path.write_text(
        _render_blueprint_markdown(
            plan=plan,
            preview_images=preview_images,
            measure_evals=measure_evals,
            layout_warnings=layout_warnings,
            dax_warnings=dax_warnings,
            binding_errors=binding_errors,
        ),
        encoding="utf-8",
    )

    return Stage3PreviewArtifact(
        plan_version=plan.plan_version,
        preview_images=preview_images,
        blueprint_markdown_path=str(md_path),
        measure_evaluations=measure_evals,
        layout_warnings=layout_warnings,
        dax_warnings=dax_warnings,
        binding_errors=binding_errors,
    )


def _render_blueprint_markdown(
    plan: DashboardPlan,
    preview_images: list[dict[str, str]],
    measure_evals: list[dict[str, Any]],
    layout_warnings: list[str],
    dax_warnings: list[str],
    binding_errors: list[str],
) -> str:
    lines: list[str] = [
        f"# {plan.title} — Blueprint (Plan v{plan.plan_version})",
        "",
        plan.executive_summary,
        "",
        "## 1. Visual Preview Images (Rendered with Real Data)",
        "",
    ]
    for img in preview_images:
        lines.append(f"- **{img['page_name']}**: `{img['image_path']}`")

    lines.extend(["", "## 2. Planned DAX Measures & Real Evaluated Values", ""])
    lines.append("| Measure | Table / Folder | Format | Real Value | Business Definition | Why Included |")
    lines.append("|---|---|---|---|---|---|")
    eval_by_name = {e["name"]: e for e in measure_evals}
    for m in plan.measures:
        ev = eval_by_name.get(m.name, {})
        val_str = ev.get("formatted_value", "—")
        lines.append(
            f"| `{m.name}` | `{m.table}` / {m.display_folder} | `{m.format_string}` | **{val_str}** | {m.business_definition} | {m.why_included} |"
        )

    lines.extend(["", "### Exact DAX Formulas", ""])
    for m in plan.measures:
        lines.append(f"```dax\n-- {m.name}: {m.business_definition}\n{m.name} =\n{m.dax_expression}\n```")

    if plan.calculated_tables:
        lines.extend(["", "## 3. Planned Calculated Tables", ""])
        for ct in plan.calculated_tables:
            lines.append(f"- **`{ct.name}`** — {ct.purpose}")
            lines.append(f"```dax\n{ct.dax_expression}\n```")

    if plan.relationships:
        lines.extend(["", "## 4. Planned Relationships", ""])
        for r in plan.relationships:
            lines.append(
                f"- `{r.from_table}[{r.from_column}]` → `{r.to_table}[{r.to_column}]` ({r.cross_filtering_behavior}) — {r.purpose}"
            )

    lines.extend(["", "## 5. Pages & Visuals Layout Specification", ""])
    for page in plan.pages:
        lines.append(f"### Page: {page.display_name} ({page.width}×{page.height})")
        lines.append(f"Purpose: {page.purpose}\n")
        lines.append("| Visual ID | Native Type | Title | Position (x, y, w, h) | Rationale |")
        lines.append("|---|---|---|---|---|")
        for v in page.visuals:
            p = v.position
            lines.append(
                f"| `{v.id}` | `{v.visual_type}` | {v.title} | ({p.x:.0f}, {p.y:.0f}, {p.width:.0f}×{p.height:.0f}) | {v.rationale} |"
            )
        lines.append("")

    if binding_errors or dax_warnings or layout_warnings:
        lines.extend(["## 6. Validation Checks", ""])
        for e in binding_errors:
            lines.append(f"- **BINDING ERROR**: {e}")
        for w in dax_warnings:
            lines.append(f"- **DAX WARNING**: {w}")
        for lw in layout_warnings:
            lines.append(f"- **LAYOUT WARNING**: {lw}")

    return "\n".join(lines) + "\n"
