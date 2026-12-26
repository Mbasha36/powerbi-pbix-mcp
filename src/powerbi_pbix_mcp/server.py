"""FastMCP Server implementing the 4-Stage Direct Power BI (.pbix) Workflow."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import Image, MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer, Image  # type: ignore

from powerbi_pbix_mcp.dax_safety import validate_dax_expression, validate_plan_bindings
from powerbi_pbix_mcp.desktop_bridge import (
    DesktopBridgeError,
    OfflinePBIXInspector,
    PowerBIBridgeProtocol,
    WindowsDesktopBridge,
)
from powerbi_pbix_mcp.models import (
    DashboardPlan,
    ExecutionReport,
    ModelSnapshot,
    NATIVE_VISUAL_TYPES,
    UserBusinessContext,
)
from powerbi_pbix_mcp.pbix_engine import (
    inspect_pbix_report,
    validate_layout_overlaps,
    write_dashboard_to_pbix,
)
from powerbi_pbix_mcp.preview_renderer import generate_stage3_preview_bundle
from powerbi_pbix_mcp.profiler import (
    build_stage1_discovery,
    run_deep_data_understanding,
)
from powerbi_pbix_mcp.state import SessionStore


def create_server(
    store: SessionStore | None = None,
    bridge: PowerBIBridgeProtocol | None = None,
) -> MCPServer:
    """Create and configure the 4-stage Power BI Direct PBIX MCP server."""
    session_store = store or SessionStore()
    pbi_bridge: PowerBIBridgeProtocol = bridge or WindowsDesktopBridge()

    mcp = MCPServer(
        name="powerbi-pbix-mcp",
        version="1.0.0",
        instructions=(
            "You are connected to powerbi-pbix-mcp — a strict 4-Stage Direct Power BI (.pbix) "
            "Modeling & Dashboard Builder. ALWAYS follow the 4 stages in order:\n"
            "Stage 1: Call `stage1_discover_and_ask`, present the clarifying questions to the user, "
            "wait for their answers, and save them with `stage1_submit_answers`.\n"
            "Stage 2: Call `stage2_deep_understand` to deeply profile every table/column and understand "
            "the exact business domain.\n"
            "Stage 3: Build a complete native Power BI `DashboardPlan`, call `stage3_plan_and_preview` "
            "to evaluate REAL numbers and generate PNG dashboard previews + DAX definitions, show them "
            "to the user, and wait for explicit approval via `stage3_approve_plan`.\n"
            "Stage 4: ONLY after explicit approval, call `stage4_apply_model` (live in Power BI Desktop) "
            "and `stage4_apply_report` (writes directly into the .pbix file after safe backup)."
        ),
    )

    # ======================================================================
    # Connection & Utility Tools
    # ======================================================================
    @mcp.tool()
    def discover_powerbi_desktop() -> dict[str, Any]:
        """Discover all currently open Power BI Desktop (.pbix) instances and their local Analysis Services ports."""
        instances = pbi_bridge.discover_instances()
        return {
            "count": len(instances),
            "instances": [i.model_dump() for i in instances],
            "hint": (
                "Pass `desktop_port` and your `.pbix` file path to `stage1_discover_and_ask`."
                if instances
                else "No open Power BI Desktop instance detected. Open your .pbix in Power BI Desktop on Windows, or pass a .pbix path for offline inspection."
            ),
        }

    @mcp.tool()
    def inspect_pbix_file(pbix_path: str) -> dict[str, Any]:
        """Inspect a .pbix file directly on disk (detects PBIR vs Legacy Report/Layout, existing pages, visuals, and SecurityBindings)."""
        summary = inspect_pbix_report(pbix_path)
        lock_info = pbi_bridge.check_file_lock(pbix_path)
        return {
            "report_summary": summary.model_dump(),
            "file_lock": lock_info,
        }

    @mcp.tool()
    def run_dax_query(dax_query: str, desktop_port: int | None = None, max_rows: int = 100) -> dict[str, Any]:
        """Execute a read-only DAX query (EVALUATE ...) against an open Power BI Desktop .pbix model."""
        return pbi_bridge.execute_dax(dax=dax_query, port=desktop_port, max_rows=max_rows)

    @mcp.tool()
    def list_workflow_sessions() -> dict[str, Any]:
        """List all persisted 4-stage Power BI workflow sessions and their current stages."""
        return {"sessions": session_store.list_sessions()}

    @mcp.tool()
    def get_workflow_session(session_id: str) -> dict[str, Any]:
        """Retrieve the full current state of a 4-stage Power BI workflow session."""
        return session_store.get(session_id).model_dump()

    # ======================================================================
    # STAGE 1: Initial Discovery & Clarifying Questions
    # ======================================================================
    @mcp.tool()
    def stage1_discover_and_ask(
        pbix_path: str,
        desktop_port: int | None = None,
    ) -> dict[str, Any]:
        """
        [STAGE 1 — Step 1] Connect directly to an open Power BI Desktop .pbix (or inspect .pbix offline),
        examine the schema for the first time, and generate targeted clarifying questions about business
        details that cannot be inferred from the raw data alone.
        """
        report_summary = None
        if Path(pbix_path).exists():
            report_summary = inspect_pbix_report(pbix_path)

        connection_mode = "live_desktop"
        snapshot: ModelSnapshot

        try:
            snapshot = pbi_bridge.inspect_model(port=desktop_port, pbix_path=pbix_path)
            if report_summary is not None:
                snapshot.report_summary = report_summary
        except DesktopBridgeError as live_err:
            if Path(pbix_path).exists() and OfflinePBIXInspector.is_available():
                connection_mode = "offline_pbix"
                snapshot = OfflinePBIXInspector.inspect_pbix_model(pbix_path)
                snapshot.report_summary = report_summary
            else:
                raise DesktopBridgeError(
                    f"{live_err} | Tip: Open '{pbix_path}' in Power BI Desktop on Windows, "
                    "or install optional offline inspector (`pip install pbixray`)."
                ) from live_err

        session = session_store.create_session(pbix_path=pbix_path, desktop_port=snapshot.port)
        discovery = build_stage1_discovery(snapshot=snapshot, connection_mode=connection_mode)
        session_store.record_stage1_discovery(session, snapshot, discovery)

        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "connection_mode": connection_mode,
            "desktop_port": snapshot.port,
            "discovery": discovery.model_dump(),
            "tables_overview": [
                {
                    "table": t.name,
                    "columns": [f"{c.name} ({c.data_type})" for c in t.columns if not c.is_hidden],
                    "existing_measures": [m.name for m in t.measures],
                }
                for t in snapshot.tables
                if not t.is_hidden
            ],
            "relationships": [r.model_dump() for r in snapshot.relationships],
            "next_action": (
                "Ask the user the clarifying questions in `discovery.questions`, then pass their "
                "answers to `stage1_submit_answers(session_id, ...)`."
            ),
        }

    @mcp.tool()
    def stage1_submit_answers(
        session_id: str,
        answers: dict[str, str],
        preferred_language: str = "ar",
        currency_symbol: str = "",
        fiscal_year_start_month: int = 1,
        target_audience: str = "",
        primary_goals: list[str] | None = None,
        additional_notes: str = "",
    ) -> dict[str, Any]:
        """
        [STAGE 1 — Step 2] Record the user's answers to Stage 1 clarifying questions so Stage 2
        can combine data profiling with exact business context.
        """
        session = session_store.get(session_id)
        lang = preferred_language if preferred_language in ("ar", "en", "bilingual") else "ar"
        ctx = UserBusinessContext(
            answers=answers,
            preferred_language=lang,  # type: ignore[arg-type]
            currency_symbol=currency_symbol,
            fiscal_year_start_month=fiscal_year_start_month,
            target_audience=target_audience,
            primary_goals=primary_goals or [],
            additional_notes=additional_notes,
        )
        session_store.record_stage1_answers(session, ctx)
        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "business_context": ctx.model_dump(),
            "next_action": f"Now call `stage2_deep_understand(session_id='{session.session_id}')`.",
        }

    # ======================================================================
    # STAGE 2: Deep Data Profiling & Complete Domain Understanding
    # ======================================================================
    @mcp.tool()
    def stage2_deep_understand(
        session_id: str,
        allow_skip_questions: bool = False,
        max_profiled_cols_per_table: int = 18,
    ) -> dict[str, Any]:
        """
        [STAGE 2] Deeply profile EVERY table and column using real DAX queries against the .pbix
        (row counts, distinct counts, null rates, min/max/sum/avg, top categories, star-schema health)
        and combine with Stage 1 answers to synthesize full business domain understanding.
        """
        session = session_store.get(session_id)
        session_store.require_ready_for_stage2(session, allow_skip_questions=allow_skip_questions)
        assert session.model_snapshot is not None

        understanding = run_deep_data_understanding(
            snapshot=session.model_snapshot,
            business_context=session.business_context,
            bridge=pbi_bridge if session.model_snapshot.port is not None else None,
            max_profiled_cols_per_table=max_profiled_cols_per_table,
        )
        session_store.record_stage2_understanding(session, understanding)

        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "understanding": understanding.model_dump(),
            "next_action": (
                "Summarize your complete understanding of the data for the user, then design a "
                "complete `DashboardPlan` (calculated tables, relationships, DAX measures with rationale, "
                "and native Power BI pages/visuals) and pass it to `stage3_plan_and_preview`."
            ),
        }

    # ======================================================================
    # STAGE 3: Planning, Real-Data Preview Images & Approval Gate
    # ======================================================================
    @mcp.tool()
    def stage3_plan_and_preview(
        session_id: str,
        plan: dict[str, Any],
    ) -> dict[str, Any]:
        """
        [STAGE 3 — Step 1] Validate a complete DashboardPlan (tables, relationships, DAX measures,
        native Power BI visuals & theme), compute REAL numbers non-destructively via live `DEFINE MEASURE`
        DAX queries, render high-resolution PNG mockup images of every dashboard page with real numbers,
        and generate a complete Blueprint Markdown specification for user review & approval.
        """
        session = session_store.get(session_id)
        session_store.require_ready_for_stage3(session)
        assert session.model_snapshot is not None

        parsed_plan = DashboardPlan.model_validate(plan)
        if session.stage3_plan is not None:
            parsed_plan.plan_version = session.stage3_plan.plan_version + 1

        art_dir = session_store.artifact_dir_for(session.session_id)
        preview = generate_stage3_preview_bundle(
            plan=parsed_plan,
            snapshot=session.model_snapshot,
            artifact_dir=art_dir,
            bridge=pbi_bridge if session.model_snapshot.port is not None else None,
        )
        session_store.record_stage3_plan(session, parsed_plan, preview)

        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "plan_version": parsed_plan.plan_version,
            "preview_images": preview.preview_images,
            "blueprint_markdown_path": preview.blueprint_markdown_path,
            "measure_evaluations": preview.measure_evaluations,
            "validation": {
                "binding_errors": preview.binding_errors,
                "dax_warnings": preview.dax_warnings,
                "layout_warnings": preview.layout_warnings,
                "ready_for_approval": len(preview.binding_errors) == 0,
            },
            "next_action": (
                "Call `stage3_get_preview_image(session_id, page_id)` for each page to show the "
                "rendered preview PNG images (with REAL numbers) directly in chat along with the "
                "complete Measure/DAX/Layout details. Wait for explicit user approval, then call "
                "`stage3_approve_plan(session_id, approved=True)`. If they request changes, update "
                "the plan and call `stage3_plan_and_preview` again."
            ),
        }

    @mcp.tool()
    def stage3_get_preview_image(
        session_id: str,
        page_id: str | None = None,
    ) -> Image:
        """
        [STAGE 3 — Visual Preview Image] Return the rendered real-data PNG dashboard preview image
        for a planned page directly as MCP ImageContent so the user can visually inspect it in chat.
        """
        session = session_store.get(session_id)
        if session.stage3_preview is None or not session.stage3_preview.preview_images:
            raise ValueError(
                "No Stage 3 preview images exist yet. Run `stage3_plan_and_preview` first."
            )
        target = None
        if page_id:
            for item in session.stage3_preview.preview_images:
                if item.get("page_id") == page_id:
                    target = item
                    break
        if target is None:
            target = session.stage3_preview.preview_images[0]
        img_path = Path(target["image_path"])
        if not img_path.exists():
            raise FileNotFoundError(f"Preview image missing on disk: {img_path}")
        return Image(path=str(img_path))

    @mcp.tool()
    def stage3_approve_plan(
        session_id: str,
        approved: bool,
        reviewer_notes: str = "",
    ) -> dict[str, Any]:
        """
        [STAGE 3 — Approval Gate] Explicitly approve (or reject for revision) the latest Stage 3 plan.
        Stage 4 execution is strictly locked until `approved=True` is recorded on the current plan version.
        """
        session = session_store.get(session_id)
        session_store.record_stage3_approval(
            session=session,
            approved=approved,
            reviewer_notes=reviewer_notes,
        )
        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "approval": session.approval.model_dump() if session.approval else None,
            "next_action": (
                f"Plan v{session.stage3_plan.plan_version if session.stage3_plan else 1} APPROVED! "
                f"Now run Stage 4:\n"
                f"1. `stage4_apply_model(session_id='{session.session_id}')` (creates Tables, Relationships & Measures live in Power BI Desktop)\n"
                f"2. Ask user to press Ctrl+S in Power BI Desktop & close the file\n"
                f"3. `stage4_apply_report(session_id='{session.session_id}')` (writes Theme, Pages & all Charts directly into the .pbix file)."
                if approved
                else "Plan was not approved. Adjust the blueprint based on user feedback and re-run `stage3_plan_and_preview`."
            ),
        }

    # ======================================================================
    # STAGE 4: Safe, Validated Execution Directly into .pbix
    # ======================================================================
    @mcp.tool()
    def stage4_apply_model(
        session_id: str,
        desktop_port: int | None = None,
    ) -> dict[str, Any]:
        """
        [STAGE 4 — Part A: Semantic Model] Requires explicit Stage 3 approval.
        Connects live to the open .pbix in Power BI Desktop via TOM, atomically creates all approved
        Calculated Tables, Calculated Columns, Relationships, and DAX Measures (with Display Folders,
        Format Strings & Descriptions), and immediately verifies every measure with a live DAX query.
        """
        session = session_store.get(session_id)
        session_store.require_approved_for_stage4(session)
        assert session.stage3_plan is not None
        assert session.model_snapshot is not None

        plan = session.stage3_plan
        port = desktop_port or session.desktop_port or session.model_snapshot.port
        if port is None:
            instances = pbi_bridge.discover_instances()
            if not instances:
                raise DesktopBridgeError(
                    "Open your .pbix file in Power BI Desktop first so Stage 4A can apply Calculated Tables, "
                    "Relationships, and DAX Measures directly into the live semantic model."
                )
            port = instances[0].port

        # Pre-flight static DAX checks
        pre_warnings: list[str] = []
        for m in plan.measures:
            pre_warnings.extend(validate_dax_expression(m.name, m.dax_expression))

        tom_res = pbi_bridge.apply_model_changes(plan=plan, port=port)

        # Post-apply live verification of every created measure
        verified: list[dict[str, Any]] = []
        errors: list[str] = []
        for m in plan.measures:
            try:
                q_res = pbi_bridge.execute_dax(
                    dax=f'EVALUATE ROW("val", [{m.name}])',
                    port=port,
                    max_rows=1,
                )
                raw_v = list(q_res["rows"][0].values())[0] if q_res.get("rows") else None
                verified.append({"measure": m.name, "status": "ok", "value": raw_v})
            except Exception as exc:
                verified.append({"measure": m.name, "status": "error", "error": str(exc)})
                errors.append(f"Measure [{m.name}] verification failed: {exc}")

        exec_report = session.stage4_execution or ExecutionReport(pbix_path=session.pbix_path)
        exec_report.tables_created = list(tom_res.get("tables_created") or [])
        exec_report.columns_created = list(tom_res.get("columns_created") or [])
        exec_report.relationships_created = list(tom_res.get("relationships_created") or [])
        exec_report.measures_created = list(tom_res.get("measures_created") or [])
        exec_report.measures_verified = verified
        exec_report.warnings = pre_warnings + list(tom_res.get("warnings") or [])
        exec_report.errors.extend(errors)
        exec_report.model_applied = True
        session_store.record_stage4_execution(session, exec_report)

        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "execution": exec_report.model_dump(),
            "next_action": (
                "Semantic Model applied and verified! Ask the user to press Ctrl+S in Power BI Desktop "
                "and close the window so the .pbix file is unlocked, then call "
                f"`stage4_apply_report(session_id='{session.session_id}')` to inject the full dashboard "
                "pages, theme, and charts directly into the .pbix file."
            ),
        }

    @mcp.tool()
    def stage4_apply_report(
        session_id: str,
        create_backup: bool = True,
        reopen_in_desktop: bool = False,
        force_if_model_not_applied: bool = False,
    ) -> dict[str, Any]:
        """
        [STAGE 4 — Part B: Direct .pbix Dashboard Injection] Requires explicit Stage 3 approval.
        Verifies the .pbix is not file-locked, creates a timestamped backup, detects PBIR vs Legacy
        Report/Layout inside the .pbix, writes the approved Custom Theme, Pages, and all Native Power BI
        Charts/Cards/Slicers directly into the .pbix, strips SecurityBindings, and validates integrity.
        """
        session = session_store.get(session_id)
        session_store.require_approved_for_stage4(session)
        assert session.stage3_plan is not None
        assert session.model_snapshot is not None

        plan = session.stage3_plan
        exec_report = session.stage4_execution or ExecutionReport(pbix_path=session.pbix_path)

        has_model_changes = bool(
            plan.calculated_tables or plan.calculated_columns or plan.relationships or plan.measures
        )
        if has_model_changes and not exec_report.model_applied and not force_if_model_not_applied:
            raise DesktopBridgeError(
                "Plan includes semantic model changes (Tables/Measures/Relationships) that have not been "
                "applied yet. Run `stage4_apply_model` first (and save+close the .pbix in Power BI Desktop), "
                "or pass `force_if_model_not_applied=True` only if those model objects already exist in the .pbix."
            )

        # Ensure file is not locked by an open Power BI Desktop process
        lock = pbi_bridge.check_file_lock(session.pbix_path)
        if lock.get("locked"):
            raise DesktopBridgeError(
                f"The file '{session.pbix_path}' is currently locked by Power BI Desktop. "
                "Please press Ctrl+S in Power BI Desktop, close the window, and re-run `stage4_apply_report`."
            )

        # Pre-flight binding & overlap checks
        binding_errors = validate_plan_bindings(plan, session.model_snapshot)
        if binding_errors:
            raise ValueError("Cannot write report with binding errors: " + "; ".join(binding_errors))
        layout_warnings = validate_layout_overlaps(plan)

        write_res = write_dashboard_to_pbix(
            pbix_path=session.pbix_path,
            plan=plan,
            create_backup=create_backup,
        )

        exec_report.backup_path = write_res["backup_path"]
        exec_report.report_format_written = write_res["report_format_written"]
        exec_report.pages_written = write_res["pages_written"]
        exec_report.visuals_written = write_res["visuals_written"]
        exec_report.warnings.extend(layout_warnings)
        exec_report.report_applied = True
        session_store.record_stage4_execution(session, exec_report)

        reopen_res = None
        if reopen_in_desktop:
            reopen_res = pbi_bridge.open_pbix(session.pbix_path)

        return {
            "session_id": session.session_id,
            "stage": session.stage.value,
            "execution": exec_report.model_dump(),
            "reopen_result": reopen_res,
            "summary": (
                f"Done! Written {exec_report.visuals_written} native visuals across "
                f"{len(exec_report.pages_written)} page(s) directly into '{session.pbix_path}' "
                f"(format: {exec_report.report_format_written}). Backup saved at: '{exec_report.backup_path}'."
            ),
        }

    # ======================================================================
    # MCP Prompts (Enforces the 4-Stage Experience Automatically)
    # ======================================================================
    @mcp.prompt()
    def powerbi_4stage_dashboard_builder(pbix_path: str) -> str:
        """Guided 4-stage workflow prompt for building complete Power BI dashboards directly inside a .pbix file."""
        return f"""You are a Senior Power BI Architect & BI Designer working directly on `{pbix_path}` using `powerbi-pbix-mcp`.

