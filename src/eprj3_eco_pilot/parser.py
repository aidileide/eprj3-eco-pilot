"""嘉立创 `.eprj3` 工程及 `.esch2` / `.epcb2` 容器文件的解析与增量写回引擎。"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.models import (
    BoardOutline,
    Eprj3Document,
    Eprj3Record,
    PadNetRef,
    PcbComponent,
    PcbTrack,
    PcbVia,
    ProjectModel,
    SchComponent,
)


def _json_compact(obj: Any) -> str:
    """按嘉立创容器格式要求输出无多余空白的紧凑 JSON。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    """安全将字段内嵌入的 JSON 字符串解析为字典，失败时返回空字典。"""
    if not raw or not isinstance(raw, str):
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {}


def parse_record_line(line: str) -> Eprj3Record:
    """按首个 `||` 切分单行容器记录，禁止全文 split('||') 破坏字符串载荷。"""
    if "||" not in line:
        raise ValueError(f"非法容器记录行（缺少 || 分隔符）: {line[:80]}")

    head_str, rest = line.split("||", 1)
    head = json.loads(head_str)
    has_trailing_pipe = rest.endswith("|")
    body_str = rest[:-1] if has_trailing_pipe else rest

    body_is_empty = body_str == ""
    body: dict[str, Any] = {}
    if not body_is_empty:
        parsed_body = json.loads(body_str)
        if isinstance(parsed_body, dict):
            body = parsed_body

    return Eprj3Record(
        type=str(head.get("type", "")),
        ticket=head.get("ticket"),
        id=head.get("id"),
        body=body,
        body_is_empty=body_is_empty,
        raw_line=line,
        has_trailing_pipe=has_trailing_pipe,
    )


def serialize_record(record: Eprj3Record) -> str:
    """将单条记录序列化为容器文本行；未修改过的记录原样返回以保证无损 round-trip。"""
    if record.raw_line is not None:
        return record.raw_line

    head: dict[str, Any] = {"type": record.type}
    if record.ticket is not None:
        head["ticket"] = record.ticket
    if record.id is not None:
        head["id"] = record.id

    body_part = "" if record.body_is_empty else _json_compact(record.body)
    suffix = "|" if record.has_trailing_pipe else ""
    return f"{_json_compact(head)}||{body_part}{suffix}"


def parse_container_file(path: Path) -> list[Eprj3Document]:
    """解析 `.esch2` / `.epcb2` / `.epan2` 容器文件中的所有文档段。"""
    raw_text = path.read_bytes().decode("utf-8")
    lines = raw_text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]

    documents: list[Eprj3Document] = []
    current_doc: Eprj3Document | None = None

    for line in lines:
        if not line:
            continue
        record = parse_record_line(line)
        # 必须依据头 JSON 的 type 判断 DOCHEAD，不可依赖字符串前缀匹配
        if record.type == "DOCHEAD":
            current_doc = Eprj3Document(
                doc_type=str(record.body.get("docType", "")),
                uuid=str(record.body.get("uuid", "")),
                head_record=record,
                records=[],
            )
            documents.append(current_doc)
        else:
            if current_doc is None:
                raise ValueError(f"容器文件 {path} 在首个 DOCHEAD 前出现了数据行: {line[:80]}")
            current_doc.records.append(record)

    return documents


def serialize_container_documents(docs: list[Eprj3Document]) -> str:
    """将文档列表序列化回完整容器文本，保留结尾 LF 以严格通过 format validate。"""
    out_lines: list[str] = []
    for doc in docs:
        out_lines.append(serialize_record(doc.head_record))
        for rec in doc.records:
            out_lines.append(serialize_record(rec))
    return "\n".join(out_lines) + "\n"


def _find_main_document(docs: list[Eprj3Document], expected_type: str) -> Eprj3Document | None:
    """返回容器内最后一份主文档（优先匹配预期 docType）。"""
    for doc in reversed(docs):
        if doc.doc_type == expected_type:
            return doc
    return docs[-1] if docs else None


def _group_attrs_by_parent(records: list[Eprj3Record]) -> dict[str, dict[str, Eprj3Record]]:
    """按 parentId 归集同文档下的 ATTR 记录。"""
    grouped: dict[str, dict[str, Eprj3Record]] = {}
    for rec in records:
        if rec.type != "ATTR" or rec.body_is_empty:
            continue
        parent_id = rec.body.get("parentId")
        key = rec.body.get("key")
        if parent_id and key:
            grouped.setdefault(str(parent_id), {})[str(key)] = rec
    return grouped


