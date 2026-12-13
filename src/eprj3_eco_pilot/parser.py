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


def _float_or(val: Any, default: float = 0.0) -> float:
    """将可能为 None/字符串 的 JSON 数值安全转为 float。"""
    if val is None or val == "":
        return default
    return float(val)


def _int_or(val: Any, default: int = 0) -> int:
    """将可能为 None/字符串 的 JSON 数值安全转为 int。"""
    if val is None or val == "":
        return default
    return int(val)


def parse_record_line(line: str) -> Eprj3Record:
    """使用 JSONDecoder.raw_decode 定位头部结束位置，彻底免疫 head/body 字符串内含 `||` 字符。"""
    clean = line.lstrip("\ufeff")
    stripped_start = len(clean) - len(clean.lstrip())
    decoder = json.JSONDecoder()
    try:
        head, end_idx = decoder.raw_decode(clean, stripped_start)
    except json.JSONDecodeError as exc:
        if "||" not in clean:
            raise ValueError(f"非法容器记录行（缺少 || 分隔符）: {line[:80]}") from exc
        raise

    if not isinstance(head, dict) or clean[end_idx : end_idx + 2] != "||":
        raise ValueError(f"非法容器记录行（缺少 || 分隔符或头结构非法）: {line[:80]}")

    rest = clean[end_idx + 2 :]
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
    """解析 `.esch2` / `.epcb2` / `.epan2` 容器文件中的所有文档段（兼容 UTF-8 BOM、CRLF 与 LF）。"""
    raw_text = path.read_bytes().decode("utf-8-sig")
    lines = [line.rstrip("\r") for line in raw_text.split("\n")]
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


def _collect_device_metadata(docs: list[Eprj3Document]) -> dict[str, dict[str, Any]]:
    """收集容器内嵌入式 DEVICE 文档的 META.attributes，用于展开组件占位符与立创编号。"""
    meta_by_uuid: dict[str, dict[str, Any]] = {}
    for doc in docs:
        if doc.doc_type != "DEVICE" or not doc.uuid:
            continue
        for rec in doc.records:
            if rec.type == "META" and isinstance(rec.body, dict):
                attrs = rec.body.get("attributes")
                if isinstance(attrs, dict):
                    meta_by_uuid[doc.uuid] = attrs
                    break
    return meta_by_uuid


def _clean_attr_val(raw: Any) -> str | None:
    if raw in (None, ""):
        return None
    text = str(raw).strip()
    return text or None


