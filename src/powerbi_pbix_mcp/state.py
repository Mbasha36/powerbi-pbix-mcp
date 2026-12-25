"""Persistent 4-stage workflow state machine with strict stage & approval gating."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from powerbi_pbix_mcp.models import (
    ApprovalRecord,
    DashboardPlan,
    ExecutionReport,
    ModelSnapshot,
    Stage1DiscoveryResult,
    Stage2Understanding,
    Stage3PreviewArtifact,
    UserBusinessContext,
    WorkflowSession,
    WorkflowStage,
)


try:
    from mcp.server.mcpserver.exceptions import ToolError as _BaseToolError
except ImportError:  # pragma: no cover
    _BaseToolError = RuntimeError  # type: ignore


class WorkflowGateError(_BaseToolError):
    """Raised when a tool is invoked out of order or without required user approval."""


class SessionStore:
    """Manages persisted 4-stage workflow sessions on disk."""

    def __init__(self, state_dir: str | Path | None = None) -> None:
        base = (
            Path(state_dir)
            if state_dir is not None
            else Path(os.environ.get("PBI_MCP_STATE_DIR", Path.home() / ".powerbi_pbix_mcp"))
        )
        self.state_dir = base
        self.sessions_dir = self.state_dir / "sessions"
        self.artifacts_dir = self.state_dir / "artifacts"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def _session_file(self, session_id: str) -> Path:
        safe_id = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
        if not safe_id:
            raise ValueError(f"Invalid session_id: {session_id!r}")
        return self.sessions_dir / f"{safe_id}.json"

    def artifact_dir_for(self, session_id: str) -> Path:
        safe_id = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
        d = self.artifacts_dir / safe_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def create_session(self, pbix_path: str, desktop_port: int | None = None) -> WorkflowSession:
        session_id = f"pbi_{uuid.uuid4().hex[:10]}"
        session = WorkflowSession(
            session_id=session_id,
            pbix_path=pbix_path,
            desktop_port=desktop_port,
        )
        self.save(session)
        return session

    def save(self, session: WorkflowSession) -> WorkflowSession:
        session.updated_at = datetime.now(timezone.utc).isoformat()
        target = self._session_file(session.session_id)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(session.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(target)
        return session

    def get(self, session_id: str) -> WorkflowSession:
        target = self._session_file(session_id)
        if not target.exists():
            raise KeyError(
                f"Session '{session_id}' not found. Run Stage 1 (`stage1_discover_and_ask`) first."
            )
        return WorkflowSession.model_validate_json(target.read_text(encoding="utf-8"))

    def list_sessions(self) -> list[dict[str, str | int | None]]:
        items: list[dict[str, str | int | None]] = []
        for path in sorted(
            self.sessions_dir.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                items.append(
                    {
                        "session_id": data.get("session_id"),
                        "pbix_path": data.get("pbix_path"),
                        "stage": data.get("stage"),
                        "desktop_port": data.get("desktop_port"),
                        "updated_at": data.get("updated_at"),
                    }
                )
            except Exception:
                continue
        return items

    # ------------------------------------------------------------------
    # Stage Transition Helpers (Enforced Gatekeeping)
    # ------------------------------------------------------------------
    def record_stage1_discovery(
        self,
        session: WorkflowSession,
        snapshot: ModelSnapshot,
        discovery: Stage1DiscoveryResult,
    ) -> WorkflowSession:
        session.model_snapshot = snapshot
        session.stage1_discovery = discovery
        session.stage = WorkflowStage.STAGE1_DISCOVERED
        return self.save(session)

    def record_stage1_answers(
        self,
        session: WorkflowSession,
        context: UserBusinessContext,
    ) -> WorkflowSession:
        if session.stage == WorkflowStage.INIT:
            raise WorkflowGateError(
                "Stage 1 discovery must be run before submitting answers."
            )
        session.business_context = context
        session.stage = WorkflowStage.STAGE1_ANSWERED
        return self.save(session)

    def require_ready_for_stage2(self, session: WorkflowSession, allow_skip_questions: bool = False) -> None:
        if session.model_snapshot is None:
            raise WorkflowGateError(
                "Stage 1 (`stage1_discover_and_ask`) must be completed before Stage 2."
            )
        if session.business_context is None and not allow_skip_questions:
            raise WorkflowGateError(
                "Stage 1 clarifying questions have not been answered yet. "
                "Ask the user the generated Stage 1 questions and call `stage1_submit_answers` "
                "(or pass `allow_skip_questions=True` only if the user explicitly chose to skip)."
            )

    def record_stage2_understanding(
        self,
        session: WorkflowSession,
        understanding: Stage2Understanding,
    ) -> WorkflowSession:
        session.stage2_understanding = understanding
        session.stage = WorkflowStage.STAGE2_UNDERSTOOD
        # Any change to understanding invalidates prior approvals
        session.approval = None
        return self.save(session)

    def require_ready_for_stage3(self, session: WorkflowSession) -> None:
        if session.stage2_understanding is None:
            raise WorkflowGateError(
                "Stage 2 (`stage2_deep_understand`) must be completed before Stage 3 planning."
            )

    def record_stage3_plan(
        self,
        session: WorkflowSession,
        plan: DashboardPlan,
        preview: Stage3PreviewArtifact,
    ) -> WorkflowSession:
        if session.stage3_plan is not None:
            plan.plan_version = session.stage3_plan.plan_version + 1
            preview.plan_version = plan.plan_version
        session.stage3_plan = plan
        session.stage3_preview = preview
        # New or revised plan ALWAYS requires fresh user approval
        session.approval = None
        session.stage = WorkflowStage.STAGE3_PLANNED
        return self.save(session)

    def record_stage3_approval(
        self,
        session: WorkflowSession,
        approved: bool,
        reviewer_notes: str = "",
    ) -> WorkflowSession:
        if session.stage3_plan is None or session.stage3_preview is None:
            raise WorkflowGateError(
                "No Stage 3 plan & preview exists yet. Run `stage3_plan_and_preview` first."
            )
        if approved and session.stage3_preview.binding_errors:
            raise WorkflowGateError(
                "Cannot approve a plan that still has unresolved binding errors: "
                + "; ".join(session.stage3_preview.binding_errors)
            )
        session.approval = ApprovalRecord(
            approved=approved,
            plan_version=session.stage3_plan.plan_version,
            reviewer_notes=reviewer_notes,
        )
        session.stage = (
            WorkflowStage.STAGE3_APPROVED if approved else WorkflowStage.STAGE3_PLANNED
        )
        return self.save(session)

    def require_approved_for_stage4(self, session: WorkflowSession) -> None:
        if session.stage3_plan is None:
            raise WorkflowGateError("Stage 3 plan does not exist. Complete Stages 1–3 first.")
        if (
            session.approval is None
            or not session.approval.approved
            or session.approval.plan_version != session.stage3_plan.plan_version
        ):
            raise WorkflowGateError(
                "EXECUTION BLOCKED: Stage 4 cannot run until the user reviews the Stage 3 "
                "real-data preview images & measure definitions and explicitly approves the "
                "latest plan version via `stage3_approve_plan(session_id, approved=True)`."
            )

    def record_stage4_execution(
        self,
        session: WorkflowSession,
        report: ExecutionReport,
    ) -> WorkflowSession:
        session.stage4_execution = report
        if report.model_applied and report.report_applied and not report.errors:
            session.stage = WorkflowStage.STAGE4_COMPLETED
        elif report.model_applied:
            session.stage = WorkflowStage.STAGE4_MODEL_APPLIED
        return self.save(session)
