---
name: powerbi-4stage-pbix-builder
description: Strictly orchestrates the 4-stage Power BI (.pbix) MCP workflow — (1) Discover & Clarify, (2) Deep Data Understanding, (3) Plan + Real-Data Visual Previews + Approval Gate, (4) Safe Direct PBIX Execution (Measures, Tables, Relationships & Full Native Dashboards).
---

# Power BI Direct `.pbix` 4-Stage Dashboard Builder Skill

Use this workflow whenever the user wants to analyze a `.pbix` file and build Measures, Calculated Tables, Relationships, or full Dashboards directly inside `.pbix` via `powerbi-pbix-mcp`.

## Hard Rules
1. **Never skip stages** — execute Stage 1 → Stage 2 → Stage 3 → Explicit User Approval → Stage 4 in strict order.
2. **Never execute Stage 4** without showing the user the Stage 3 real-data preview PNG images AND full Measure/DAX/Layout details and receiving explicit approval.
3. **Native Power BI visuals only** — never use AppSource custom visuals, R/Python visuals, or fragile hacks.
4. **Safe DAX only** — always use `DIVIDE()`, explicit measures, clean format strings, and verify zero binding errors and zero layout overlaps.

## Stage-by-Stage Procedure

### Stage 1: Initial Discovery & Clarifying Questions
1. Call `discover_powerbi_desktop()` to detect the open `.pbix` port.
2. Call `stage1_discover_and_ask(pbix_path=..., desktop_port=...)`.
3. Present a concise schema overview and ask the generated clarifying questions (business goal, audience, primary date column, currency/VAT rules, status exclusions, KPI targets, language/theme).
4. **STOP** and wait for user answers, then call `stage1_submit_answers(...)`.

### Stage 2: Deep Data Understanding
1. Call `stage2_deep_understand(session_id=...)`.
2. Summarize the inferred business domain, table grain (fact vs dimension), data quality findings, date spine status, and modeling recommendations.

### Stage 3: Planning, Real-Data Visual Previews & Approval Gate
1. Design a complete `DashboardPlan` on a clean 1280×720 grid (no overlapping visuals, 4–6 KPI cards max per page, 3–5 charts per page).
2. Call `stage3_plan_and_preview(session_id=..., plan=...)`.
3. Call `stage3_get_preview_image(session_id=..., page_id=...)` for each page so the user sees the **actual preview PNG rendered with REAL numbers**.
4. Present the complete Measure catalog (exact DAX, format string, real evaluated value, business definition, why included), Calculated Tables, Relationships, and Page/Chart layout.
5. **STOP** and ask the user for approval or revisions.
   - If revisions are requested: update the plan and re-run `stage3_plan_and_preview`.
   - Once explicitly approved: call `stage3_approve_plan(session_id=..., approved=True)`.

### Stage 4: Direct Execution inside `.pbix`
1. Call `stage4_apply_model(session_id=...)` to create all Tables, Columns, Relationships, and Measures live in Power BI Desktop via TOM and verify every measure with ADOMD DAX.
2. Instruct the user to press `Ctrl+S` in Power BI Desktop and close the `.pbix` window so the file is saved and unlocked.
3. Call `stage4_apply_report(session_id=..., create_backup=True, reopen_in_desktop=True)` to back up the `.pbix`, inject the custom Theme, Pages, and all Native Visuals directly into the `.pbix`, strip `SecurityBindings`, verify integrity, and reopen it in Power BI Desktop!