def _extract_sch_data(
    esch_path: Path, *, conflicts: set[str] | None = None,
) -> tuple[list[SchComponent], set[str]]:
    """从单个 `.esch2` 文件提取原理图器件列表（含立创料号/基础库展开）与导线网络集合。"""
    docs = parse_container_file(esch_path)
    main_doc = _find_main_document(docs, "SCH_PAGE")
    if main_doc is None:
        return [], set()

    device_meta_map = _collect_device_metadata(docs)
    attrs_by_parent = _group_attrs_by_parent(main_doc.records)
    components: list[SchComponent] = []
    nets: set[str] = set()

    for rec in main_doc.records:
        if rec.body_is_empty:
            continue
        if rec.type == "COMPONENT" and rec.id:
            comp_attrs = attrs_by_parent.get(rec.id, {})
            body = rec.body
            inner_attrs = body.get("attrs", {}) if isinstance(body.get("attrs"), dict) else {}
            dev_info = _parse_json_dict(inner_attrs.get("DeviceName"))

            dev_uuid_rec = comp_attrs.get("Device")
            sym_uuid_rec = comp_attrs.get("Symbol")
            device_uuid = (
                str(dev_uuid_rec.body.get("value"))
                if dev_uuid_rec and dev_uuid_rec.body.get("value")
                else dev_info.get("uuid")
            )
            dev_meta = device_meta_map.get(str(device_uuid or ""), {})

            def pick_attr(key: str) -> str | None:
                a_rec = comp_attrs.get(key)
                if a_rec is not None:
                    v = _clean_attr_val(a_rec.body.get("value"))
                    if v is not None:
                        return v
                return _clean_attr_val(dev_meta.get(key))

            designator = pick_attr("Designator")
            global_net_name = pick_attr("Global Net Name")
            dev_title = str(dev_info["name"]) if dev_info.get("name") else None

            # NetFlag / NetPort 等无有效位号且携带全局网络名的特殊符号归为电源/端口
            is_power_or_port = (not designator or designator.startswith("$")) and global_net_name is not None
            if not designator and not is_power_or_port:
                # 兼容 NetPort：其 Symbol/Name 常见为 NetPort-* 且 partId 为空或标题框
                if dev_title and dev_title.startswith("Drawing-Symbol"):
                    continue
                if not dev_title and not pick_attr("Supplier Part"):
                    continue

            manufacturer_part = pick_attr("Manufacturer Part")
            raw_value = pick_attr("Value")
            raw_name = pick_attr("Name")
            lcsc_part = pick_attr("Supplier Part")
            manufacturer = pick_attr("Manufacturer")
            jlcpcb_part_class = pick_attr("JLCPCB Part Class")
            footprint_name = pick_attr("Supplier Footprint") or pick_attr("Footprint")
            description = pick_attr("Description")

            def expand_placeholder(val: str | None) -> str | None:
                if val == "={Value}":
                    return raw_value or manufacturer_part or dev_title
                if val == "={Manufacturer Part}":
                    return manufacturer_part or raw_value or dev_title
                return val

            name_val = expand_placeholder(raw_name) or raw_value or manufacturer_part or dev_title
            val_str = expand_placeholder(raw_value) or name_val

            if global_net_name:
                nets.add(global_net_name)

            components.append(
                SchComponent(
                    record_id=rec.id,
                    designator=designator,
                    name=name_val,
                    value=val_str,
                    lcsc_part=lcsc_part,
                    manufacturer=manufacturer,
                    manufacturer_part=manufacturer_part,
                    footprint_name=footprint_name,
                    jlcpcb_part_class=jlcpcb_part_class,
                    description=description,
                    device_uuid=device_uuid,
                    symbol_uuid=(
                        str(sym_uuid_rec.body.get("value"))
                        if sym_uuid_rec and sym_uuid_rec.body.get("value")
                        else None
                    ),
                    x=_float_or(body.get("x"), 0.0),
                    y=_float_or(body.get("y"), 0.0),
                    rotation=_float_or(body.get("rotation"), 0.0),
                    is_power_or_port=is_power_or_port,
                    global_net_name=global_net_name,
                    sheet_file=esch_path.name,
                    unique_id=pick_attr("Unique ID"),
                    not_fitted=any(
                        str(key).strip().casefold() in {"dnp", "dni", "dnf", "do not populate"}
                        and str(value).strip().casefold() not in {"", "no", "false", "0", "否", "none"}
                        for key, value in [*inner_attrs.items(),
                                           *((k, attr.body.get("value")) for k, attr in comp_attrs.items())]
                    ),
                )
            )
        elif rec.type == "WIRE" and rec.id:
            wire_attrs = attrs_by_parent.get(rec.id, {})
            net_rec = wire_attrs.get("NET")
            if net_rec and net_rec.body.get("value"):
                nets.add(str(net_rec.body["value"]))

    # 只比较同一页中有显式标签的共端点导线。不同页可以共用坐标。
    if conflicts is not None:
        endpoints: dict[tuple, set[str]] = {}
        wires = {r.id for r in main_doc.records if r.type == "WIRE" and r.id}
        for rec in main_doc.records:
            group = rec.body.get("lineGroup") if rec.type == "LINE" else None
            if group not in wires:
                continue
            label = attrs_by_parent.get(group, {}).get("NET")
            if not label or not label.body.get("value"):
                continue
            for end in ("start", "end"):
                point = (rec.body.get(end + "X"), rec.body.get(end + "Y"))
                if all(isinstance(n, (int, float)) for n in point):
                    endpoints.setdefault(point, set()).add(str(label.body["value"]))
        # 仅收录未镜像、未旋转、双引脚符号与有显式网名的导线端点。
        # 无法可靠还原的符号不做坐标猜测。
        symbols = {d.uuid: d for d in docs if d.doc_type == "SYMBOL" and d.uuid}
        bodies = {r.id: r.body for r in main_doc.records if r.type == "COMPONENT"}
        for component in components:
            symbol = symbols.get(component.symbol_uuid)
            body = bodies[component.record_id]
            if not symbol or component.rotation or body.get("isMirror") or not component.designator:
                continue
            if not component.designator.upper().startswith("R"):
                continue
            pins = [r for r in symbol.records if r.type == "PIN" and not r.body_is_empty]
            if len(pins) != 2:
                continue
            attrs = _group_attrs_by_parent(symbol.records)
            for pin in pins:
                number = attrs.get(pin.id, {}).get("Pin Number")
                x, y = pin.body.get("x"), pin.body.get("y")
                if not number or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                    continue
                labels = endpoints.get((component.x + x, component.y + y), set())
                if len(labels) == 1:
                    component.pin_labels[str(number.body.get("value"))] = next(iter(labels))
        for names in endpoints.values():
            if len(names) > 1:
                conflicts.update(names)
    return components, nets


