"""Bridge layer connecting Python MCP tools to live Power BI Desktop (TOM/ADOMD) or offline .pbix."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Protocol

from powerbi_pbix_mcp.models import (
    ColumnInfo,
    DashboardPlan,
    DesktopInstance,
    MeasureInfo,
    ModelSnapshot,
    RelationshipInfo,
    TableInfo,
)


try:
    from mcp.server.mcpserver.exceptions import ToolError as _BaseToolError
except ImportError:  # pragma: no cover
    _BaseToolError = RuntimeError  # type: ignore


class DesktopBridgeError(_BaseToolError):
    """Raised when live Power BI Desktop communication fails."""


class PowerBIBridgeProtocol(Protocol):
    def discover_instances(self) -> list[DesktopInstance]: ...
    def inspect_model(self, port: int | None = None, pbix_path: str | None = None) -> ModelSnapshot: ...
    def execute_dax(self, dax: str, port: int | None = None, max_rows: int = 500) -> dict[str, Any]: ...
    def apply_model_changes(self, plan: DashboardPlan, port: int) -> dict[str, Any]: ...
    def check_file_lock(self, pbix_path: str) -> dict[str, Any]: ...
    def open_pbix(self, pbix_path: str) -> dict[str, Any]: ...


def _default_ps_script_path() -> Path:
    env_override = os.environ.get("PBI_MCP_BRIDGE_SCRIPT")
    if env_override and Path(env_override).exists():
        return Path(env_override)
    # Locate scripts/pbi_tom_bridge.ps1 relative to repository or unpacked bundle root
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "scripts" / "pbi_tom_bridge.ps1",
        here.parents[1] / "scripts" / "pbi_tom_bridge.ps1",
        Path.cwd() / "scripts" / "pbi_tom_bridge.ps1",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


class WindowsDesktopBridge:
    """Invokes the Windows PowerShell TOM/ADOMD bridge via UTF-8 JSON payloads."""

    def __init__(self, script_path: Path | None = None, timeout_sec: int = 120) -> None:
        self.script_path = script_path or _default_ps_script_path()
        self.timeout_sec = timeout_sec

    @property
    def is_windows(self) -> bool:
        return platform.system().lower() == "windows"

    def _run_bridge(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_windows:
            raise DesktopBridgeError(
                "Live Power BI Desktop TOM/ADOMD connection requires Windows with Power BI Desktop running."
            )
        if not self.script_path.exists():
            raise DesktopBridgeError(f"PowerShell bridge script not found: {self.script_path}")

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", encoding="utf-8", delete=False
        ) as tmp:
            json.dump(payload, tmp, ensure_ascii=False)
            tmp_path = tmp.name

        try:
            cmd = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.script_path),
                "-PayloadPath",
                tmp_path,
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_sec,
            )
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            if not stdout:
                raise DesktopBridgeError(
                    f"PowerShell bridge returned empty output (exit {proc.returncode}). stderr: {stderr}"
                )
            # Parse the last JSON line in case PowerShell emitted informational notices
            last_line = stdout.splitlines()[-1]
            data = json.loads(last_line)
            if not data.get("ok", False):
                raise DesktopBridgeError(data.get("error", "Unknown TOM/ADOMD bridge error"))
            return data
        except subprocess.TimeoutExpired as exc:
            raise DesktopBridgeError(
                f"Power BI Desktop bridge timed out after {self.timeout_sec}s."
            ) from exc
        except json.JSONDecodeError as exc:
            raise DesktopBridgeError(f"Invalid JSON returned by PowerShell bridge: {exc}") from exc
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def discover_instances(self) -> list[DesktopInstance]:
        if not self.is_windows:
            return []
        res = self._run_bridge({"action": "discover"})
        raw = res.get("instances") or []
        if isinstance(raw, dict):
            raw = [raw]
        return [DesktopInstance.model_validate(item) for item in raw]

    def inspect_model(self, port: int | None = None, pbix_path: str | None = None) -> ModelSnapshot:
        if port is None:
            instances = self.discover_instances()
            if not instances:
                raise DesktopBridgeError(
                    "No open Power BI Desktop instance found. Open your .pbix file in Power BI Desktop first."
                )
            port = instances[0].port

        res = self._run_bridge({"action": "inspect_model", "port": port})
        tables = []
        raw_tables = res.get("tables") or []
        if isinstance(raw_tables, dict):
            raw_tables = [raw_tables]
        for t in raw_tables:
            cols = t.get("columns") or []
            if isinstance(cols, dict):
                cols = [cols]
            meas = t.get("measures") or []
            if isinstance(meas, dict):
                meas = [meas]
            tables.append(
                TableInfo(
                    name=t["name"],
                    is_hidden=bool(t.get("is_hidden", False)),
                    is_calculated=bool(t.get("is_calculated", False)),
                    expression=t.get("expression"),
                    columns=[ColumnInfo.model_validate(c) for c in cols],
                    measures=[MeasureInfo.model_validate(m) for m in meas],
                )
            )
        raw_rels = res.get("relationships") or []
        if isinstance(raw_rels, dict):
            raw_rels = [raw_rels]
        rels = [RelationshipInfo.model_validate(r) for r in raw_rels]
        return ModelSnapshot(
            database_name=res.get("database_name", ""),
            port=port,
            pbix_path=pbix_path or "",
            tables=tables,
            relationships=rels,
        )

    def execute_dax(self, dax: str, port: int | None = None, max_rows: int = 500) -> dict[str, Any]:
        if port is None:
            instances = self.discover_instances()
            if not instances:
                raise DesktopBridgeError("No open Power BI Desktop instance found.")
            port = instances[0].port
        return self._run_bridge(
            {"action": "execute_dax", "port": port, "dax": dax, "max_rows": max_rows}
        )

    def apply_model_changes(self, plan: DashboardPlan, port: int) -> dict[str, Any]:
        changes = {
            "calculated_tables": [t.model_dump() for t in plan.calculated_tables],
            "calculated_columns": [c.model_dump() for c in plan.calculated_columns],
            "relationships": [r.model_dump() for r in plan.relationships],
            "measures": [m.model_dump() for m in plan.measures],
        }
        return self._run_bridge(
            {"action": "apply_model_changes", "port": port, "changes": changes}
        )

    def check_file_lock(self, pbix_path: str) -> dict[str, Any]:
        if not self.is_windows:
            p = Path(pbix_path)
            return {"ok": True, "exists": p.exists(), "locked": False}
        return self._run_bridge({"action": "check_file_lock", "path": pbix_path})

    def open_pbix(self, pbix_path: str) -> dict[str, Any]:
        if not self.is_windows:
            return {"ok": False, "error": "Auto-opening Power BI Desktop is only available on Windows."}
        return self._run_bridge({"action": "open_pbix", "path": pbix_path})


class OfflinePBIXInspector:
    """Optional offline reader using pbixray when Power BI Desktop isn't open."""

    @staticmethod
    def is_available() -> bool:
        try:
            import pbixray  # noqa: F401
            return True
        except ImportError:
            return False

    @staticmethod
    def inspect_pbix_model(pbix_path: str) -> ModelSnapshot:
        from pbixray import PBIXRay  # type: ignore

        model = PBIXRay(pbix_path)
        tables_list: list[TableInfo] = []
        schema_df = model.schema
        dax_measures_df = getattr(model, "dax_measures", None)
        rels_df = getattr(model, "relationships", None)

        for tbl_name in model.tables:
            if str(tbl_name).startswith(("LocalDateTable_", "DateTableTemplate_")):
                continue
            cols: list[ColumnInfo] = []
            if schema_df is not None and not schema_df.empty:
                sub = schema_df[schema_df["TableName"] == tbl_name]
                for _, row in sub.iterrows():
                    cols.append(
                        ColumnInfo(
                            name=str(row["ColumnName"]),
                            data_type=str(row.get("PandasDataType", "String")),
                        )
                    )
            measures: list[MeasureInfo] = []
            if dax_measures_df is not None and not dax_measures_df.empty:
                sub_m = dax_measures_df[dax_measures_df["TableName"] == tbl_name]
                for _, row in sub_m.iterrows():
                    measures.append(
                        MeasureInfo(
                            name=str(row["Name"]),
                            table=str(tbl_name),
                            expression=str(row.get("Expression", "")),
                            display_folder=str(row.get("DisplayFolder", "")) or None,
                            description=str(row.get("Description", "")) or None,
                        )
                    )
            sample_rows: list[dict[str, Any]] = []
            row_count = None
            try:
                df = model.get_table(tbl_name)
                row_count = int(len(df))
                sample_rows = json.loads(df.head(5).to_json(orient="records", date_format="iso"))
            except Exception:
                pass
            tables_list.append(
                TableInfo(
                    name=str(tbl_name),
                    row_count=row_count,
                    columns=cols,
                    measures=measures,
                    sample_rows=sample_rows,
                )
            )

        relationships: list[RelationshipInfo] = []
        if rels_df is not None and not rels_df.empty:
            for _, row in rels_df.iterrows():
                relationships.append(
                    RelationshipInfo(
                        from_table=str(row["FromTableName"]),
                        from_column=str(row["FromColumnName"]),
                        to_table=str(row["ToTableName"]),
                        to_column=str(row["ToColumnName"]),
                        is_active=bool(row.get("IsActive", True)),
                    )
                )

        return ModelSnapshot(
            database_name=Path(pbix_path).stem,
            pbix_path=pbix_path,
            tables=tables_list,
            relationships=relationships,
        )