def _extract_sch_data(
    esch_path: Path,
) -> tuple[list[SchComponent], set[str]]:
    """从单个 `.esch2` 文件提取原理图器件列表与导线网络集合。"""
    docs = parse_container_file(esch_path)
    main_doc = _find_main_document(docs, "SCH_PAGE")
    if main_doc is None:
        return [], set()

    attrs_by_parent = _group_attrs_by_parent(main_doc.records)
    components: list[SchComponent] = []
    nets: set[str] = set()

    for rec in main_doc.records:
        if rec.type == "COMPONENT" and rec.id:
            comp_attrs = attrs_by_parent.get(rec.id, {})
            body = rec.body
            inner_attrs = body.get("attrs", {}) if isinstance(body.get("attrs"), dict) else {}
            dev_info = _parse_json_dict(inner_attrs.get("DeviceName"))

            designator_rec = comp_attrs.get("Designator")
            designator = str(designator_rec.body["value"]) if (designator_rec and designator_rec.body.get("value")) else None

            global_net_rec = comp_attrs.get("Global Net Name")
            global_net_name = (
                str(global_net_rec.body["value"])
                if (global_net_rec and global_net_rec.body.get("value"))
                else None
            )

            dev_title = str(dev_info["name"]) if dev_info.get("name") else None
            # 过滤图框组件（无位号、无网络标识、且型号为图框）
            is_power_or_port = inner_attrs.get("DeviceName") is None and global_net_name is not None
            if not designator and not is_power_or_port:
                if dev_title and dev_title.startswith("Drawing-Symbol"):
                    continue
                if not dev_title:
                    continue

            name_rec = comp_attrs.get("Name")
            name_val = (
                str(name_rec.body["value"])
                if (name_rec and name_rec.body.get("value") not in (None, ""))
                else dev_title
            )
            value_rec = comp_attrs.get("Value")
            val_str = (
                str(value_rec.body["value"])
                if (value_rec and value_rec.body.get("value") not in (None, ""))
                else name_val
            )

            dev_uuid_rec = comp_attrs.get("Device")
            sym_uuid_rec = comp_attrs.get("Symbol")

            if global_net_name:
                nets.add(global_net_name)

            components.append(
                SchComponent(
                    record_id=rec.id,
                    designator=designator,
                    name=name_val,
                    value=val_str,
                    device_uuid=(
                        str(dev_uuid_rec.body.get("value"))
                        if dev_uuid_rec and dev_uuid_rec.body.get("value")
                        else dev_info.get("uuid")
                    ),
                    symbol_uuid=(
                        str(sym_uuid_rec.body.get("value"))
                        if sym_uuid_rec and sym_uuid_rec.body.get("value")
                        else None
                    ),
                    x=float(body.get("x", 0.0)),
                    y=float(body.get("y", 0.0)),
                    rotation=float(body.get("rotation", 0.0)),
                    is_power_or_port=is_power_or_port,
                    global_net_name=global_net_name,
                    sheet_file=esch_path.name,
                )
            )
        elif rec.type == "WIRE" and rec.id:
            wire_attrs = attrs_by_parent.get(rec.id, {})
            net_rec = wire_attrs.get("NET")
            if net_rec and net_rec.body.get("value"):
                nets.add(str(net_rec.body["value"]))

    return components, nets