def _is_simulation_esch(root: Path, path: Path) -> bool:
    """判断原理图路径是否属于 Simulide / NGspice 仿真目录，避免仿真图元混入真实 BOM。"""
    try:
        rel_parts = path.resolve().relative_to(root.resolve()).parts
    except ValueError:
        rel_parts = path.parts
    return any(part.lower().startswith("simulation") for part in rel_parts)


def _rank_pcb_file(pf: Path) -> tuple[int, int, int, int, int, int, str]:
    """评估 `.epcb2` 的完整度（优先有器件、有布线、非 `_1` 副本的主板）。"""
    comp_cnt = 0
    track_cnt = 0
    try:
        docs = parse_container_file(pf)
        main_pcb = _find_main_document(docs, "PCB")
        if main_pcb is not None:
            for rec in main_pcb.records:
                if rec.body_is_empty:
                    continue
                if rec.type == "COMPONENT":
                    comp_cnt += 1
                elif rec.type == "LINE" and "startX" in rec.body and "endX" in rec.body:
                    track_cnt += 1
    except Exception:
        pass
    is_copy = 0 if pf.stem.lower().endswith(("_1", "_bak", "_copy")) else 1
    return (
        1 if comp_cnt > 0 else 0,
        1 if track_cnt > 0 else 0,
        track_cnt,
        comp_cnt,
        is_copy,
        -len(pf.name),
        pf.name,
    )


def _select_primary_board_files(
    root: Path,
    index_data: dict[str, Any] | None = None,
) -> tuple[list[Path], list[Path]]:
    """从单板或多板 `.eprj3` 工程中筛选同属主板的主原理图集与主 PCB 文件（过滤仿真页与空/备份副本）。"""
    resolved_root = root.resolve()
    if index_data is None:
        idx_files = sorted(resolved_root.glob("*.eprj3"))
        if idx_files:
            try:
                index_data = json.loads(idx_files[0].read_text(encoding="utf-8-sig"))
            except Exception:
                index_data = {}
        else:
            index_data = {}

    raw_pcb = sorted(
        p for p in resolved_root.rglob("*.epcb2")
        if ".eco_snapshots" not in p.relative_to(resolved_root).parts
    )
    if len(raw_pcb) <= 1:
        selected_pcb = raw_pcb
    else:
        best_pcb = max(raw_pcb, key=_rank_pcb_file)
        selected_pcb = [best_pcb]

    raw_sch = sorted(
        p for p in resolved_root.rglob("*.esch2")
        if ".eco_snapshots" not in p.relative_to(resolved_root).parts
    )
    non_sim_sch = [p for p in raw_sch if not _is_simulation_esch(resolved_root, p)]
    candidate_sch = non_sim_sch or raw_sch

    selected_sch = candidate_sch
    profile = index_data.get("profile") if isinstance(index_data, dict) else None
    if isinstance(profile, dict):
        boards = profile.get("boards")
        schematics = profile.get("schematics")
        if isinstance(boards, dict) and len(boards) > 1 and isinstance(schematics, dict):
            # 1) 优先从 profile.pcbs 反查胜出主 PCB 归属的 board UUID
            pcb_board_uuid = ""
            best_pcb_des: set[str] = set()
            if selected_pcb:
                best_pf = selected_pcb[0]
                pcbs_meta = profile.get("pcbs")
                if isinstance(pcbs_meta, dict):
                    for p_entry in pcbs_meta.values():
                        if not isinstance(p_entry, dict):
                            continue
                        p_title = str(p_entry.get("title") or "")
                        p_uuid = str(p_entry.get("uuid") or "")
                        if best_pf.stem in (p_title, p_uuid) and p_entry.get("board"):
                            pcb_board_uuid = str(p_entry["board"])
                            break
                try:
                    p_comps, *_ = _extract_pcb_data(parse_container_file(best_pf))
                    best_pcb_des = {c.designator for c in p_comps if c.designator}
                except Exception:
                    best_pcb_des = set()

            sorted_boards = sorted(
                boards.values(),
                key=lambda b: (
                    int(b.get("zIndex") if b.get("zIndex") is not None else 999),
                    str(b.get("title") or ""),
                ),
            )
            best_group_score: tuple[int, int, int, int] | None = None
            best_group_files: list[Path] | None = None
            for idx_b, brd in enumerate(sorted_boards):
                b_uuid = str(brd.get("uuid") or "")
                sch_names = [
                    str(s.get("name"))
                    for s in schematics.values()
                    if isinstance(s, dict) and str(s.get("board") or "") == b_uuid and s.get("name")
                ]
                matched_files = [
                    p
                    for p in candidate_sch
                    if any(part in sch_names for part in p.relative_to(resolved_root).parts)
                ]
                if not matched_files:
                    continue
                sch_des: set[str] = set()
                for mf in matched_files:
                    comps, _ = _extract_sch_data(mf)
                    sch_des.update(c.designator for c in comps if not c.is_power_or_port and c.designator)
                if not sch_des:
                    continue
                overlap = len(sch_des & best_pcb_des) if best_pcb_des else 0
                board_hit = 1 if (pcb_board_uuid and b_uuid == pcb_board_uuid) else 0
                z_idx = int(brd.get("zIndex") if brd.get("zIndex") is not None else 999)
                score = (board_hit, overlap, -z_idx, -idx_b)
                if best_group_score is None or score > best_group_score:
                    best_group_score = score
                    best_group_files = matched_files

            if best_group_files:
                selected_sch = best_group_files

    return selected_sch, selected_pcb


