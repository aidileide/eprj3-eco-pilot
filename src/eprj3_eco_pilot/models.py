"""EPRJ3-ECO-Pilot 核心数据模型定义（基于 Pydantic v2）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class Eprj3Record(BaseModel):
    """表示 `.esch2` / `.epcb2` / `.epan2` 容器文件中的单行记录。"""

    type: str
    ticket: int | None = None
    id: str | None = None
    body: dict[str, Any] = Field(default_factory=dict)
    body_is_empty: bool = False
    raw_line: str | None = None
    has_trailing_pipe: bool = True


class Eprj3Document(BaseModel):
    """表示容器文件内以 `DOCHEAD` 起始的一份嵌入式或主文档。"""

    doc_type: str
    uuid: str
    head_record: Eprj3Record
    records: list[Eprj3Record] = Field(default_factory=list)


class SchComponent(BaseModel):
    """原理图中的器件或网络标识实例。"""

    record_id: str
    designator: str | None = None
    name: str | None = None
    value: str | None = None
    lcsc_part: str | None = None
    manufacturer: str | None = None
    manufacturer_part: str | None = None
    footprint_name: str | None = None
    jlcpcb_part_class: str | None = None
    description: str | None = None
    device_uuid: str | None = None
    symbol_uuid: str | None = None
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    is_power_or_port: bool = False
    global_net_name: str | None = None
    sheet_file: str | None = None
    unique_id: str | None = None
    not_fitted: bool = False
    pin_labels: dict[str, str] = Field(default_factory=dict)


class PcbComponent(BaseModel):
    """PCB 中的元器件封装实例及机械位姿。"""

    record_id: str
    designator: str
    designator_is_fallback: bool = False
    footprint: str | None = None
    pcb_value: str | None = None
    pcb_name: str | None = None
    device_name: str | None = None
    device_uuid: str | None = None
    x: float = 0.0
    y: float = 0.0
    angle: float = 0.0
    layer_id: int = 1
    locked: bool = False
    unique_id: str | None = None


class PadNetRef(BaseModel):
    """PCB 焊盘与所属网络的绑定关系。"""

    component_id: str
    designator: str | None = None
    pad_num: str
    pad_elem_id: str
    net_name: str


class BoardOutline(BaseModel):
    """PCB 板框轮廓多边形记录。"""

    record_id: str
    layer_id: int = 11
    poly_type: str = "BOARD_OUTLINE"
    path: list[Any] = Field(default_factory=list)


class PcbTrack(BaseModel):
    """PCB 铜皮走线片段。"""

    record_id: str
    net_name: str
    layer_id: int
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    width: float
    locked: bool = False


class PcbVia(BaseModel):
    """PCB 过孔记录。"""

    record_id: str
    net_name: str
    center_x: float
    center_y: float
    hole_diameter: float
    via_diameter: float
    locked: bool = False


class ProjectModel(BaseModel):
    """完整 `.eprj3` 工程的内存结构化表示。"""

    root_dir: Path
    name: str
    index_data: dict[str, Any] = Field(default_factory=dict)
    sch_files: list[Path] = Field(default_factory=list)
    schematic_nets: list[str] = Field(default_factory=list)
    conflicting_nets: list[str] = Field(default_factory=list)
    pcb_files: list[Path] = Field(default_factory=list)
    sch_components: list[SchComponent] = Field(default_factory=list)
    pcb_components: list[PcbComponent] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list)
    pad_nets: list[PadNetRef] = Field(default_factory=list)
    board_outlines: list[BoardOutline] = Field(default_factory=list)
    pcb_tracks: list[PcbTrack] = Field(default_factory=list)
    pcb_vias: list[PcbVia] = Field(default_factory=list)


class ConstraintLock(BaseModel):
    """增量改版期间的物理边界与位姿锁定约束配置。"""

    lock_board_outline: bool = True
    locked_designators: list[str] = Field(default_factory=list)
    tolerance_mil: float = 0.001
    tolerance_deg: float = 0.01
    lock_copper_for_unlocked_nets: bool = False


class ImpactAnalysis(BaseModel):
    """基于连通拓扑计算得到的最小受影响子图分析结果。"""

    target_designators: list[str] = Field(default_factory=list)
    hops: int = 1
    ignored_global_nets: list[str] = Field(default_factory=list)
    affected_designators: list[str] = Field(default_factory=list)
    affected_signal_nets: list[str] = Field(default_factory=list)
    boundary_nets: list[str] = Field(default_factory=list)
    untouched_designators: list[str] = Field(default_factory=list)


class LockViolation(BaseModel):
    """约束锁回归校验发现的单项违例。"""

    kind: str
    target: str
    detail: str
    delta_mil: float | None = None


class ComponentChange(BaseModel):
    """器件属性变更摘要。"""

    designator: str
    scope: str
    changes: dict[str, tuple[str | None, str | None]] = Field(default_factory=dict)


class PcbPoseMove(BaseModel):
    """PCB 器件物理位姿偏移明细。"""

    designator: str
    dx_mil: float
    dy_mil: float
    delta_mil: float
    before_angle: float
    after_angle: float
    before_layer: int
    after_layer: int


class TrackWidthChange(BaseModel):
    """PCB 指定网络铜皮走线加粗变更摘要。"""

    net_name: str
    segments_widened: int
    min_width_before_mil: float
    min_width_after_mil: float


class EcoDiffReport(BaseModel):
    """三端硬件增量改版（ECO）Diff 与约束回归验收报告。"""

    before_name: str
    after_name: str
    added_components: list[str] = Field(default_factory=list)
    removed_components: list[str] = Field(default_factory=list)
    modified_components: list[ComponentChange] = Field(default_factory=list)
    moved_pcb_components: list[PcbPoseMove] = Field(default_factory=list)
    widened_net_tracks: list[TrackWidthChange] = Field(default_factory=list)
    added_nets: list[str] = Field(default_factory=list)
    removed_nets: list[str] = Field(default_factory=list)
    board_outline_changed: bool = False
    lock_violations: list[LockViolation] = Field(default_factory=list)
    passed_regression: bool = True


class BomAuditGroup(BaseModel):
    """按立创料号/规格聚合的 BOM 物料组。"""

    lcsc_part: str | None = None
    manufacturer_part: str | None = None
    value: str | None = None
    footprint_name: str | None = None
    jlcpcb_part_class: str = "Unknown"
    designators: list[str] = Field(default_factory=list)
    quantity: int = 0
    extended_fee_rmb: float = 0.0
    optimization_hint: str | None = None


class BomAuditReport(BaseModel):
    """立创 SMT 基础库/扩展库与 BOM 成本审计报告。"""

    total_parts: int = 0
    unique_parts: int = 0
    basic_part_refs: int = 0
    extended_part_refs: int = 0
    unlinked_part_refs: int = 0
    unique_basic_parts: int = 0
    unique_extended_parts: int = 0
    estimated_extended_fee_rmb: float = 0.0
    groups: list[BomAuditGroup] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
