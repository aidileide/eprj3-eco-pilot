"""EPRJ3-ECO-Pilot：面向嘉立创 .eprj3 工程的 AI 硬件增量改版与回归测试工具。"""

from eprj3_eco_pilot.cli_bridge import (
    FormatValidationResult,
    LcedaCliBridge,
    LcedaCliError,
    ProjectValidationSummary,
    find_lceda_executable,
)
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import (
    DEFAULT_GLOBAL_POWER_NETS,
    build_connectivity_graph,
    compute_impact_subgraph,
    verify_constraint_locks,
)
from eprj3_eco_pilot.llm_client import (
    BUILTIN_PROVIDERS,
    PROVIDERS_BY_ID,
    ProviderRunRecord,
    ProviderSpec,
    UnifiedLLMClient,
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
    widen_pcb_net_tracks,
)
from eprj3_eco_pilot.snapshot import EcoTransactionError, SnapshotManager, eco_transaction

__version__ = "2.6.0"

__all__ = [
    "__version__",
    "BUILTIN_PROVIDERS",
    "DEFAULT_GLOBAL_POWER_NETS",
    "PROVIDERS_BY_ID",
    "BoardOutline",
    "ConstraintLock",
    "EcoDiffReport",
    "EcoTransactionError",
    "Eprj3Document",
    "Eprj3Record",
    "FormatValidationResult",
    "ImpactAnalysis",
    "LcedaCliBridge",
    "LcedaCliError",
    "LockViolation",
    "PadNetRef",
    "PcbComponent",
    "PcbTrack",
    "PcbVia",
    "ProjectModel",
    "ProjectValidationSummary",
    "ProviderRunRecord",
    "ProviderSpec",
    "SchComponent",
    "SnapshotManager",
    "UnifiedLLMClient",
    "build_connectivity_graph",
    "compute_eco_diff",
    "compute_impact_subgraph",
    "eco_transaction",
    "find_lceda_executable",
    "load_project",
    "parse_container_file",
    "render_eco_diff_markdown",
    "serialize_container_documents",
    "update_component_attr_in_sch",
    "verify_constraint_locks",
    "widen_pcb_net_tracks",
]