def _extract_pcb_data(
    docs: list[Eprj3Document],
) -> tuple[
    list[PcbComponent],
    set[str],
    list[PadNetRef],
    list[BoardOutline],
    list[PcbTrack],
    list[PcbVia],
]:
    """从单个 `.epcb2` 文件提取封装位姿、板框、网络、焊盘网络与铜皮走线/过孔。"""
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
        # 严格过滤 EasyEDA 容器中的空体删除占位记录（如已删过孔/器件/焊盘网）
        if rec.body_is_empty:
            continue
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
                        layer_id=_int_or(body.get("layerId"), 11),
                        poly_type=str(body.get("polyType") or "BOARD_OUTLINE"),
                        path=list(body.get("path") or []),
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

            x_val = _float_or(body.get("x"), 0.0)
            y_val = _float_or(body.get("y"), 0.0)
            ang_val = _float_or(body.get("angle"), 0.0)
            layer_val = _int_or(body.get("layerId"), 1)

            comp_id_to_designator[rec.id] = designator
            pcb_components.append(
                PcbComponent(
                    record_id=rec.id,
                    designator_is_fallback=not (des_rec and des_rec.body.get("value")),
                    designator=designator,
                    footprint=str(fp_rec.body.get("value")) if fp_rec and fp_rec.body.get("value") else None,
                    device_name=str(dev_info["name"]) if dev_info.get("name") else None,
                    device_uuid=(
                        str(dev_rec.body.get("value"))
                        if dev_rec and dev_rec.body.get("value")
                        else dev_info.get("uuid")
                    ),
                    x=x_val,
                    y=y_val,
                    angle=ang_val,
                    layer_id=layer_val,
                    locked=bool(body.get("locked", False)),
                    pcb_value=_clean_attr_val(inner_attrs.get("Value")),
                    pcb_name=_clean_attr_val(inner_attrs.get("Name")),
                    unique_id=str(inner_attrs["Unique ID"]) if inner_attrs.get("Unique ID") else None,
                )
            )

        elif rec.type == "PAD_NET" and rec.id:
            try:
                id_arr = json.loads(rec.id)
                if isinstance(id_arr, list) and len(id_arr) >= 4:
                    pad_net = str(body.get("padNet") or "")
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

        elif rec.type == "LINE" and rec.id and body.get("startX") is not None and body.get("endX") is not None:
            net_name = str(body.get("netName") or "")
            if net_name:
                nets.add(net_name)
            tracks.append(
                PcbTrack(
                    record_id=rec.id,
                    net_name=net_name,
                    layer_id=_int_or(body.get("layerId"), 1),
                    start_x=_float_or(body.get("startX"), 0.0),
                    start_y=_float_or(body.get("startY"), 0.0),
                    end_x=_float_or(body.get("endX"), 0.0),
                    end_y=_float_or(body.get("endY"), 0.0),
                    width=_float_or(body.get("width"), 10.0),
                    locked=bool(body.get("locked", False)),
                )
            )

        elif rec.type == "VIA" and rec.id:
            net_name = str(body.get("netName") or "")
            if net_name:
                nets.add(net_name)
            vias.append(
                PcbVia(
                    record_id=rec.id,
                    net_name=net_name,
                    center_x=_float_or(body.get("centerX"), 0.0),
                    center_y=_float_or(body.get("centerY"), 0.0),
                    hole_diameter=_float_or(body.get("holeDiameter"), 12.0),
                    via_diameter=_float_or(body.get("viaDiameter"), 24.0),
                    locked=bool(body.get("locked", False)),
                )
            )

    for pn in raw_pad_nets:
        pn.designator = comp_id_to_designator.get(pn.component_id)

    return pcb_components, nets, raw_pad_nets, board_outlines, tracks, vias


