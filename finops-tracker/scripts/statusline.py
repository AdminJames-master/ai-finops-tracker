#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
statusline.py — Linha de status + captura opcional de custo fiel.

Suporta Claude Code (bloco `cost`) e Cursor CLI (sem `cost` por padrao).
Persiste snapshot em .claude/finops ou .cursor/finops conforme plataforma.

Regra de ouro: nunca quebrar a UI. Sem dependencias externas.
"""

import sys
import os
import json
import datetime as dt


def _safe_get(d, *path, default=None):
    cur = d
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return cur if cur is not None else default


def detect_platform(payload):
    if payload.get("cursor_version") or os.environ.get("CURSOR_VERSION"):
        return "cursor"
    if payload.get("cost") is not None and not payload.get("context_window"):
        return "claude"
    if payload.get("context_window") and payload.get("workspace"):
        return "cursor"
    return "claude"


def project_dir(payload, platform):
    if platform == "cursor":
        roots = payload.get("workspace_roots") or []
        if roots:
            return os.path.abspath(roots[0])
        return (
            _safe_get(payload, "workspace", "current_dir")
            or payload.get("cwd")
            or os.getcwd()
        )
    return (
        os.environ.get("CLAUDE_PROJECT_DIR")
        or _safe_get(payload, "workspace", "project_dir")
        or payload.get("cwd")
        or os.getcwd()
    )


def finops_subdir(platform):
    return ".cursor/finops" if platform == "cursor" else ".claude/finops"


def write_snapshot(payload, platform):
    project = project_dir(payload, platform)
    session_id = payload.get("session_id") or payload.get("conversation_id")
    if not session_id:
        return
    cost = payload.get("cost") or {}
    snap = {
        "session_id": session_id,
        "platform": platform,
        "captured_at": dt.datetime.now().astimezone().isoformat(),
        "model_id": _safe_get(payload, "model", "id") or payload.get("model_id") or payload.get("model"),
        "cost": {
            "total_cost_usd": cost.get("total_cost_usd"),
            "total_duration_ms": cost.get("total_duration_ms"),
            "total_api_duration_ms": cost.get("total_api_duration_ms"),
            "total_lines_added": cost.get("total_lines_added"),
            "total_lines_removed": cost.get("total_lines_removed"),
        },
        "context_window": payload.get("context_window"),
    }
    d = os.path.join(project, finops_subdir(platform), ".snapshots")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{session_id}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False)
    os.replace(tmp, path)


def build_statusline(payload, platform):
    if platform == "cursor":
        model = _safe_get(payload, "model", "display_name") or payload.get("model") or "Cursor"
        pct = _safe_get(payload, "context_window", "used_percentage")
        parts = [str(model)]
        if isinstance(pct, (int, float)):
            parts.append(f"ctx {pct:.0f}%")
        return " | ".join(parts)

    model = _safe_get(payload, "model", "display_name", default="Claude")
    cost = _safe_get(payload, "cost", "total_cost_usd")
    pct = _safe_get(payload, "context_window", "used_percentage")
    parts = [str(model)]
    if isinstance(cost, (int, float)):
        parts.append(f"${cost:.2f}")
    if isinstance(pct, (int, float)):
        parts.append(f"ctx {pct}%")
    return " | ".join(parts)


def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, ValueError):
        payload = {}

    platform = detect_platform(payload)

    try:
        if payload.get("cost"):
            write_snapshot(payload, platform)
    except Exception:  # noqa: BLE001
        pass

    try:
        print(build_statusline(payload, platform))
    except Exception:  # noqa: BLE001
        print("Cursor" if platform == "cursor" else "Claude")
    return 0


if __name__ == "__main__":
    sys.exit(main())
