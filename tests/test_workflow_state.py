"""Tests for strict 4-stage workflow gating & approval lock."""

from __future__ import annotations

import pytest

from powerbi_pbix_mcp.models import (
    DashboardPlan,
    ModelSnapshot,
    Stage1DiscoveryResult,
    Stage2Understanding,
    Stage3PreviewArtifact,
    UserBusinessContext,
    WorkflowStage,
)
from powerbi_pbix_mcp.state import SessionStore, WorkflowGateError


def test_stage_gating_and_approval_lock(tmp_path, sample_plan_dict):
    store = SessionStore(state_dir=tmp_path)
    session = store.create_session(pbix_path="/tmp/demo.pbix", desktop_port=54321)

    # Cannot jump to Stage 2 before Stage 1
    with pytest.raises(WorkflowGateError):
        store.require_ready_for_stage2(session)

    # Complete Stage 1 discovery
    snap = ModelSnapshot(pbix_path="/tmp/demo.pbix", port=54321)
    disc = Stage1DiscoveryResult(
        pbix_path="/tmp/demo.pbix",
        table_count=2,
        total_columns=10,
        existing_measures_count=1,
        relationship_count=1,
        existing_pages_count=1,
        quick_summary="ok",
    )
    store.record_stage1_discovery(session, snap, disc)
    assert session.stage == WorkflowStage.STAGE1_DISCOVERED

    # Still blocked from Stage 2 until answers submitted (unless explicitly skipped)
    with pytest.raises(WorkflowGateError):
        store.require_ready_for_stage2(session, allow_skip_questions=False)

    store.record_stage1_answers(session, UserBusinessContext(answers={"q1": "Executive"}))
    assert session.stage == WorkflowStage.STAGE1_ANSWERED
    store.require_ready_for_stage2(session)

    # Blocked from Stage 3 before Stage 2
    with pytest.raises(WorkflowGateError):
        store.require_ready_for_stage3(session)

    store.record_stage2_understanding(
        session,
        Stage2Understanding(
            inferred_domain="Sales",
            business_narrative="Sales model",
            date_spine_status="Needs Date table",
            star_schema_assessment="1 fact, 1 dim",
        ),
    )
    assert session.stage == WorkflowStage.STAGE2_UNDERSTOOD

    # Record Stage 3 plan & preview
    plan = DashboardPlan.model_validate(sample_plan_dict)
    prev = Stage3PreviewArtifact(plan_version=1)
    store.record_stage3_plan(session, plan, prev)
    assert session.stage == WorkflowStage.STAGE3_PLANNED

    # Stage 4 strictly blocked before explicit approval
    with pytest.raises(WorkflowGateError, match="EXECUTION BLOCKED"):
        store.require_approved_for_stage4(session)

    # Approve Plan v1 -> Stage 4 unlocked!
    store.record_stage3_approval(session, approved=True, reviewer_notes="Looks great!")
    assert session.stage == WorkflowStage.STAGE3_APPROVED
    store.require_approved_for_stage4(session)

    # Revising plan (v2) MUST invalidate v1 approval and re-lock Stage 4!
    plan_v2 = DashboardPlan.model_validate(sample_plan_dict)
    store.record_stage3_plan(session, plan_v2, Stage3PreviewArtifact(plan_version=2))
    assert session.stage3_plan.plan_version == 2
    assert session.approval is None
    with pytest.raises(WorkflowGateError, match="EXECUTION BLOCKED"):
        store.require_approved_for_stage4(session)