def load_project(project_dir: Path) -> ProjectModel:
    """加载指定 `.eprj3` 工程目录，返回完整的结构化 `ProjectModel`。"""
    project, _ = load_project_with_pcb_documents(project_dir)
    return project


def load_project_with_pcb_documents(project_dir: Path) -> tuple[ProjectModel, list[Eprj3Document]]:
    """同时返回本次解析的主 PCB 文档，供渲染直接复用。原始文档不存入工程模型。"""
    root = project_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {root}")

    index_files = sorted(root.glob("*.eprj3"))
    if not index_files:
        raise FileNotFoundError(f"目录下未找到 .eprj3 索引文件: {root}")

    index_data = json.loads(index_files[0].read_text(encoding="utf-8-sig"))
    project_name = str(index_data.get("name") or index_files[0].stem)

    sch_files, pcb_files = _select_primary_board_files(root, index_data=index_data)

    all_sch_components: list[SchComponent] = []
    all_nets: set[str] = set()
    conflicts: set[str] = set()
    for sf in sch_files:
        comps, s_nets = _extract_sch_data(sf, conflicts=conflicts)
        all_sch_components.extend(comps)
        all_nets.update(s_nets)

    schematic_nets = sorted(all_nets)
    all_pcb_components: list[PcbComponent] = []
    all_pad_nets: list[PadNetRef] = []
    all_outlines: list[BoardOutline] = []
    all_tracks: list[PcbTrack] = []
    all_vias: list[PcbVia] = []
    primary_docs: list[Eprj3Document] = []
    for pf in pcb_files:
        docs = parse_container_file(pf)
        if pf == pcb_files[0]:
            primary_docs = docs
        p_comps, p_nets, p_pads, p_outlines, p_tracks, p_vias = _extract_pcb_data(docs)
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
        schematic_nets=schematic_nets,
        conflicting_nets=sorted(conflicts),
        pcb_files=pcb_files,
        sch_components=all_sch_components,
        pcb_components=all_pcb_components,
        nets=sorted(all_nets),
        pad_nets=all_pad_nets,
        board_outlines=all_outlines,
        pcb_tracks=all_tracks,
        pcb_vias=all_vias,
    ), primary_docs


def _set_or_insert_comp_attr(
    main_doc: Eprj3Document,
    target_comp_id: str,
    attr_map: dict[str, Eprj3Record],
    attr_key: str,
    new_value: str,
) -> None:
    """在内存文档中更新或插入单条器件 ATTR，并保持相邻 ticket/zIndex 合法。"""
    existing_attr = attr_map.get(attr_key)
    if existing_attr is not None:
        existing_attr.body["value"] = new_value
        existing_attr.raw_line = None
        return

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
    attr_map[attr_key] = new_attr