You MUST strictly follow these 4 stages in exact order — NEVER skip a stage and NEVER execute without explicit user approval:

### Stage 1 — Initial Discovery & Clarifying Questions (الفحص الأولي والأسئلة التوضيحية)
1. Call `discover_powerbi_desktop()` to locate the open `.pbix` Desktop port, then call `stage1_discover_and_ask(pbix_path="{pbix_path}", desktop_port=...)`.
2. Present a brief overview of what you saw in the file AND ask the user the tailored clarifying questions (business goal, audience, primary date column, currency/tax rules, status exclusions, targets/KPIs, language & theme).
3. STOP and wait for the user's answers. Once they reply, call `stage1_submit_answers(...)`.

### Stage 2 — Deep Data Understanding (الفهم العميق للداتا)
1. Call `stage2_deep_understand(session_id=...)` to run full live DAX profiling across every table & column (row counts, distinct values, null rates, min/max/avg, top categories, star-schema health).
2. Present a clear, thorough breakdown of:
   - What business domain & process this data represents
   - Fact vs Dimension grain, relationships, and data quality findings
   - Recommended modeling enhancements (e.g., `DimDate`, `_Measures` table, clean relationships)

### Stage 3 — Planning + Real-Data Visual Previews + Approval Gate (التخطيط والمعاينة والموافقة)
1. Design a clean, executive-grade `DashboardPlan` using ONLY native Power BI core visuals (`{', '.join(NATIVE_VISUAL_TYPES)}`) on a 1280×720 grid with zero overlapping boxes and safe DAX (`DIVIDE()`, explicit measures, clean format strings).
2. Call `stage3_plan_and_preview(session_id=..., plan=...)` — this evaluates REAL numbers via non-destructive `DEFINE MEASURE` DAX queries and generates high-resolution PNG mockup images of every planned page.
3. Show the user:
   - The preview PNG images with REAL numbers
   - Every planned Measure (exact DAX, format, real evaluated value, business meaning, and WHY it is included)
   - Every planned Calculated Table, Relationship, Page, and Chart rationale
