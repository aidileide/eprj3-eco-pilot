"""静态原理图归属和桌面 PCB 目标共用同一套身份判定。"""
from typing import Any


def match_pcb(stem: str, metadata: Any) -> dict | None:
    if not isinstance(metadata, dict) or not stem:
        return None
    by_id, by_title = [], []
    for entry in metadata.values():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("uuid") or "").strip() == stem:
            by_id.append(entry)
        if str(entry.get("title") or entry.get("name") or "").strip() == stem:
            by_title.append(entry)
    matches = by_id or by_title
    if len(matches) > 1:
        raise ValueError("多份 PCB 的 UUID 或标题相同，无法确认目标")
    return matches[0] if matches else None