def _extract_pcb_data(
    epcb_path: Path,
) -> tuple[
    list[PcbComponent],
    set[str],
    list[PadNetRef],
    list[BoardOutline],
    list[PcbTrack],
    list[PcbVia],
]:
    """从单个 `.epcb2` 文件提取封装位姿、板框、网络、焊盘网络与铜皮走线/过孔。"""
    docs = parse_container_file(epcb_path)
    main_doc = _find_main_document(docs, "PCB")
    if main_doc is None:
        return [], set(), [], [], [], []

    attrs_by_parent = _group_attrs_by_parent(main_doc.records)
    pcb_components: list[PcbComponent] = []
    nets: set[str] = set()
    raw_pad_nets: list[PadNetRef] = []
    board_outlines: list[BoardOutline] = []
    tracks: list[PcbTrack] = []
    vias: list[PcbVia] = []
    comp_id_to_designator: dict[str, str] = {}

    for rec in main_doc.records:
        body = rec.body
        if rec.type == "NET" and rec.id:
            try:
                id_arr = json.loads(rec.id)
                if isinstance(id_arr, list) and len(id_arr) >= 2 and id_arr[1]:
                    nets.add(str(id_arr[1]))
            except json.JSONDecodeError:
                pass

        elif rec.type == "POLY" and rec.id:
            if body.get("polyType") == "BOARD_OUTLINE" or body.get("layerId") == 11:
                board_outlines.append(
                    BoardOutline(
                        record_id=rec.id,
                        layer_id=int(body.get("layerId", 11)),
                        poly_type=str(body.get("polyType", "BOARD_OUTLINE")),
                        path=list(body.get("path", [])),
                    )
                )

        elif rec.type == "COMPONENT" and rec.id:
            comp_attrs = attrs_by_parent.get(rec.id, {})
            inner_attrs = body.get("attrs", {}) if isinstance(body.get("attrs"), dict) else {}
            dev_info = _parse_json_dict(inner_attrs.get("DeviceName"))

            des_rec = comp_attrs.get("Designator")
            designator = (
                str(des_rec.body["value"])
                if (des_rec and des_rec.body.get("value"))
                else str(inner_attrs.get("Unique ID") or rec.id)
            )
            fp_rec = comp_attrs.get("Footprint")
            dev_rec = comp_attrs.get("Device")

            comp_id_to_designator[rec.id] = designator
            pcb_components.append(
                PcbComponent(
                    record_id=rec.id,
                    designator=designator,
                    footprint=str(fp_rec.body.get("value")) if fp_rec and fp_rec.body.get("value") else None,
                    device_name=str(dev_info["name"]) if dev_info.get("name") else None,
                    device_uuid=(
                        str(dev_rec.body.get("value"))
                        if dev_rec and dev_rec.body.get("value")
                        else dev_info.get("uuid")
                    ),
                    x=float(body.get("x", 0.0)),
                    y=float(body.get("y", 0.0)),
                    angle=float(body.get("angle", 0.0)),
                    layer_id=int(body.get("layerId", 1)),
                    locked=bool(body.get("locked", False)),
                    unique_id=str(inner_attrs["Unique ID"]) if inner_attrs.get("Unique ID") else None,
                )
            )

        elif rec.type == "PAD_NET" and rec.id:
            try:
                id_arr = json.loads(rec.id)
                if isinstance(id_arr, list) and len(id_arr) >= 4:
                    pad_net = str(body.get("padNet", ""))
                    if pad_net:
                        nets.add(pad_net)
                    raw_pad_nets.append(
                        PadNetRef(
                            component_id=str(id_arr[1]),
                            pad_num=str(id_arr[2]),
                            pad_elem_id=str(id_arr[3]),
                            net_name=pad_net,
                        )
                    )
            except json.JSONDecodeError:
                pass

        elif rec.type == "LINE" and rec.id and "startX" in body and "endX" in body:
            net_name = str(body.get("netName", ""))
            if net_name:
                nets.add(net_name)
            tracks.append(
                PcbTrack(
                    record_id=rec.id,
                    net_name=net_name,
                    layer_id=int(body.get("layerId", 1)),
                    start_x=float(body["startX"]),
                    start_y=float(body["startY"]),
                    end_x=float(body["endX"]),
                    end_y=float(body["endY"]),
                    width=float(body.get("width", 10.0)),
                    locked=bool(body.get("locked", False)),
                )
            )

        elif rec.type == "VIA" and rec.id:
            net_name = str(body.get("netName", ""))
            if net_name:
                nets.add(net_name)
            vias.append(
                PcbVia(
                    record_id=rec.id,
                    net_name=net_name,
                    center_x=float(body.get("centerX", 0.0)),
                    center_y=float(body.get("centerY", 0.0)),
                    hole_diameter=float(body.get("holeDiameter", 12.0)),
                    via_diameter=float(body.get("viaDiameter", 24.0)),
                    locked=bool(body.get("locked", False)),
                )
            )

    for pn in raw_pad_nets:
        pn.designator = comp_id_to_designator.get(pn.component_id)

    return pcb_components, nets, raw_pad_nets, board_outlines, tracks, vias