4. STOP and ask for explicit approval (or changes). If the user requests tweaks, revise and re-run `stage3_plan_and_preview`.
5. Only once the user explicitly approves, call `stage3_approve_plan(session_id=..., approved=True)`.

### Stage 4 — Safe Direct Execution inside `.pbix` (التنفيذ الكامل داخل الـ PBIX)
1. Call `stage4_apply_model(session_id=...)` to create all Calculated Tables, Columns, Relationships, and DAX Measures live in Power BI Desktop and verify every measure returns clean results with zero errors.
2. Ask the user to press `Ctrl+S` in Power BI Desktop and close the window (so the `.pbix` file is saved & unlocked).
3. Call `stage4_apply_report(session_id=..., create_backup=True, reopen_in_desktop=True)` to automatically back up the `.pbix`, inject the custom Theme, Pages, and all Charts directly into the `.pbix`, strip `SecurityBindings`, verify archive integrity, and reopen the finished dashboard in Power BI Desktop!
"""

    # ======================================================================
    # MCP Resources
    # ======================================================================
    @mcp.resource("powerbi://sessions")
    def resource_sessions() -> str:
        return json.dumps(session_store.list_sessions(), ensure_ascii=False, indent=2)

    @mcp.resource("powerbi://session/{session_id}")
    def resource_session_detail(session_id: str) -> str:
        return session_store.get(session_id).model_dump_json(indent=2)

    @mcp.resource("powerbi://guide/native-visuals")
    def resource_native_visuals() -> str:
        return json.dumps(
            {
                "canvas_size": {"width": 1280, "height": 720},
                "supported_native_visual_types": list(NATIVE_VISUAL_TYPES),
                "recommended_grid": {
                    "header_banner": {"x": 16, "y": 12, "width": 1248, "height": 56},
                    "kpi_row_4_cards": [
                        {"x": 16 + i * 316, "y": 80, "width": 300, "height": 110}
                        for i in range(4)
                    ],
                    "main_charts_row": [
                        {"x": 16, "y": 204, "width": 616, "height": 244},
                        {"x": 648, "y": 204, "width": 616, "height": 244},
                    ],
                    "bottom_charts_row": [
                        {"x": 16, "y": 462, "width": 616, "height": 244},
                        {"x": 648, "y": 462, "width": 616, "height": 244},
                    ],
                },
                "best_practices": [
                    "Always use explicit DAX measures with DIVIDE() instead of implicit column sums.",
                    "Never overlap visuals on the 1280x720 canvas.",
                    "Use only native Power BI core visuals (no third-party AppSource visuals).",
                    "Keep 4-6 KPI cards max per page and 3-5 charts per page for executive clarity.",
                ],
            },
            ensure_ascii=False,
            indent=2,
        )

    return mcp


def main() -> None:
    """Run the MCP server over stdio (default) or Streamable HTTP (--http for ChatGPT Web tunnels)."""
    import argparse

    parser = argparse.ArgumentParser(description="Power BI Direct PBIX MCP Server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run over Streamable HTTP transport (e.g. for ChatGPT Web custom connector via HTTPS tunnel)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host for --http mode (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port for --http mode (default: 8765)")
    args, _ = parser.parse_known_args()

    server = create_server()
    if args.http:
        server.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        server.run(transport="stdio")
