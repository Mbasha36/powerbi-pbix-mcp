"""Native Power BI visual & theme builders for BOTH PBIR-inside-PBIX and Legacy Report/Layout."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from powerbi_pbix_mcp.models import (
    DashboardTheme,
    FieldBinding,
    PlannedPage,
    PlannedVisual,
)

# Default Microsoft public PBIR schema URLs (auto-overridden by versions read from target PBIX)
DEFAULT_PBIR_SCHEMAS: dict[str, str] = {
    "version": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/versionMetadata/1.0.0/schema.json",
    "report": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/report/2.0.0/schema.json",
    "pages": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.0.0/schema.json",
    "page": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.0.0/schema.json",
    "visual": "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.1.0/schema.json",
}

AGG_FUNCTION_CODES: dict[str, int] = {
    "Sum": 0,
    "Avg": 1,
    "CountNonNull": 2,
    "Min": 3,
    "Max": 4,
    "Count": 5,
}


def stable_hex_id(seed: str, length: int = 20) -> str:
    """Generate a deterministic Power BI-safe alphanumeric ID."""
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:length]


def _lit_str(text: str) -> dict[str, Any]:
    escaped = text.replace("'", "''")
    return {"expr": {"Literal": {"Value": f"'{escaped}'"}}}


def _lit_bool(val: bool) -> dict[str, Any]:
    return {"expr": {"Literal": {"Value": "true" if val else "false"}}}


def _lit_num(val: float | int, suffix: str = "D") -> dict[str, Any]:
    return {"expr": {"Literal": {"Value": f"{val}{suffix}"}}}


def _lit_color(hex_color: str) -> dict[str, Any]:
    return {"solid": {"color": _lit_str(hex_color)}}


# ---------------------------------------------------------------------------
# Custom Theme JSON Builder (Official Power BI Theme Schema)
# ---------------------------------------------------------------------------
def build_powerbi_theme_json(theme: DashboardTheme) -> dict[str, Any]:
    """Build a clean, valid Power BI custom report theme JSON."""
    return {
        "name": theme.name,
        "dataColors": theme.data_colors,
        "background": theme.background_color,
        "foreground": theme.text_primary,
        "tableAccent": theme.primary_color,
        "good": theme.accent_color,
        "neutral": theme.warning_color,
        "bad": theme.danger_color,
        "maximum": theme.primary_color,
        "center": theme.warning_color,
        "minimum": theme.danger_color,
        "textClasses": {
            "callout": {
                "fontSize": 24,
                "fontFace": theme.font_family,
                "color": theme.primary_color,
            },
            "title": {
                "fontSize": 13,
                "fontFace": theme.font_family,
                "color": theme.text_primary,
            },
            "header": {
                "fontSize": 11,
                "fontFace": theme.font_family,
                "color": theme.text_primary,
            },
            "label": {
                "fontSize": 10,
                "fontFace": theme.font_family,
                "color": theme.text_secondary,
            },
        },
        "visualStyles": {
            "page": {
                "*": {
                    "background": [
                        {
                            "color": _lit_color(theme.background_color),
                            "transparency": 0,
                        }
                    ],
                    "outspace": [
                        {
                            "color": _lit_color(theme.background_color),
                        }
                    ],
                }
            },
            "*": {
                "*": {
                    "background": [
                        {
                            "show": True,
                            "color": _lit_color(theme.card_background),
                            "transparency": 0,
                        }
                    ],
                    "border": [
                        {
                            "show": True,
                            "color": _lit_color(theme.border_color),
                            "radius": 8,
                        }
                    ],
                    "dropShadow": [{"show": False}],
                    "title": [
                        {
                            "show": True,
                            "fontColor": _lit_color(theme.text_primary),
                            "fontFamily": theme.font_family,
                            "fontSize": 12,
                            "bold": True,
                        }
                    ],
                }
            },
        },
    }


# ---------------------------------------------------------------------------
# Role Mapping & Field Serialization
# ---------------------------------------------------------------------------
def _visual_role_bindings(visual: PlannedVisual) -> dict[str, list[FieldBinding]]:
    """Map high-level PlannedVisual fields to exact native Power BI visual roles."""
    vt = visual.visual_type
    roles: dict[str, list[FieldBinding]] = {}

    if vt in ("card", "multiRowCard"):
        if visual.values:
            roles["Values"] = list(visual.values)
    elif vt == "slicer":
        target = visual.category or (visual.values[0] if visual.values else None)
        if target:
            roles["Values"] = [target]
    elif vt in ("tableEx",):
        cols = ([visual.category] if visual.category else []) + list(visual.values)
        if cols:
            roles["Values"] = cols
    elif vt == "pivotTable":
        if visual.rows:
            roles["Rows"] = list(visual.rows)
        elif visual.category:
            roles["Rows"] = [visual.category]
        if visual.columns:
            roles["Columns"] = list(visual.columns)
        elif visual.series:
            roles["Columns"] = [visual.series]
        if visual.values:
            roles["Values"] = list(visual.values)
    elif vt in ("lineClusteredColumnComboChart", "lineStackedColumnComboChart"):
        if visual.category:
            roles["Category"] = [visual.category]
        if visual.series:
            roles["Series"] = [visual.series]
        if visual.values:
            roles["ColumnY"] = list(visual.values)
        if visual.line_values:
            roles["LineY"] = list(visual.line_values)
    elif vt == "treemap":
        if visual.category:
            roles["Group"] = [visual.category]
        if visual.values:
            roles["Values"] = list(visual.values)
    elif vt in ("donutChart", "pieChart"):
        if visual.category:
            roles["Category"] = [visual.category]
        if visual.values:
            roles["Y"] = list(visual.values)
    elif vt in ("textbox", "shape"):
        pass
    else:
        # Bar, Column, Stacked, Line, Area charts
        if visual.category:
            roles["Category"] = [visual.category]
        if visual.series:
            roles["Series"] = [visual.series]
        if visual.values:
            roles["Y"] = list(visual.values)

    return roles


def _pbir_field_expr(binding: FieldBinding) -> dict[str, Any]:
    """Build a PBIR semanticQuery field object (Measure, Column, or Aggregation)."""
    entity_ref = {"SourceRef": {"Entity": binding.table}}
    if binding.field_type == "Measure":
        return {"Measure": {"Expression": entity_ref, "Property": binding.field}}

    col_obj = {"Column": {"Expression": entity_ref, "Property": binding.field}}
    if binding.aggregation != "None" and binding.aggregation in AGG_FUNCTION_CODES:
        return {
            "Aggregation": {
                "Expression": col_obj,
                "Function": AGG_FUNCTION_CODES[binding.aggregation],
            }
        }
    return col_obj


def _query_ref(binding: FieldBinding) -> str:
    base = f"{binding.table}.{binding.field}"
    if binding.field_type == "Column" and binding.aggregation != "None":
        return f"{binding.aggregation}({base})"
    return base


def _build_visual_objects(visual: PlannedVisual, theme: DashboardTheme) -> dict[str, Any]:
    """Build native Power BI `objects` dict (visual-specific formatting)."""
    objects: dict[str, Any] = {}
    vt = visual.visual_type

    if vt == "textbox":
        content = visual.text_content or visual.title
        objects["general"] = [
            {
                "properties": {
                    "paragraphs": [
                        {
                            "textRuns": [
                                {
                                    "value": content,
                                    "textStyle": {
                                        "fontFamily": theme.font_family,
                                        "fontSize": "18pt",
                                        "fontWeight": "bold",
                                        "color": visual.accent_color or theme.primary_color,
                                    },
                                }
                            ]
                        }
                    ]
                }
            }
        ]
        return objects

    if vt == "shape":
        objects["shape"] = [{"properties": {"tileShape": _lit_str("rectangle")}}]
        objects["fill"] = [
            {
                "properties": {
                    "show": _lit_bool(True),
                    "fillColor": _lit_color(visual.accent_color or theme.primary_color),
                }
            }
        ]
        return objects

    if vt == "slicer":
        objects["data"] = [{"properties": {"mode": _lit_str(visual.slicer_style)}}]
        objects["header"] = [
            {
                "properties": {
                    "show": _lit_bool(True),
                    "text": _lit_str(visual.title),
                    "fontColor": _lit_color(theme.text_primary),
                }
            }
        ]
        return objects

    if vt == "card":
        objects["labels"] = [
            {
                "properties": {
                    "color": _lit_color(visual.accent_color or theme.primary_color),
                    "fontSize": _lit_num(26, "D"),
                    "bold": _lit_bool(True),
                }
            }
        ]
        objects["categoryLabels"] = [
            {
                "properties": {
                    "show": _lit_bool(True),
                    "color": _lit_color(theme.text_secondary),
                    "fontSize": _lit_num(10, "D"),
                }
            }
        ]
        return objects

    if vt not in ("tableEx", "pivotTable", "multiRowCard") and visual.show_data_labels:
        objects["labels"] = [{"properties": {"show": _lit_bool(True)}}]

    return objects


def _build_vc_objects(visual: PlannedVisual, theme: DashboardTheme) -> dict[str, Any]:
    """Build visual container formatting (title, card background, rounded border)."""
    show_title = visual.visual_type not in ("textbox", "shape", "slicer")
    vc: dict[str, Any] = {
        "title": [
            {
                "properties": {
                    "show": _lit_bool(show_title),
                    "text": _lit_str(visual.title),
                    "fontColor": _lit_color(theme.text_primary),
                    "fontSize": _lit_num(12, "D"),
                    "bold": _lit_bool(True),
                }
            }
        ],
        "background": [
            {
                "properties": {
                    "show": _lit_bool(visual.visual_type != "shape"),
                    "color": _lit_color(theme.card_background),
                    "transparency": _lit_num(0, "D"),
                }
            }
        ],
        "border": [
            {
                "properties": {
                    "show": _lit_bool(visual.visual_type not in ("textbox", "shape")),
                    "color": _lit_color(theme.border_color),
                    "radius": _lit_num(8, "D"),
                }
            }
        ],
    }
    if visual.subtitle and show_title:
        vc["subTitle"] = [
            {
                "properties": {
                    "show": _lit_bool(True),
                    "text": _lit_str(visual.subtitle),
                    "fontColor": _lit_color(theme.text_secondary),
                    "fontSize": _lit_num(9, "D"),
                }
            }
        ]
    return vc


# ---------------------------------------------------------------------------
# 1. PBIR-inside-PBIX Builders (Power BI Desktop 2026 Default Format)
# ---------------------------------------------------------------------------
def build_pbir_page_json(
    page: PlannedPage,
    page_id: str,
    theme: DashboardTheme,
    schema_url: str | None = None,
) -> dict[str, Any]:
    return {
        "$schema": schema_url or DEFAULT_PBIR_SCHEMAS["page"],
        "name": page_id,
        "displayName": page.display_name,
        "displayOption": "FitToPage",
        "height": page.height,
        "width": page.width,
        "objects": {
            "background": [
                {
                    "properties": {
                        "color": _lit_color(page.background_color or theme.background_color),
                        "transparency": _lit_num(0, "D"),
                    }
                }
            ]
        },
    }


def build_pbir_visual_json(
    visual: PlannedVisual,
    visual_name: str,
    tab_order: int,
    theme: DashboardTheme,
    schema_url: str | None = None,
) -> dict[str, Any]:
    roles = _visual_role_bindings(visual)
    query_state: dict[str, Any] = {}
    for role_name, bindings in roles.items():
        projections = []
        for b in bindings:
            proj: dict[str, Any] = {
                "field": _pbir_field_expr(b),
                "queryRef": _query_ref(b),
                "nativeQueryRef": b.display_name or b.field,
            }
            if b.display_name:
                proj["displayName"] = b.display_name
            projections.append(proj)
        query_state[role_name] = {"projections": projections}

    visual_body: dict[str, Any] = {
        "visualType": visual.visual_type,
        "drillFilterOtherVisuals": True,
    }
    if query_state:
        visual_body["query"] = {"queryState": query_state}
    objects = _build_visual_objects(visual, theme)
    if objects:
        visual_body["objects"] = objects
    vc_objects = _build_vc_objects(visual, theme)
    if vc_objects:
        visual_body["visualContainerObjects"] = vc_objects

    return {
        "$schema": schema_url or DEFAULT_PBIR_SCHEMAS["visual"],
        "name": visual_name,
        "position": {
            "x": round(float(visual.position.x), 2),
            "y": round(float(visual.position.y), 2),
            "z": int(visual.position.z or (tab_order * 1000)),
            "height": round(float(visual.position.height), 2),
            "width": round(float(visual.position.width), 2),
            "tabOrder": int(tab_order * 1000),
        },
        "visual": visual_body,
    }


# ---------------------------------------------------------------------------
# 2. Legacy Report/Layout-inside-PBIX Builders (Pre-2026 PBIX Format)
# ---------------------------------------------------------------------------
def _make_alias(table: str, alias_map: dict[str, str]) -> str:
    if table in alias_map:
        return alias_map[table]
    base = re.sub(r"[^a-zA-Z]", "", table)[:2].lower() or "t"
    candidate = base
    idx = 1
    used = set(alias_map.values())
    while candidate in used:
        candidate = f"{base}{idx}"
        idx += 1
    alias_map[table] = candidate
    return candidate


def build_legacy_visual_container(
    visual: PlannedVisual,
    visual_name: str,
    tab_order: int,
    theme: DashboardTheme,
) -> dict[str, Any]:
    """Build an exact Power BI Legacy Report/Layout visualContainer dict."""
    roles = _visual_role_bindings(visual)
    alias_map: dict[str, str] = {}
    projections: dict[str, list[dict[str, Any]]] = {}
    selects: list[dict[str, Any]] = []
    seen_qrefs: set[str] = set()

    for role_name, bindings in roles.items():
        role_list = []
        for b in bindings:
            qref = _query_ref(b)
            proj_item: dict[str, Any] = {"queryRef": qref}
            if role_name in ("Category", "Rows", "Columns", "Group"):
                proj_item["active"] = True
            role_list.append(proj_item)

            if qref not in seen_qrefs:
                seen_qrefs.add(qref)
                alias = _make_alias(b.table, alias_map)
                src_ref = {"SourceRef": {"Source": alias}}
                if b.field_type == "Measure":
                    sel: dict[str, Any] = {
                        "Measure": {"Expression": src_ref, "Property": b.field},
                        "Name": qref,
                        "NativeReferenceName": b.display_name or b.field,
                    }
                else:
                    col_expr = {"Column": {"Expression": src_ref, "Property": b.field}}
                    if b.aggregation != "None" and b.aggregation in AGG_FUNCTION_CODES:
                        sel = {
                            "Aggregation": {
                                "Expression": col_expr,
                                "Function": AGG_FUNCTION_CODES[b.aggregation],
                            },
                            "Name": qref,
                            "NativeReferenceName": b.display_name or b.field,
                        }
                    else:
                        sel = {
                            "Column": {"Expression": src_ref, "Property": b.field},
                            "Name": qref,
                            "NativeReferenceName": b.display_name or b.field,
                        }
                selects.append(sel)
        projections[role_name] = role_list

    from_clause = [
        {"Name": alias, "Entity": tbl, "Type": 0}
        for tbl, alias in alias_map.items()
    ]

    single_visual: dict[str, Any] = {
        "visualType": visual.visual_type,
        "drillFilterOtherVisuals": True,
    }
    if projections:
        single_visual["projections"] = projections
    if selects:
        single_visual["prototypeQuery"] = {
            "Version": 2,
            "From": from_clause,
            "Select": selects,
        }
    objects = _build_visual_objects(visual, theme)
    if objects:
        single_visual["objects"] = objects
    vc_objects = _build_vc_objects(visual, theme)
    if vc_objects:
        single_visual["vcObjects"] = vc_objects

    x = round(float(visual.position.x), 2)
    y = round(float(visual.position.y), 2)
    z = int(visual.position.z or (tab_order * 1000))
    w = round(float(visual.position.width), 2)
    h = round(float(visual.position.height), 2)

    config_obj = {
        "name": visual_name,
        "layouts": [
            {
                "id": 0,
                "position": {
                    "x": x,
                    "y": y,
                    "z": z,
                    "width": w,
                    "height": h,
                    "tabOrder": tab_order * 1000,
                },
            }
        ],
        "singleVisual": single_visual,
    }

    return {
        "x": x,
        "y": y,
        "z": z,
        "width": w,
        "height": h,
        "tabOrder": tab_order * 1000,
        "config": json.dumps(config_obj, ensure_ascii=False, separators=(",", ":")),
        "filters": "[]",
    }


def build_legacy_section(
    page: PlannedPage,
    section_name: str,
    ordinal: int,
    theme: DashboardTheme,
) -> dict[str, Any]:
    """Build an exact Power BI Legacy Report/Layout section (page) dict."""
    containers = [
        build_legacy_visual_container(
            visual=v,
            visual_name=stable_hex_id(f"{section_name}:{v.id}:{idx}"),
            tab_order=idx,
            theme=theme,
        )
        for idx, v in enumerate(page.visuals)
    ]

    page_config = {
        "objects": {
            "background": [
                {
                    "properties": {
                        "color": _lit_color(page.background_color or theme.background_color),
                        "transparency": _lit_num(0, "D"),
                    }
                }
            ]
        }
    }

    return {
        "name": section_name,
        "displayName": page.display_name,
        "filters": "[]",
        "ordinal": ordinal,
        "visualContainers": containers,
        "config": json.dumps(page_config, ensure_ascii=False, separators=(",", ":")),
        "displayOption": 1,
        "width": page.width,
        "height": page.height,
    }