def load_project(project_dir: Path) -> ProjectModel:
    """加载指定 `.eprj3` 工程目录，返回完整的结构化 `ProjectModel`。"""
    root = project_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {root}")

    index_files = sorted(root.glob("*.eprj3"))
    if not index_files:
        raise FileNotFoundError(f"目录下未找到 .eprj3 索引文件: {root}")

    index_data = json.loads(index_files[0].read_text(encoding="utf-8"))
    project_name = str(index_data.get("name") or index_files[0].stem)

    sch_files = sorted(root.rglob("*.esch2"))
    pcb_files = sorted(root.rglob("*.epcb2"))

    all_sch_components: list[SchComponent] = []
    all_nets: set[str] = set()
    for sf in sch_files:
        comps, s_nets = _extract_sch_data(sf)
        all_sch_components.extend(comps)
        all_nets.update(s_nets)

    all_pcb_components: list[PcbComponent] = []
    all_pad_nets: list[PadNetRef] = []
    all_outlines: list[BoardOutline] = []
    all_tracks: list[PcbTrack] = []
    all_vias: list[PcbVia] = []
    for pf in pcb_files:
        p_comps, p_nets, p_pads, p_outlines, p_tracks, p_vias = _extract_pcb_data(pf)
        all_pcb_components.extend(p_comps)
        all_nets.update(p_nets)
        all_pad_nets.extend(p_pads)
        all_outlines.extend(p_outlines)
        all_tracks.extend(p_tracks)
        all_vias.extend(p_vias)

    return ProjectModel(
        root_dir=root,
        name=project_name,
        index_data=index_data,
        sch_files=sch_files,
        pcb_files=pcb_files,
        sch_components=all_sch_components,
        pcb_components=all_pcb_components,
        nets=sorted(all_nets),
        pad_nets=all_pad_nets,
        board_outlines=all_outlines,
        pcb_tracks=all_tracks,
        pcb_vias=all_vias,
    )


def update_component_attr_in_sch(
    project_dir: Path,
    designator: str,
    attr_key: str,
    new_value: str,
) -> list[Path]:
    """原地修改原理图中指定器件的属性值，不触碰其他器件或嵌入式库文档。"""
    root = project_dir.resolve()
    sch_files = sorted(root.rglob("*.esch2"))
    modified_files: list[Path] = []

    for sf in sch_files:
        docs = parse_container_file(sf)
        main_doc = _find_main_document(docs, "SCH_PAGE")
        if main_doc is None:
            continue

        attrs_by_parent = _group_attrs_by_parent(main_doc.records)
        target_comp_id: str | None = None
        for rec in main_doc.records:
            if rec.type == "COMPONENT" and rec.id:
                des_rec = attrs_by_parent.get(rec.id, {}).get("Designator")
                if des_rec and str(des_rec.body.get("value")) == designator:
                    target_comp_id = rec.id
                    break

        if target_comp_id is None:
            continue

        existing_attr = attrs_by_parent.get(target_comp_id, {}).get(attr_key)
        if existing_attr is not None:
            existing_attr.body["value"] = new_value
            existing_attr.raw_line = None
        else:
            # 在该器件最后一条 ATTR 之后追加新属性记录，并确保 ticket 与 zIndex 合法唯一
            max_ticket = max((r.ticket for r in main_doc.records if r.ticket is not None), default=1)
            comp_attr_recs = [
                (idx, r)
                for idx, r in enumerate(main_doc.records)
                if r.type == "ATTR" and r.body.get("parentId") == target_comp_id
            ]
            max_z = max(
                (int(r.body["zIndex"]) for _, r in comp_attr_recs if r.body.get("zIndex") is not None),
                default=10,
            )
            insert_pos = comp_attr_recs[-1][0] + 1 if comp_attr_recs else len(main_doc.records)
            new_attr = Eprj3Record(
                type="ATTR",
                ticket=max_ticket + 1,
                id=secrets.token_hex(8),
                body={
                    "x": None,
                    "y": None,
                    "rotation": None,
                    "color": None,
                    "fontFamily": None,
                    "fontSize": None,
                    "fontWeight": None,
                    "italic": None,
                    "underline": None,
                    "align": None,
                    "value": new_value,
                    "keyVisible": None,
                    "valueVisible": False,
                    "key": attr_key,
                    "fillColor": None,
                    "parentId": target_comp_id,
                    "zIndex": max_z + 1,
                    "yAxisDirection": "up",
                },
                body_is_empty=False,
                raw_line=None,
                has_trailing_pipe=True,
            )
            main_doc.records.insert(insert_pos, new_attr)

        serialized = serialize_container_documents(docs)
        sf.write_bytes(serialized.encode("utf-8"))
        modified_files.append(sf)

    if not modified_files:
        raise KeyError(f"在工程原理图中未找到器件位号: {designator}")
    return modified_files
