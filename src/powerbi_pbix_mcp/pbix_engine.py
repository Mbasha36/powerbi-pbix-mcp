"""Direct .pbix archive inspector, validator, and atomic dashboard writer (PBIR + Legacy Layout)."""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from powerbi_pbix_mcp.models import (
    DashboardPlan,
    ExistingReportSummary,
    PlannedPage,
)
from powerbi_pbix_mcp.visual_builders import (
    DEFAULT_PBIR_SCHEMAS,
    build_legacy_section,
    build_pbir_page_json,
    build_pbir_visual_json,
    build_powerbi_theme_json,
    stable_hex_id,
)


class PBIXError(RuntimeError):
    """Raised when reading, validating, or writing a .pbix archive fails."""


def inspect_pbix_report(pbix_path: str | Path) -> ExistingReportSummary:
    """Inspect a .pbix ZIP archive to detect its internal report format and existing pages."""
    path = Path(pbix_path)
    if not path.exists():
        raise PBIXError(f"PBIX file not found: {path}")
    if not zipfile.is_zipfile(path):
        raise PBIXError(f"File is not a valid .pbix (ZIP) archive: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        has_sec = "SecurityBindings" in names

        # Check PBIR-inside-PBIX (Power BI Desktop 2026 default)
        if "Report/definition/report.json" in names or any(
            n.startswith("Report/definition/pages/") for n in names
        ):
            pages: list[dict[str, Any]] = []
            for n in sorted(names):
                if n.startswith("Report/definition/pages/") and n.endswith("/page.json"):
                    try:
                        p_obj = json.loads(zf.read(n).decode("utf-8-sig"))
                        page_folder = n.rsplit("/", 1)[0]
                        vis_prefix = f"{page_folder}/visuals/"
                        vis_count = sum(
                            1 for x in names if x.startswith(vis_prefix) and x.endswith("/visual.json")
                        )
                        pages.append(
                            {
                                "name": p_obj.get("name", ""),
                                "displayName": p_obj.get("displayName", ""),
                                "visual_count": vis_count,
                                "width": p_obj.get("width", 1280),
                                "height": p_obj.get("height", 720),
                            }
                        )
                    except Exception:
                        continue
            has_theme = False
            if "Report/definition/report.json" in names:
                try:
                    rep = json.loads(zf.read("Report/definition/report.json").decode("utf-8-sig"))
                    has_theme = bool((rep.get("themeCollection") or {}).get("customTheme"))
                except Exception:
                    pass
            return ExistingReportSummary(
                pbix_path=str(path),
                report_format="pbir",
                pages=pages,
                has_security_bindings=has_sec,
                has_custom_theme=has_theme,
            )

        # Check Legacy Report/Layout inside PBIX (UTF-16LE JSON)
        if "Report/Layout" in names:
            raw = zf.read("Report/Layout")
            layout = _decode_legacy_layout(raw)
            pages = []
            for sec in layout.get("sections", []):
                pages.append(
                    {
                        "name": sec.get("name", ""),
                        "displayName": sec.get("displayName", ""),
                        "visual_count": len(sec.get("visualContainers", [])),
                        "width": sec.get("width", 1280),
                        "height": sec.get("height", 720),
                    }
                )
            cfg = _safe_json_loads(layout.get("config", "{}"))
            has_theme = bool((cfg.get("themeCollection") or {}).get("customTheme"))
            return ExistingReportSummary(
                pbix_path=str(path),
                report_format="legacy_layout",
                pages=pages,
                has_security_bindings=has_sec,
                has_custom_theme=has_theme,
            )

        return ExistingReportSummary(
            pbix_path=str(path),
            report_format="empty",
            pages=[],
            has_security_bindings=has_sec,
            has_custom_theme=False,
        )


def _decode_legacy_layout(raw: bytes) -> dict[str, Any]:
    """Decode Power BI's Report/Layout JSON (typically UTF-16LE without BOM, occasionally UTF-8)."""
    for enc in ("utf-16-le", "utf-16", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc).lstrip("\ufeff")
            return json.loads(text)
        except Exception:
            continue
    raise PBIXError("Could not decode Report/Layout JSON inside the .pbix file.")


def _safe_json_loads(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def validate_layout_overlaps(plan: DashboardPlan) -> list[str]:
    """Check every page for out-of-bounds or overlapping visuals (ignoring background shapes)."""
    warnings: list[str] = []
    for page in plan.pages:
        boxes = []
        for v in page.visuals:
            p = v.position
            if p.x + p.width > page.width + 2 or p.y + p.height > page.height + 2:
                warnings.append(
                    f"[{page.display_name}/{v.id}] extends past canvas ({page.width}x{page.height}): "
                    f"x={p.x}, y={p.y}, w={p.width}, h={p.height}."
                )
            if v.visual_type != "shape":
                boxes.append((v.id, p.x, p.y, p.x + p.width, p.y + p.height))

        for i in range(len(boxes)):
            id1, x1a, y1a, x1b, y1b = boxes[i]
            for j in range(i + 1, len(boxes)):
                id2, x2a, y2a, x2b, y2b = boxes[j]
                ix = max(0.0, min(x1b, x2b) - max(x1a, x2a))
                iy = max(0.0, min(y1b, y2b) - max(y1a, y2a))
                if ix > 6 and iy > 6:
                    warnings.append(
                        f"[{page.display_name}] visuals '{id1}' and '{id2}' overlap by {ix:.0f}x{iy:.0f}px."
                    )
    return warnings


def _detect_existing_pbir_schemas(zf: zipfile.ZipFile) -> dict[str, str]:
    """Preserve exact $schema URLs already used by the target PBIX's Desktop version."""
    schemas = dict(DEFAULT_PBIR_SCHEMAS)
    names = set(zf.namelist())
    mapping = {
        "version": "Report/definition/version.json",
        "report": "Report/definition/report.json",
        "pages": "Report/definition/pages/pages.json",
    }
    for key, path in mapping.items():
        if path in names:
            try:
                doc = json.loads(zf.read(path).decode("utf-8-sig"))
                if "$schema" in doc:
                    schemas[key] = doc["$schema"]
            except Exception:
                pass
    for n in names:
        if n.startswith("Report/definition/pages/") and n.endswith("/page.json"):
            try:
                doc = json.loads(zf.read(n).decode("utf-8-sig"))
                if "$schema" in doc:
                    schemas["page"] = doc["$schema"]
                    break
            except Exception:
                pass
    for n in names:
        if n.startswith("Report/definition/pages/") and n.endswith("/visual.json"):
            try:
                doc = json.loads(zf.read(n).decode("utf-8-sig"))
                if "$schema" in doc:
                    schemas["visual"] = doc["$schema"]
                    break
            except Exception:
                pass
    return schemas


def write_dashboard_to_pbix(
    pbix_path: str | Path,
    plan: DashboardPlan,
    create_backup: bool = True,
) -> dict[str, Any]:
    """
    Directly write the approved Theme, Pages, and Native Visuals into an existing .pbix file.

    - Auto-detects PBIR-inside-PBIX (`Report/definition/`) vs Legacy (`Report/Layout`)
    - Always creates a timestamped backup before touching the original file
    - Preserves `DataModel`, `DataMashup`, `Metadata`, `Settings`, `Connections` byte-for-byte
    - Strips `SecurityBindings` so Power BI Desktop opens the modified .pbix cleanly
    - Verifies archive + JSON integrity before atomically swapping into place
    """
    target = Path(pbix_path).resolve()
    if not target.exists():
        raise PBIXError(f"Target PBIX file does not exist: {target}")
    if not zipfile.is_zipfile(target):
        raise PBIXError(f"Target file is not a valid PBIX archive: {target}")

    summary = inspect_pbix_report(target)
    backup_path = ""
    if create_backup:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = target.with_name(f"{target.stem}.backup_{ts}{target.suffix}")
        shutil.copy2(target, backup)
        backup_path = str(backup)

    theme_json = build_powerbi_theme_json(plan.theme)
    theme_filename = f"{stable_hex_id(plan.theme.name, 12)}_theme.json"
    theme_bytes = json.dumps(theme_json, ensure_ascii=False, indent=2).encode("utf-8")

    pages_written: list[str] = []
    visuals_written = 0

    with tempfile.NamedTemporaryFile(
        dir=str(target.parent), prefix=".pbix_write_", suffix=".pbix", delete=False
    ) as tmp_f:
        tmp_path = Path(tmp_f.name)

    try:
        with zipfile.ZipFile(target, "r") as zin:
            if summary.report_format == "pbir":
                report_fmt = "pbir"
                pages_written, visuals_written = _rewrite_pbir_pbix(
                    zin=zin,
                    tmp_path=tmp_path,
                    plan=plan,
                    theme_filename=theme_filename,
                    theme_bytes=theme_bytes,
                )
            elif summary.report_format == "legacy_layout":
                report_fmt = "legacy_layout"
                pages_written, visuals_written = _rewrite_legacy_pbix(
                    zin=zin,
                    tmp_path=tmp_path,
                    plan=plan,
                    theme_filename=theme_filename,
                    theme_bytes=theme_bytes,
                )
            else:
                # Fallback: if archive has no Report folder yet, emit Legacy Report/Layout
                report_fmt = "legacy_layout"
                pages_written, visuals_written = _rewrite_legacy_pbix(
                    zin=zin,
                    tmp_path=tmp_path,
                    plan=plan,
                    theme_filename=theme_filename,
                    theme_bytes=theme_bytes,
                )

        # Post-write integrity verification BEFORE overwriting original file
        _verify_written_pbix(tmp_path, report_fmt, expected_min_pages=len(plan.pages))

        # Atomic replace
        shutil.move(str(tmp_path), str(target))
        return {
            "pbix_path": str(target),
            "backup_path": backup_path,
            "report_format_written": report_fmt,
            "pages_written": pages_written,
            "visuals_written": visuals_written,
        }
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _rewrite_pbir_pbix(
    zin: zipfile.ZipFile,
    tmp_path: Path,
    plan: DashboardPlan,
    theme_filename: str,
    theme_bytes: bytes,
) -> tuple[list[str], int]:
    schemas = _detect_existing_pbir_schemas(zin)
    names = set(zin.namelist())

    # Read existing report.json and pages.json
    report_doc: dict[str, Any] = (
        json.loads(zin.read("Report/definition/report.json").decode("utf-8-sig"))
        if "Report/definition/report.json" in names
        else {"$schema": schemas["report"]}
    )
    pages_meta: dict[str, Any] = (
        json.loads(zin.read("Report/definition/pages/pages.json").decode("utf-8-sig"))
        if "Report/definition/pages/pages.json" in names
        else {"$schema": schemas["pages"], "pageOrder": []}
    )

    # Register custom theme in report.json
    theme_coll = dict(report_doc.get("themeCollection") or {})
    theme_coll["customTheme"] = {
        "name": theme_filename,
        "reportVersionAtImport": report_doc.get("themeCollection", {})
        .get("baseTheme", {})
        .get("reportVersionAtImport", {"visual": "2.1.0", "report": "2.0.0", "page": "2.0.0"}),
        "type": "RegisteredResources",
    }
    report_doc["themeCollection"] = theme_coll

    res_pkgs = list(report_doc.get("resourcePackages") or [])
    reg_pkg = next((p for p in res_pkgs if p.get("type") == "RegisteredResources"), None)
    if reg_pkg is None:
        reg_pkg = {"name": "RegisteredResources", "type": "RegisteredResources", "items": []}
        res_pkgs.append(reg_pkg)
    items = [it for it in reg_pkg.get("items", []) if it.get("type") != "CustomTheme"]
    items.append({"name": theme_filename, "path": theme_filename, "type": "CustomTheme"})
    reg_pkg["items"] = items
    report_doc["resourcePackages"] = res_pkgs

    # Build new PBIR pages & visuals
    existing_order: list[str] = (
        [] if plan.replace_existing_pages else list(pages_meta.get("pageOrder") or [])
    )
    new_files: dict[str, bytes] = {}
    pages_written: list[str] = []
    visuals_written = 0
    first_new_page_id: str | None = None

    for idx, page in enumerate(plan.pages):
        page_id = f"ReportSection{stable_hex_id(f'{page.id}:{page.display_name}:{idx}', 16)}"
        if first_new_page_id is None:
            first_new_page_id = page_id
        if page_id not in existing_order:
            existing_order.append(page_id)

        page_doc = build_pbir_page_json(
            page=page,
            page_id=page_id,
            theme=plan.theme,
            schema_url=schemas["page"],
        )
        new_files[f"Report/definition/pages/{page_id}/page.json"] = json.dumps(
            page_doc, ensure_ascii=False, indent=2
        ).encode("utf-8")

        for v_idx, visual in enumerate(page.visuals):
            vis_id = stable_hex_id(f"{page_id}:{visual.id}:{v_idx}")
            vis_doc = build_pbir_visual_json(
                visual=visual,
                visual_name=vis_id,
                tab_order=v_idx,
                theme=plan.theme,
                schema_url=schemas["visual"],
            )
            new_files[f"Report/definition/pages/{page_id}/visuals/{vis_id}/visual.json"] = (
                json.dumps(vis_doc, ensure_ascii=False, indent=2).encode("utf-8")
            )
            visuals_written += 1
        pages_written.append(page.display_name)

    pages_meta["pageOrder"] = existing_order
    if first_new_page_id:
        pages_meta["activePageName"] = first_new_page_id

    new_files["Report/definition/report.json"] = json.dumps(
        report_doc, ensure_ascii=False, indent=2
    ).encode("utf-8")
    new_files["Report/definition/pages/pages.json"] = json.dumps(
        pages_meta, ensure_ascii=False, indent=2
    ).encode("utf-8")
    new_files[f"Report/StaticResources/RegisteredResources/{theme_filename}"] = theme_bytes

    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            fname = info.filename
            # Strip SecurityBindings so Desktop accepts the modified .pbix cleanly
            if fname == "SecurityBindings":
                continue
            if fname in new_files:
                continue
            if plan.replace_existing_pages and fname.startswith("Report/definition/pages/"):
                continue
            zout.writestr(info, zin.read(fname))

        for fname, content in new_files.items():
            zout.writestr(fname, content)

    return pages_written, visuals_written


def _rewrite_legacy_pbix(
    zin: zipfile.ZipFile,
    tmp_path: Path,
    plan: DashboardPlan,
    theme_filename: str,
    theme_bytes: bytes,
) -> tuple[list[str], int]:
    names = set(zin.namelist())
    if "Report/Layout" in names:
        layout = _decode_legacy_layout(zin.read("Report/Layout"))
    else:
        layout = {
            "id": 0,
            "resourcePackages": [],
            "sections": [],
            "config": "{}",
            "layoutOptimization": 0,
        }

    # Register custom theme in Report/Layout config & resourcePackages
    cfg = _safe_json_loads(layout.get("config", "{}"))
    theme_coll = dict(cfg.get("themeCollection") or {})
    theme_coll["customTheme"] = {
        "name": theme_filename,
        "version": "5.59",
        "type": 2,
    }
    cfg["themeCollection"] = theme_coll

    res_pkgs = list(layout.get("resourcePackages") or [])
    reg_pkg = next(
        (
            p
            for p in res_pkgs
            if (p.get("resourcePackage") or {}).get("name") == "RegisteredResources"
        ),
        None,
    )
    if reg_pkg is None:
        reg_pkg = {
            "resourcePackage": {
                "disabled": False,
                "items": [],
                "name": "RegisteredResources",
                "type": 1,
            }
        }
        res_pkgs.append(reg_pkg)
    items = [
        it
        for it in reg_pkg["resourcePackage"].get("items", [])
        if it.get("type") != 201
    ]
    items.append({"name": theme_filename, "path": theme_filename, "type": 201})
    reg_pkg["resourcePackage"]["items"] = items
    layout["resourcePackages"] = res_pkgs

    sections: list[dict[str, Any]] = (
        [] if plan.replace_existing_pages else list(layout.get("sections") or [])
    )
    base_ordinal = len(sections)
    pages_written: list[str] = []
    visuals_written = 0

    for idx, page in enumerate(plan.pages):
        sec_name = f"ReportSection{stable_hex_id(f'{page.id}:{page.display_name}:{idx}', 16)}"
        section = build_legacy_section(
            page=page,
            section_name=sec_name,
            ordinal=base_ordinal + idx,
            theme=plan.theme,
        )
        sections.append(section)
        pages_written.append(page.display_name)
        visuals_written += len(page.visuals)

    cfg["activeSectionIndex"] = base_ordinal
    layout["config"] = json.dumps(cfg, ensure_ascii=False, separators=(",", ":"))
    layout["sections"] = sections

    # Legacy Report/Layout MUST be UTF-16LE without BOM
    layout_bytes = json.dumps(layout, ensure_ascii=False, separators=(",", ":")).encode("utf-16-le")
    theme_zip_path = f"Report/StaticResources/RegisteredResources/{theme_filename}"

    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            fname = info.filename
            if fname in ("SecurityBindings", "Report/Layout", theme_zip_path):
                continue
            zout.writestr(info, zin.read(fname))

        zout.writestr("Report/Layout", layout_bytes)
        zout.writestr(theme_zip_path, theme_bytes)

    return pages_written, visuals_written


def _verify_written_pbix(
    pbix_path: Path,
    expected_format: str,
    expected_min_pages: int,
) -> None:
    """Verify the written PBIX archive is valid, readable, and has no SecurityBindings."""
    if not zipfile.is_zipfile(pbix_path):
        raise PBIXError("Post-write check failed: output is not a valid ZIP archive.")
    summary = inspect_pbix_report(pbix_path)
    if summary.has_security_bindings:
        raise PBIXError("Post-write check failed: SecurityBindings was not stripped.")
    if summary.report_format != expected_format:
        raise PBIXError(
            f"Post-write check failed: expected format {expected_format}, got {summary.report_format}."
        )
    if len(summary.pages) < expected_min_pages:
        raise PBIXError(
            f"Post-write check failed: expected at least {expected_min_pages} pages, found {len(summary.pages)}."
        )