def update_component_attrs_in_sch(
    project_dir: Path,
    designator: str,
    updates: dict[str, str],
) -> list[Path]:
    """原地原子更新原理图中指定器件的多项属性，同时同步对应嵌入 DEVICE 元数据中缺失条目。"""
    root = project_dir.resolve()
    sch_files, _ = _select_primary_board_files(root)
    modified_files: list[Path] = []

    for sf in sch_files:
        docs = parse_container_file(sf)
        main_doc = _find_main_document(docs, "SCH_PAGE")
        if main_doc is None:
            continue

        attrs_by_parent = _group_attrs_by_parent(main_doc.records)
        # 收集同页所有匹配位号的 Part（兼容多 Part 芯片如 U1A/U1B/U1C/U1D），确保全部同步写回
        target_comp_ids: list[str] = []
        for rec in main_doc.records:
            if rec.type == "COMPONENT" and rec.id and not rec.body_is_empty:
                des_rec = attrs_by_parent.get(rec.id, {}).get("Designator")
                if des_rec and str(des_rec.body.get("value")) == designator:
                    target_comp_ids.append(rec.id)

        if not target_comp_ids:
            continue

        for target_comp_id in target_comp_ids:
            comp_attr_map = attrs_by_parent.setdefault(target_comp_id, {})
            for key, val in updates.items():
                _set_or_insert_comp_attr(main_doc, target_comp_id, comp_attr_map, key, val)

        serialized = serialize_container_documents(docs)
        sf.write_bytes(serialized.encode("utf-8"))
        modified_files.append(sf)

    if not modified_files:
        raise KeyError(f"在工程原理图中未找到器件位号: {designator}")
    return modified_files


def update_component_attr_in_sch(
    project_dir: Path,
    designator: str,
    attr_key: str,
    new_value: str,
) -> list[Path]:
    """原地修改原理图中指定器件的单条属性值（向后兼容接口）。"""
    return update_component_attrs_in_sch(project_dir, designator, {attr_key: new_value})


def move_pcb_component(
    project_dir: Path,
    designator: str,
    dx_mil: float,
    dy_mil: float,
    d_angle: float = 0.0,
) -> list[Path]:
    """在 `.epcb2` 中按增量位移指定位号封装（主要用于危险越界变更演示与回滚验证）。"""
    root = project_dir.resolve()
    _, pcb_files = _select_primary_board_files(root)
    modified: list[Path] = []

    for pf in pcb_files:
        docs = parse_container_file(pf)
        main_doc = _find_main_document(docs, "PCB")
        if main_doc is None:
            continue

        attrs_by_parent = _group_attrs_by_parent(main_doc.records)
        hit = False
        for rec in main_doc.records:
            if rec.type != "COMPONENT" or not rec.id:
                continue
            des_rec = attrs_by_parent.get(rec.id, {}).get("Designator")
            cur_des = str(des_rec.body.get("value")) if des_rec and des_rec.body.get("value") else None
            if cur_des == designator:
                rec.body["x"] = round(float(rec.body.get("x", 0.0)) + dx_mil, 4)
                rec.body["y"] = round(float(rec.body.get("y", 0.0)) + dy_mil, 4)
                if abs(d_angle) > 1e-6:
                    rec.body["angle"] = round((float(rec.body.get("angle", 0.0)) + d_angle) % 360.0, 4)
                rec.raw_line = None
                hit = True
                break

        if hit:
            pf.write_bytes(serialize_container_documents(docs).encode("utf-8"))
            modified.append(pf)

    if not modified:
        raise KeyError(f"在工程 PCB 中未找到器件位号: {designator}")
    return modified


