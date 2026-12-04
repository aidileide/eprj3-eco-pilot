"""EPRJ3-ECO-Pilot：面向嘉立创 .eprj3 工程的 AI 硬件增量改版与回归测试工具。"""

from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import (
    DEFAULT_GLOBAL_POWER_NETS,
    build_connectivity_graph,
    compute_impact_subgraph,
    verify_constraint_locks,
)
from eprj3_eco_pilot.models import (
    BoardOutline,
    ConstraintLock,
    EcoDiffReport,
    Eprj3Document,
    Eprj3Record,
    ImpactAnalysis,
    LockViolation,
    PadNetRef,
    PcbComponent,
    PcbTrack,
    PcbVia,
    ProjectModel,
    SchComponent,
)
from eprj3_eco_pilot.parser import (
    load_project,
    parse_container_file,
    serialize_container_documents,
    update_component_attr_in_sch,
)
from eprj3_eco_pilot.snapshot import EcoTransactionError, SnapshotManager, eco_transaction

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_GLOBAL_POWER_NETS",
    "BoardOutline",
    "ConstraintLock",
    "EcoDiffReport",
    "EcoTransactionError",
    "Eprj3Document",
    "Eprj3Record",
    "ImpactAnalysis",
    "LockViolation",
    "PadNetRef",
    "PcbComponent",
    "PcbTrack",
    "PcbVia",
    "ProjectModel",
    "SchComponent",
    "SnapshotManager",
    "build_connectivity_graph",
    "compute_eco_diff",
    "compute_impact_subgraph",
    "eco_transaction",
    "load_project",
    "parse_container_file",
    "render_eco_diff_markdown",
    "serialize_container_documents",
    "update_component_attr_in_sch",
    "verify_constraint_locks",
]