def _stretch_poly_seq(seq: list[Any], delta_w_mil: float, delta_h_mil: float) -> list[Any]:
    """按 EasyEDA 多边形路径指令状态机安全拉伸最大 X/Y 顶点，不破坏 L / ARC 指令与扫掠角。"""
    out = list(seq)
    if not out:
        return out
    if isinstance(out[0], str):
        cmd = out[0].upper()
        if cmd == "R" and len(out) >= 5 and isinstance(out[3], (int, float)) and isinstance(out[4], (int, float)):
            out[3] = round(max(100.0, float(out[3]) + delta_w_mil), 4)
            out[4] = round(max(100.0, float(out[4]) + delta_h_mil), 4)
            return out
        if cmd == "CIRCLE" and len(out) >= 4 and isinstance(out[3], (int, float)):
            out[3] = round(max(50.0, float(out[3]) + max(delta_w_mil, delta_h_mil) / 2.0), 4)
            return out

    coord_pairs: list[tuple[int, int]] = []
    i = 0
    n = len(out)
    while i < n:
        tok = out[i]
        if isinstance(tok, str):
            up = tok.upper()
            if up == "ARC" and i + 3 < n and all(isinstance(v, (int, float)) for v in out[i + 1 : i + 4]):
                # ARC <sweep_deg> <x1> <y1>：跳过扫掠角 out[i+1]，仅记录终点坐标索引
                coord_pairs.append((i + 2, i + 3))
                i += 4
                continue
            i += 1
            continue
        if isinstance(tok, (int, float)) and i + 1 < n and isinstance(out[i + 1], (int, float)):
            coord_pairs.append((i, i + 1))
            i += 2
            continue
        i += 1

    if not coord_pairs:
        return out
    max_x = max(float(out[ix]) for ix, _ in coord_pairs)
    max_y = max(float(out[iy]) for _, iy in coord_pairs)
    for ix, iy in coord_pairs:
        if abs(float(out[ix]) - max_x) < 1e-3:
            out[ix] = round(float(out[ix]) + delta_w_mil, 4)
        if abs(float(out[iy]) - max_y) < 1e-3:
            out[iy] = round(float(out[iy]) + delta_h_mil, 4)
    return out


def resize_board_outline(
    project_dir: Path,
    delta_w_mil: float,
    delta_h_mil: float = 0.0,
) -> list[Path]:
    """在 `.epcb2` 中调整板框轮廓尺寸（主要用于板框破坏越界检验与自动回滚测试）。"""
    root = project_dir.resolve()
    _, pcb_files = _select_primary_board_files(root)
    modified: list[Path] = []

    for pf in pcb_files:
        docs = parse_container_file(pf)
        main_doc = _find_main_document(docs, "PCB")
        if main_doc is None:
            continue

        hit = False
        for rec in main_doc.records:
            if rec.type != "POLY" or rec.body_is_empty:
                continue
            if rec.body.get("polyType") != "BOARD_OUTLINE" and rec.body.get("layerId") != 11:
                continue
            path = list(rec.body.get("path", []))
            if not path:
                continue
            if isinstance(path[0], list):
                path[0] = _stretch_poly_seq(path[0], delta_w_mil, delta_h_mil)
            else:
                path = _stretch_poly_seq(path, delta_w_mil, delta_h_mil)
            rec.body["path"] = path
            rec.raw_line = None
            hit = True
            break

        if hit:
            pf.write_bytes(serialize_container_documents(docs).encode("utf-8"))
            modified.append(pf)

    if not modified:
        raise KeyError("在工程 PCB 中未找到 BOARD_OUTLINE 记录")
    return modified


def widen_pcb_net_tracks(
    project_dir: Path,
    net_name: str,
    target_width_mil: float,
) -> int:
    """在主 `.epcb2` 中将指定网络所有窄于 `target_width_mil` 的未锁定铜皮线段原子加粗至目标线宽。"""
    target_net = net_name.strip().upper()
    if not target_net:
        raise ValueError("网络名不可为空")
    if target_width_mil <= 0.0:
        raise ValueError(f"目标线宽必须大于 0 mil，当前={target_width_mil}")

    root = project_dir.resolve()
    _, pcb_files = _select_primary_board_files(root)
    widened_count = 0

    for pf in pcb_files:
        docs = parse_container_file(pf)
        main_doc = _find_main_document(docs, "PCB")
        if main_doc is None:
            continue

        file_hit = False
        for rec in main_doc.records:
            if rec.type != "LINE" or rec.body_is_empty:
                continue
            if bool(rec.body.get("locked", False)):
                continue
            cur_net = str(rec.body.get("netName") or "").strip().upper()
            if cur_net != target_net:
                continue
            cur_w = float(rec.body.get("width") or 0.0)
            if 0.0 < cur_w < target_width_mil - 1e-4:
                rec.body["width"] = round(float(target_width_mil), 3)
                rec.raw_line = None
                widened_count += 1
                file_hit = True

        if file_hit:
            pf.write_bytes(serialize_container_documents(docs).encode("utf-8"))

    return widened_count
