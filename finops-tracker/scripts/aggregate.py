#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
aggregate.py — Nucleo do finops-tracker (Claude Code + Cursor).

Invocado por hooks (sessionEnd/subagentStop/preCompact/stop) ou render sob demanda.
Suporta --platform claude|cursor|auto.

Sem dependencias externas — apenas stdlib.
"""

import sys
import os
import re
import json
import glob
import hashlib
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
PRICING_PATH = os.path.join(HERE, "..", "references", "pricing.json")

SCHEMA_VERSION = "1.2"
LOW_FIDELITY_FIELDS = ["input_tokens", "output_tokens"]
HEURISTIC_CHARS_PER_TOKEN = 4

# Modelo de estimativa do Cursor (sem /usage fiel). Defaults sobreescrevíveis em
# pricing.json -> _meta.cursor_estimate. Ver references/architecture.md secao "Cursor".
DEFAULT_CURSOR_ESTIMATE = {
    # fracao media do contexto reenviada a cada turno subsequente (cache read).
    "context_resend_factor": 0.85,
    # overhead fixo de sistema/ferramentas nao capturado pelo texto user/assistant.
    "system_overhead_tokens": 1500,
    # quando nao ha thinking medido, assume-se este multiplicador sobre o output visivel.
    "thinking_fallback_ratio": 0.0,
}


# --------------------------------------------------------------------------- #
# Plataforma
# --------------------------------------------------------------------------- #
def detect_platform(payload, explicit=None):
    if explicit and explicit not in ("auto", ""):
        return explicit
    if payload.get("hook_event_name") or payload.get("cursor_version"):
        return "cursor"
    if os.environ.get("CURSOR_VERSION"):
        return "cursor"
    if os.environ.get("CLAUDE_PROJECT_DIR") and not payload.get("conversation_id"):
        return "claude"
    return "cursor" if explicit == "auto" else (explicit or "claude")


def finops_subdir(platform):
    return ".cursor/finops" if platform == "cursor" else ".claude/finops"


def project_dir(payload, platform="claude"):
    if platform == "cursor":
        roots = payload.get("workspace_roots") or []
        if roots:
            return os.path.abspath(roots[0])
        cwd = payload.get("cwd")
        if cwd:
            return os.path.abspath(cwd)
        return os.getcwd()
    return (
        os.environ.get("CLAUDE_PROJECT_DIR")
        or payload.get("cwd")
        or (payload.get("workspace") or {}).get("project_dir")
        or os.getcwd()
    )


def finops_root(payload, platform="claude"):
    root = os.path.join(project_dir(payload, platform), finops_subdir(platform))
    os.makedirs(root, exist_ok=True)
    return root


def session_id_from_payload(payload):
    return (
        payload.get("conversation_id")
        or payload.get("session_id")
        or "unknown"
    )


def sanitize_workspace_path(path):
    abs_path = os.path.abspath(path)
    sanitized = abs_path.replace(os.sep, "-").replace("/", "-")
    return sanitized.lstrip("-")


def resolve_transcript_path(conversation_id, workspace_roots):
    env_path = os.environ.get("CURSOR_TRANSCRIPT_PATH")
    if env_path and os.path.exists(os.path.expanduser(env_path)):
        return os.path.expanduser(env_path)

    if not conversation_id:
        return None

    home_projects = os.path.expanduser("~/.cursor/projects")
    candidates = []

    for root in workspace_roots or []:
        sanitized = sanitize_workspace_path(root)
        nested = os.path.join(
            home_projects, sanitized, "agent-transcripts",
            conversation_id, f"{conversation_id}.jsonl",
        )
        candidates.append(nested)

    for path in candidates:
        if os.path.exists(path):
            return path

    pattern = os.path.join(
        home_projects, "*", "agent-transcripts", conversation_id, f"{conversation_id}.jsonl",
    )
    matches = glob.glob(pattern)
    if matches:
        return max(matches, key=os.path.getmtime)

    flat_pattern = os.path.join(home_projects, "*", "agent-transcripts", f"{conversation_id}.jsonl")
    matches = glob.glob(flat_pattern)
    if matches:
        return max(matches, key=os.path.getmtime)

    return candidates[0] if candidates else None


def derive_agent_id(payload):
    tpath = payload.get("agent_transcript_path")
    if tpath:
        base = os.path.splitext(os.path.basename(tpath))[0]
        if base:
            return base
    raw = f"{payload.get('subagent_type', '')}:{payload.get('task', '')}:{payload.get('duration_ms', '')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def normalize_payload(payload, platform):
    if platform != "cursor":
        return payload
    p = dict(payload)
    p["session_id"] = session_id_from_payload(payload)
    if not p.get("transcript_path"):
        p["transcript_path"] = resolve_transcript_path(
            p["session_id"], payload.get("workspace_roots") or [],
        )
    if payload.get("hook_event_name") == "subagentStop" or payload.get("subagent_type"):
        p["agent_type"] = payload.get("subagent_type") or payload.get("agent_type", "unknown")
        p["agent_id"] = derive_agent_id(payload)
        if not p.get("agent_transcript_path"):
            p["agent_transcript_path"] = payload.get("agent_transcript_path")
    return p


# --------------------------------------------------------------------------- #
# Precos
# --------------------------------------------------------------------------- #
def load_pricing():
    with open(PRICING_PATH, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    meta = data.get("_meta", {})
    return data.get("models", {}), meta


def normalize_model(name, models):
    m = (name or "").lower().strip()
    if not m:
        return "default"
    if m in models:
        return m
    stripped = re.sub(r"-\d{8}$", "", m)
    if stripped in models:
        return stripped
    aliases = {
        "claude-4-opus": "claude-opus-4-6",
        "claude-4-sonnet": "claude-sonnet-4-6",
        "composer-2.5-fast": "composer-2-fast",
        "gpt-5.3-codex": "gpt-5-codex",
        "gpt-5.5-medium": "gpt-5-medium",
    }
    if m in aliases and aliases[m] in models:
        return aliases[m]
    for key in models:
        if key != "default" and (stripped.startswith(key) or m.startswith(key)):
            return key
    return m


def estimate_cost_usd(tokens, model_key, models, meta):
    price = models.get(model_key, models.get("default", {"input": 3.0, "output": 15.0}))
    mult = meta.get("cache_multipliers", {"read": 0.1, "write_5m": 1.25})
    in_p = price["input"] / 1_000_000.0
    out_p = price["output"] / 1_000_000.0
    cr_p = in_p * mult.get("read", 0.1)
    cw_p = in_p * mult.get("write_5m", 1.25)
    return (
        tokens.get("input_tokens", 0) * in_p
        + tokens.get("output_tokens", 0) * out_p
        + tokens.get("cache_read_tokens", 0) * cr_p
        + tokens.get("cache_write_tokens", 0) * cw_p
    )


# --------------------------------------------------------------------------- #
# Live accumulator (Cursor)
# --------------------------------------------------------------------------- #
def live_path(root, session_id):
    return os.path.join(root, ".live", f"{session_id}.json")


def read_live(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def write_live(path, rec):
    _atomic_write(path, rec)


def _empty_live(session_id):
    return {
        "session_id": session_id,
        "compactions": [],
        "turn_count": 0,
        "models": {},
        "text_tokens": {},          # model -> {output_tokens, thinking_tokens} (medidos)
        "context_peak_tokens": 0,   # maior contexto observado (NAO e' custo)
        "context_window_size": None,
        "last_model": None,
    }


def handle_pre_compact(payload, platform):
    """preCompact e' OBSERVACIONAL: registra o tamanho REAL do contexto.

    context_tokens mede o CONTEXTO (janela), nao tokens cobrados. Por isso e'
    guardado em `context_peak_tokens`/`compactions` como sensor de fidelidade e
    alimenta o MODELO de input/cache no fechamento — nunca vira `input_tokens`
    cru (isso inflava o custo de toda sessao compactada).
    """
    root = finops_root(payload, platform)
    session_id = session_id_from_payload(payload)
    path = live_path(root, session_id)
    rec = read_live(path) or _empty_live(session_id)
    rec.setdefault("text_tokens", {})
    model = payload.get("model_id") or payload.get("model") or rec.get("last_model") or "unknown"
    ctx = payload.get("context_tokens") or 0
    rec["compactions"].append({
        "at": dt.datetime.now().astimezone().isoformat(),
        "context_tokens": ctx,
        "context_window_size": payload.get("context_window_size"),
        "trigger": payload.get("trigger"),
        "model": model,
    })
    rec["context_peak_tokens"] = max(rec.get("context_peak_tokens", 0), ctx)
    if payload.get("context_window_size"):
        rec["context_window_size"] = payload.get("context_window_size")
    rec["models"].setdefault(model, _empty_tokens())
    rec["last_model"] = model
    write_live(path, rec)


def handle_agent_response(payload, platform):
    """afterAgentResponse: texto final do assistente -> output_tokens MEDIDO."""
    root = finops_root(payload, platform)
    session_id = session_id_from_payload(payload)
    path = live_path(root, session_id)
    rec = read_live(path) or _empty_live(session_id)
    rec.setdefault("text_tokens", {})
    model = payload.get("model_id") or payload.get("model") or rec.get("last_model") or "unknown"
    toks = _estimate_tokens(payload.get("text") or "")
    slot = rec["text_tokens"].setdefault(model, {"output_tokens": 0, "thinking_tokens": 0})
    slot["output_tokens"] += toks
    rec["models"].setdefault(model, _empty_tokens())
    rec["last_model"] = model
    write_live(path, rec)


def handle_agent_thought(payload, platform):
    """afterAgentThought: texto de raciocinio -> thinking_tokens MEDIDO.

    Captura o que o parser de transcript do Cursor nao ve (a heuristica
    subcontava output ~10-17x por ignorar thinking).
    """
    root = finops_root(payload, platform)
    session_id = session_id_from_payload(payload)
    path = live_path(root, session_id)
    rec = read_live(path) or _empty_live(session_id)
    rec.setdefault("text_tokens", {})
    model = payload.get("model_id") or payload.get("model") or rec.get("last_model") or "unknown"
    toks = _estimate_tokens(payload.get("text") or "")
    slot = rec["text_tokens"].setdefault(model, {"output_tokens": 0, "thinking_tokens": 0})
    slot["thinking_tokens"] += toks
    rec["models"].setdefault(model, _empty_tokens())
    rec["last_model"] = model
    write_live(path, rec)


def handle_turn_stop(payload, platform):
    root = finops_root(payload, platform)
    session_id = session_id_from_payload(payload)
    path = live_path(root, session_id)
    rec = read_live(path) or _empty_live(session_id)
    rec.setdefault("text_tokens", {})
    rec["turn_count"] = rec.get("turn_count", 0) + 1
    model = payload.get("model_id") or payload.get("model")
    if model:
        rec["last_model"] = model
        rec["models"].setdefault(model, _empty_tokens())
    write_live(path, rec)


# --------------------------------------------------------------------------- #
# Parsing do transcript JSONL
# --------------------------------------------------------------------------- #
def _parse_ts(raw):
    if not raw:
        return None
    try:
        return dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def _empty_tokens():
    return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}


def _extract_cursor_text(msg):
    content = (msg or {}).get("content") or []
    parts = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text":
                parts.append(block.get("text") or "")
            elif "text" in block:
                parts.append(str(block["text"]))
        elif isinstance(block, str):
            parts.append(block)
    return "".join(parts)


def _estimate_tokens(text):
    return max(1, len(text) // HEURISTIC_CHARS_PER_TOKEN) if text else 0


def _add_usage(by_model, model, usage):
    slot = by_model.setdefault(model, _empty_tokens())
    slot["input_tokens"] += usage.get("input_tokens", 0) or 0
    slot["output_tokens"] += usage.get("output_tokens", 0) or 0
    slot["cache_read_tokens"] += usage.get("cache_read_input_tokens", usage.get("cache_read_tokens", 0)) or 0
    slot["cache_write_tokens"] += usage.get("cache_creation_input_tokens", usage.get("cache_write_tokens", 0)) or 0


def parse_transcript_claude(path):
    by_model = {}
    seen = set()
    ts_min = ts_max = None
    requests = 0

    if not path or not os.path.exists(os.path.expanduser(path)):
        return {"models": by_model, "started_at": None, "ended_at": None, "request_count": 0, "parse_mode": "empty"}

    with open(os.path.expanduser(path), "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = _parse_ts(obj.get("timestamp"))
            if ts:
                ts_min = ts if ts_min is None or ts < ts_min else ts_min
                ts_max = ts if ts_max is None or ts > ts_max else ts_max

            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message") or {}
            usage = msg.get("usage")
            if not usage:
                continue
            uuid = obj.get("uuid")
            if uuid and uuid in seen:
                continue
            if uuid:
                seen.add(uuid)
            requests += 1
            model = msg.get("model") or "unknown"
            _add_usage(by_model, model, usage)

    return {
        "models": by_model,
        "started_at": ts_min.isoformat() if ts_min else None,
        "ended_at": ts_max.isoformat() if ts_max else None,
        "request_count": requests,
        "parse_mode": "claude_jsonl" if by_model else "claude_jsonl_empty",
    }


def parse_transcript_cursor_native(path):
    by_model = {}
    seen = set()
    ts_min = ts_max = None
    requests = 0

    if not path or not os.path.exists(os.path.expanduser(path)):
        return {"models": by_model, "started_at": None, "ended_at": None, "request_count": 0, "parse_mode": "empty"}

    with open(os.path.expanduser(path), "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = _parse_ts(obj.get("timestamp"))
            if ts:
                ts_min = ts if ts_min is None or ts < ts_min else ts_min
                ts_max = ts if ts_max is None or ts > ts_max else ts_max

            role = obj.get("role")
            msg = obj.get("message") or {}
            usage = msg.get("usage") or obj.get("usage")
            if not usage:
                continue

            dedup = obj.get("uuid") or obj.get("id")
            if dedup and dedup in seen:
                continue
            if dedup:
                seen.add(dedup)

            model = msg.get("model") or obj.get("model") or obj.get("model_id") or "unknown"
            if role in ("assistant", None):
                requests += 1
            _add_usage(by_model, model, usage)

    return {
        "models": by_model,
        "started_at": ts_min.isoformat() if ts_min else None,
        "ended_at": ts_max.isoformat() if ts_max else None,
        "request_count": requests,
        "parse_mode": "cursor_jsonl" if by_model else "cursor_jsonl_empty",
    }


def parse_transcript_heuristic(path, default_model="unknown"):
    by_model = {}
    ts_min = ts_max = None
    requests = 0
    model = default_model

    if not path or not os.path.exists(os.path.expanduser(path)):
        return {"models": by_model, "started_at": None, "ended_at": None, "request_count": 0, "parse_mode": "empty"}

    with open(os.path.expanduser(path), "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = _parse_ts(obj.get("timestamp"))
            if ts:
                ts_min = ts if ts_min is None or ts < ts_min else ts_min
                ts_max = ts if ts_max is None or ts > ts_max else ts_max

            role = obj.get("role")
            if role not in ("user", "assistant"):
                if obj.get("type") == "assistant":
                    role = "assistant"
                elif obj.get("type") == "user":
                    role = "user"
                else:
                    continue

            msg = obj.get("message") or {}
            text = _extract_cursor_text(msg) if msg else ""
            if not text and isinstance(msg, dict) and msg.get("content") is None:
                text = json.dumps(msg, ensure_ascii=False)

            line_model = msg.get("model") or obj.get("model") or obj.get("model_id") or model
            slot = by_model.setdefault(line_model, _empty_tokens())

            if role == "user":
                slot["input_tokens"] += _estimate_tokens(text)
            else:
                slot["output_tokens"] += _estimate_tokens(text)
                requests += 1

    return {
        "models": by_model,
        "started_at": ts_min.isoformat() if ts_min else None,
        "ended_at": ts_max.isoformat() if ts_max else None,
        "request_count": requests,
        "parse_mode": "estimated_heuristic" if by_model else "heuristic_empty",
    }


def _cursor_estimate_cfg(meta):
    cfg = dict(DEFAULT_CURSOR_ESTIMATE)
    cfg.update((meta or {}).get("cursor_estimate", {}) or {})
    return cfg


def refine_cursor_tokens(parsed, live, meta):
    """Reescreve os tokens estimados do Cursor com um modelo AGENTICO.

    O custo de loops agenticos e' dominado por (1) output real, INCLUINDO
    thinking, e (2) input = contexto REENVIADO a cada turno (em maioria cache).
    A heuristica antiga ("soma o texto do usuario uma vez") ignorava ambos e
    subcontava o custo em ~1 ordem de grandeza.

    Sinais usados:
      - output/thinking MEDIDOS via afterAgentResponse/afterAgentThought (live.text_tokens)
      - tamanho REAL do contexto via preCompact (live.context_peak_tokens)
      - turnos via stop (live.turn_count) ou request_count do transcript
    """
    cfg = _cursor_estimate_cfg(meta)
    f = float(cfg.get("context_resend_factor", 0.85))
    overhead = int(cfg.get("system_overhead_tokens", 1500))
    think_fallback = float(cfg.get("thinking_fallback_ratio", 0.0))

    live = live or {}
    text_tokens = live.get("text_tokens") or {}
    heur_models = parsed.get("models") or {}

    # 1) Output por modelo: prefere medido (afterAgentResponse) + thinking medido.
    out_by_model = {}
    in_text_by_model = {}
    models_seen = set(heur_models) | set(text_tokens) | set(live.get("models") or {})
    for m in models_seen:
        h = heur_models.get(m) or _empty_tokens()
        measured = text_tokens.get(m) or {}
        visible = measured.get("output_tokens", 0) or h.get("output_tokens", 0)
        thinking = measured.get("thinking_tokens", 0)
        if not thinking and think_fallback:
            thinking = int(visible * think_fallback)
        out_by_model[m] = visible + thinking
        in_text_by_model[m] = h.get("input_tokens", 0)

    if not models_seen:
        m = live.get("last_model") or "unknown"
        models_seen = {m}
        out_by_model[m] = 0
        in_text_by_model[m] = 0

    total_out = sum(out_by_model.values())
    visible_input = sum(in_text_by_model.values())

    # 2) Contexto unico (U): tudo que se acumulou na janela. context_peak (medido)
    #    e' o piso mais confiavel; senao usa o conteudo textual + overhead fixo.
    content_estimate = visible_input + total_out + overhead
    context_peak = live.get("context_peak_tokens", 0) or 0
    unique_context = max(content_estimate, context_peak, 1)

    # 3) Turnos.
    turns = live.get("turn_count") or parsed.get("request_count") or 1
    turns = max(1, int(turns))

    # 4) Input agentico: cada token entra 1x (fresh) e e' relido nos turnos
    #    seguintes (cache read), atenuado por context_resend_factor.
    input_fresh = unique_context
    cache_read = int(round(unique_context * (turns - 1) * f))

    # 5) Distribui input/cache por participacao no output (sessoes Cursor sao
    #    quase sempre mono-modelo; mantemos breakdown coerente mesmo assim).
    refined = {}
    for m in models_seen:
        share = (out_by_model[m] / total_out) if total_out else (1.0 / len(models_seen))
        refined[m] = {
            "input_tokens": int(round(input_fresh * share)),
            "output_tokens": int(out_by_model[m]),
            "cache_read_tokens": int(round(cache_read * share)),
            "cache_write_tokens": 0,
        }

    parsed["models"] = refined
    parsed["estimate_model"] = {
        "unique_context_tokens": int(unique_context),
        "context_peak_tokens": int(context_peak),
        "turns": turns,
        "context_resend_factor": f,
        "system_overhead_tokens": overhead,
        "thinking_measured": any(
            (text_tokens.get(m) or {}).get("thinking_tokens") for m in text_tokens
        ),
    }
    return parsed


def parse_transcript(path, hook_model=None, live_data=None, platform="auto", meta=None):
    default_model = hook_model or (live_data or {}).get("last_model") or "unknown"

    claude = parse_transcript_claude(path)
    if claude["models"]:
        parsed = claude
        cost_hint = "estimated_jsonl"
        native_usage = True
    else:
        native = parse_transcript_cursor_native(path)
        if native["models"]:
            parsed = native
            cost_hint = "estimated_jsonl"
            native_usage = True
        else:
            parsed = parse_transcript_heuristic(path, default_model=default_model)
            cost_hint = "estimated_heuristic"
            native_usage = False

    # turn_count do accumulator preenche request_count quando o transcript nao tem.
    if live_data and live_data.get("turn_count") and not parsed.get("request_count"):
        parsed["request_count"] = live_data["turn_count"]

    # Sem usage nativo (caso comum no Cursor): aplica o modelo agentico fiel.
    if not native_usage and platform == "cursor":
        parsed = refine_cursor_tokens(parsed, live_data, meta)
        cost_hint = "estimated_model"

    parsed["cost_source_hint"] = cost_hint
    return parsed


def build_usage_by_model(parsed, models, meta, authoritative_total=None):
    cost_hint = parsed.get("cost_source_hint") or "estimated"
    raw = {}
    for raw_model, toks in parsed["models"].items():
        key = normalize_model(raw_model, models)
        raw[raw_model] = {
            "key": key,
            "tokens": toks,
            "raw_cost": estimate_cost_usd(toks, key, models, meta),
        }
    raw_total = sum(v["raw_cost"] for v in raw.values())

    reconciled = authoritative_total is not None and raw_total > 0
    factor = (authoritative_total / raw_total) if reconciled else 1.0

    out = {}
    for raw_model, v in raw.items():
        cost = v["raw_cost"] * factor
        src = "reconciled" if reconciled else cost_hint
        out[raw_model] = {
            "input_tokens": v["tokens"]["input_tokens"],
            "output_tokens": v["tokens"]["output_tokens"],
            "cache_read_tokens": v["tokens"]["cache_read_tokens"],
            "cache_write_tokens": v["tokens"]["cache_write_tokens"],
            "cost_usd": round(cost, 4),
            "cost_source": src,
            "low_fidelity_tokens": LOW_FIDELITY_FIELDS,
            "pricing_key": v["key"],
        }
    return out, round(raw_total, 4)


def totals_from_usage(usage_by_model):
    t = {"input_tokens": 0, "output_tokens": 0,
         "cache_read_tokens": 0, "cache_write_tokens": 0}
    for m in usage_by_model.values():
        for k in t:
            t[k] += m.get(k, 0)
    t["total_tokens"] = sum(t.values())
    return t


def _today(ended_at=None):
    ts = _parse_ts(ended_at)
    d = ts.astimezone() if ts else dt.datetime.now()
    return d.strftime("%Y-%m-%d")


def _atomic_write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def read_snapshot(root, session_id):
    p = os.path.join(root, ".snapshots", f"{session_id}.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
    return None


# --------------------------------------------------------------------------- #
# Ciclos
# --------------------------------------------------------------------------- #
DEFAULT_CYCLE = "uncycled"


def current_cycle_path(root):
    return os.path.join(root, "current_cycle.json")


def read_current_cycle(root):
    p = current_cycle_path(root)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            return (d.get("id") or DEFAULT_CYCLE), d
        except (OSError, json.JSONDecodeError):
            pass
    return DEFAULT_CYCLE, None


def cycle_manifest_path(root, cycle_id):
    return os.path.join(root, "cycles", cycle_id, "cycle.json")


def read_cycle_manifest(root, cycle_id):
    p = cycle_manifest_path(root, cycle_id)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
    return None


def write_cycle_manifest(root, cycle_id, man):
    os.makedirs(os.path.join(root, "cycles", cycle_id), exist_ok=True)
    _atomic_write(cycle_manifest_path(root, cycle_id), man)


def set_current_cycle(root, cycle_id, label=None):
    os.makedirs(root, exist_ok=True)
    now = dt.datetime.now().astimezone().isoformat()
    meta = {"id": cycle_id, "label": label or cycle_id, "status": "active", "started_at": now}
    _atomic_write(current_cycle_path(root), meta)
    man = read_cycle_manifest(root, cycle_id) or {}
    man["cycle_id"] = cycle_id
    man["label"] = label or man.get("label") or cycle_id
    man.setdefault("started_at", now)
    man["status"] = "active"
    man.setdefault("sessions", [])
    write_cycle_manifest(root, cycle_id, man)
    return meta


def end_current_cycle(root):
    cid, meta = read_current_cycle(root)
    now = dt.datetime.now().astimezone().isoformat()
    if meta:
        meta["status"] = "closed"
        meta["ended_at"] = now
        _atomic_write(current_cycle_path(root), meta)
    man = read_cycle_manifest(root, cid)
    if man:
        man["status"] = "closed"
        man["ended_at"] = now
        write_cycle_manifest(root, cid, man)
    return cid


def _empty_cycle_totals():
    return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
            "cache_write_tokens": 0, "total_tokens": 0, "cost_usd": 0.0}


def _accumulate_report(rep, totals, by_model):
    """Soma um relatorio (sessao OU subagente) nos agregados do ciclo."""
    c = rep.get("cost") or {}
    totals["cost_usd"] += c.get("total_usd") or 0
    t = rep.get("totals") or {}
    for k in ("input_tokens", "output_tokens", "cache_read_tokens",
              "cache_write_tokens", "total_tokens"):
        totals[k] += t.get(k, 0) or 0
    for m, u in (rep.get("usage_by_model") or {}).items():
        slot = by_model.setdefault(m, {"input_tokens": 0, "output_tokens": 0,
                                       "cache_read_tokens": 0, "cache_write_tokens": 0,
                                       "cost_usd": 0.0})
        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
            slot[k] += u.get(k, 0) or 0
        slot["cost_usd"] += u.get("cost_usd", 0) or 0
    return c.get("fidelity") != "authoritative"


def rebuild_cycle(root, cycle_id):
    """Recomputo COMPLETO (idempotente) varrendo sessoes E subagentes do ciclo.

    Subagentes entram no total do ciclo (antes eram ignorados -> subfaturamento).
    O custo de subagente NAO esta embutido no total da sessao (transcript
    separado), por isso e' somado aqui explicitamente e exposto em `subagents`.
    """
    sessions = []
    subagents = []
    totals = _empty_cycle_totals()
    sub_totals = _empty_cycle_totals()
    by_model = {}
    estimated = False

    for p in glob.glob(os.path.join(root, "*", "sessions", "*.json")):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                rep = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        if rep.get("cycle") != cycle_id:
            continue
        sid = rep.get("session_id")
        if sid and sid not in sessions:
            sessions.append(sid)
        estimated = _accumulate_report(rep, totals, by_model) or estimated

    for p in glob.glob(os.path.join(root, "*", "subagents", "*.json")):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                rep = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        if rep.get("cycle") != cycle_id:
            continue
        rid = f"{rep.get('session_id')}__{rep.get('agent_id')}"
        if rid in subagents:
            continue
        subagents.append(rid)
        estimated = _accumulate_report(rep, sub_totals, by_model) or estimated

    # soma subagentes ao total do ciclo
    for k in totals:
        totals[k] += sub_totals[k]

    totals["cost_usd"] = round(totals["cost_usd"], 4)
    sub_totals["cost_usd"] = round(sub_totals["cost_usd"], 4)
    for m in by_model:
        by_model[m]["cost_usd"] = round(by_model[m]["cost_usd"], 4)

    man = read_cycle_manifest(root, cycle_id) or {
        "cycle_id": cycle_id, "label": cycle_id, "status": "active", "started_at": None}
    man["cycle_id"] = cycle_id
    man["sessions"] = sessions
    man["session_count"] = len(sessions)
    man["subagent_count"] = len(subagents)
    man["totals"] = totals
    man["subagents_total"] = sub_totals
    man["by_model"] = by_model
    man["cost_fidelity"] = "authoritative" if not estimated else "mixed_or_estimated"
    man["updated_at"] = dt.datetime.now().astimezone().isoformat()
    write_cycle_manifest(root, cycle_id, man)
    return man


def update_cycle_with_report(root, cycle_id, report):
    """Atualizacao INCREMENTAL (O(1)) no caminho do hook — evita reler todas as
    sessoes a cada sessionEnd (que era O(n) e degradava projetos longos).

    Idempotente por `session_id`: se a sessao ja foi contabilizada, faz um
    recomputo completo (resume/reprocesso muda numeros) para nao divergir.
    """
    man = read_cycle_manifest(root, cycle_id)
    sid = report.get("session_id")
    if not man or "totals" not in man:
        return rebuild_cycle(root, cycle_id)
    if sid in (man.get("sessions") or []):
        # sessao reprocessada: recomputa completo (raro, mantem exatidao).
        return rebuild_cycle(root, cycle_id)

    totals = man.get("totals") or _empty_cycle_totals()
    by_model = man.get("by_model") or {}
    estimated = _accumulate_report(report, totals, by_model)
    totals["cost_usd"] = round(totals["cost_usd"], 4)
    for m in by_model:
        by_model[m]["cost_usd"] = round(by_model[m]["cost_usd"], 4)

    man["sessions"] = (man.get("sessions") or []) + [sid] if sid else man.get("sessions", [])
    man["session_count"] = len(man.get("sessions") or [])
    man["totals"] = totals
    man["by_model"] = by_model
    if estimated or man.get("cost_fidelity") != "authoritative":
        man["cost_fidelity"] = "mixed_or_estimated" if estimated else man.get("cost_fidelity", "authoritative")
    man["updated_at"] = dt.datetime.now().astimezone().isoformat()
    write_cycle_manifest(root, cycle_id, man)
    return man


# --------------------------------------------------------------------------- #
# Observabilidade (falhas nunca quebram a sessao, mas nao podem ser invisiveis)
# --------------------------------------------------------------------------- #
def diagnostics_dir(root):
    d = os.path.join(root, ".diagnostics")
    os.makedirs(d, exist_ok=True)
    return d


def log_error(root, context, exc):
    try:
        line = {
            "at": dt.datetime.now().astimezone().isoformat(),
            "context": context,
            "error": f"{type(exc).__name__}: {exc}",
        }
        with open(os.path.join(diagnostics_dir(root), "errors.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def record_health(root, report):
    """Heartbeat por sessao: detecta 'capturando mas sem custo/sem tokens'."""
    try:
        cost = (report.get("cost") or {}).get("total_usd")
        tokens = (report.get("totals") or {}).get("total_tokens") or 0
        path = os.path.join(diagnostics_dir(root), "health.json")
        h = {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    h = json.load(fh)
            except (OSError, json.JSONDecodeError):
                h = {}
        h["last_session_at"] = report.get("ended_at")
        h["sessions_recorded"] = h.get("sessions_recorded", 0) + 1
        if not cost or tokens == 0:
            h["sessions_without_data"] = h.get("sessions_without_data", 0) + 1
        h["last_parse_mode"] = report.get("parse_mode")
        h["last_cost_source"] = (report.get("cost") or {}).get("source")
        _atomic_write(path, h)
    except OSError:
        pass


def render_doctor(root, platform):
    subdir = finops_subdir(platform)
    lines = [f"finops doctor — {subdir}", ""]
    health_path = os.path.join(root, ".diagnostics", "health.json")
    if os.path.exists(health_path):
        try:
            with open(health_path, "r", encoding="utf-8") as fh:
                h = json.load(fh)
            rec = h.get("sessions_recorded", 0)
            nod = h.get("sessions_without_data", 0)
            lines.append(f"  Sessoes gravadas:        {rec}")
            lines.append(f"  Sessoes sem custo/tokens: {nod}" + ("  <-- verifique captura" if nod else ""))
            lines.append(f"  Ultima sessao:           {h.get('last_session_at', 'n/d')}")
            lines.append(f"  Ultimo parse_mode:       {h.get('last_parse_mode', 'n/d')}")
            lines.append(f"  Ultima cost.source:      {h.get('last_cost_source', 'n/d')}")
        except (OSError, json.JSONDecodeError):
            lines.append("  (health.json ilegivel)")
    else:
        lines.append("  Sem heartbeat ainda — nenhuma sessao consolidada.")
    err_path = os.path.join(root, ".diagnostics", "errors.log")
    if os.path.exists(err_path):
        try:
            with open(err_path, "r", encoding="utf-8") as fh:
                errs = [l for l in fh if l.strip()]
            lines.append("")
            lines.append(f"  Erros registrados: {len(errs)} (ultimos 3):")
            for l in errs[-3:]:
                try:
                    e = json.loads(l)
                    lines.append(f"    [{e.get('at', '?')}] {e.get('context', '?')}: {e.get('error', '?')}")
                except json.JSONDecodeError:
                    continue
        except OSError:
            pass
    else:
        lines.append("")
        lines.append("  Nenhum erro registrado.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Eventos
# --------------------------------------------------------------------------- #
def handle_subagent_stop(payload, models, meta, platform):
    payload = normalize_payload(payload, platform)
    root = finops_root(payload, platform)
    session_id = payload.get("session_id", "unknown")
    agent_id = payload.get("agent_id", "unknown")
    agent_type = payload.get("agent_type", "unknown")
    tpath = payload.get("agent_transcript_path") or payload.get("transcript_path")
    hook_model = payload.get("subagent_model") or payload.get("model_id") or payload.get("model")

    parsed = parse_transcript(tpath, hook_model=hook_model, platform=platform, meta=meta)
    usage, raw_total = build_usage_by_model(parsed, models, meta, authoritative_total=None)
    totals = totals_from_usage(usage)
    source = parsed.get("cost_source_hint") or "estimated_jsonl"

    cycle_id, _ = read_current_cycle(root)
    record = {
        "schema_version": SCHEMA_VERSION,
        "kind": "subagent",
        "platform": platform,
        "session_id": session_id,
        "agent_id": agent_id,
        "agent_type": agent_type,
        "cycle": cycle_id,
        "project": os.path.basename(project_dir(payload, platform)),
        "started_at": parsed["started_at"],
        "ended_at": parsed["ended_at"],
        "request_count": parsed["request_count"],
        "parse_mode": parsed.get("parse_mode"),
        "estimate_model": parsed.get("estimate_model"),
        "cost": {
            "total_usd": raw_total,
            "source": source,
            "fidelity": "estimated",
        },
        "usage_by_model": usage,
        "totals": totals,
    }
    day = _today(parsed["ended_at"])
    out = os.path.join(root, day, "subagents", f"{session_id}__{agent_id}.json")
    _atomic_write(out, record)
    append_ledger(root, record)
    return out


def handle_session_end(payload, models, meta, platform):
    payload = normalize_payload(payload, platform)
    root = finops_root(payload, platform)
    session_id = payload.get("session_id", "unknown")
    tpath = payload.get("transcript_path")
    hook_model = payload.get("model_id") or payload.get("model")
    live = read_live(live_path(root, session_id))

    parsed = parse_transcript(tpath, hook_model=hook_model, live_data=live, platform=platform, meta=meta)
    snap = read_snapshot(root, session_id)

    cost_block = {"total_usd": None, "source": parsed.get("cost_source_hint") or "estimated_jsonl", "fidelity": "estimated"}
    duration = {"api_ms": None, "wall_ms": payload.get("duration_ms")}
    code_changes = {"lines_added": None, "lines_removed": None}
    authoritative_total = None

    if snap and isinstance(snap.get("cost"), dict):
        c = snap["cost"]
        authoritative_total = c.get("total_cost_usd")
        if authoritative_total is not None:
            cost_block = {
                "total_usd": authoritative_total,
                "source": "statusline",
                "fidelity": "authoritative",
            }
            duration = {
                "api_ms": c.get("total_api_duration_ms"),
                "wall_ms": c.get("total_duration_ms"),
            }
            code_changes = {
                "lines_added": c.get("total_lines_added"),
                "lines_removed": c.get("total_lines_removed"),
            }

    usage, raw_total = build_usage_by_model(parsed, models, meta, authoritative_total)
    if cost_block["total_usd"] is None:
        cost_block["total_usd"] = raw_total
    totals = totals_from_usage(usage)

    attribution = collect_subagent_attribution(root, session_id, cost_block["total_usd"])
    cycle_id, _ = read_current_cycle(root)

    fidelity_note = (
        "Cursor: custo estimado via transcript/heuristica + accumulator preCompact/stop. "
        "input/output sao baixa fidelidade. Custo autoritativo apenas com snapshot statusLine."
        if platform == "cursor"
        else "cache_read/cache_write precisos; input/output baixa fidelidade (JSONL). "
             "Custo total autoritativo quando source=statusline."
    )

    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "session",
        "platform": platform,
        "session_id": session_id,
        "cycle": cycle_id,
        "project": os.path.basename(project_dir(payload, platform)),
        "cwd": project_dir(payload, platform),
        "started_at": parsed["started_at"],
        "ended_at": parsed["ended_at"] or dt.datetime.now().astimezone().isoformat(),
        "end_reason": payload.get("reason") or payload.get("source"),
        "request_count": parsed["request_count"] or (live or {}).get("turn_count", 0),
        "parse_mode": parsed.get("parse_mode"),
        "estimate_model": parsed.get("estimate_model"),
        "context_peak_tokens": (live or {}).get("context_peak_tokens", 0),
        "cost": cost_block,
        "duration": duration,
        "code_changes": code_changes,
        "usage_by_model": usage,
        "attribution": attribution,
        "totals": totals,
        "fidelity_note": fidelity_note,
    }

    day = _today(report["ended_at"])
    out = os.path.join(root, day, "sessions", f"{session_id}.json")
    _atomic_write(out, report)
    append_ledger(root, report)
    update_cycle_with_report(root, cycle_id, report)
    record_health(root, report)

    live_p = live_path(root, session_id)
    if os.path.exists(live_p):
        try:
            os.remove(live_p)
        except OSError:
            pass
    return out


def collect_subagent_attribution(root, session_id, session_total):
    by_type = {}
    pattern = os.path.join(root, "*", "subagents", f"{session_id}__*.json")
    for p in glob.glob(pattern):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        atype = rec.get("agent_type", "unknown")
        slot = by_type.setdefault(atype, {"agent_type": atype, "cost_usd": 0.0, "count": 0})
        slot["cost_usd"] += (rec.get("cost") or {}).get("total_usd", 0) or 0
        slot["count"] += 1
    items = []
    for slot in by_type.values():
        slot["cost_usd"] = round(slot["cost_usd"], 4)
        if session_total:
            slot["share"] = round(slot["cost_usd"] / session_total, 4)
        items.append(slot)
    items.sort(key=lambda x: x["cost_usd"], reverse=True)
    sub_total = round(sum(s["cost_usd"] for s in items), 4)
    return {"subagents": items,
            "subagents_total_usd": sub_total,
            "note": ("Custo de subagente tem transcript proprio e NAO esta embutido no "
                     "total da sessao; por isso entra somado nos rollups de ciclo/semana. "
                     "'share' e' relativo ao total da sessao (pode passar de 100%). "
                     "skills/plugins nao sao resolviveis localmente.")}


def append_ledger(root, report):
    kind = report.get("kind", "session")
    sid = report.get("session_id")
    rid = sid if kind == "session" else f"{sid}__{report.get('agent_id', 'unknown')}"
    line = {
        "date": _today(report.get("ended_at")),
        "kind": kind,
        "id": rid,
        "session_id": sid,
        "agent_type": report.get("agent_type"),
        "cycle": report.get("cycle"),
        "project": report.get("project"),
        "platform": report.get("platform"),
        "total_usd": (report.get("cost") or {}).get("total_usd"),
        "cost_source": (report.get("cost") or {}).get("source"),
        "total_tokens": (report.get("totals") or {}).get("total_tokens"),
    }
    p = os.path.join(root, "ledger.jsonl")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def _fmt_tokens(n):
    n = n or 0
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}m"
    if n >= 1_000:
        return f"{n/1_000:.1f}k"
    return str(int(n))


def _fmt_dur(ms):
    if not ms:
        return "--"
    s = int(ms // 1000)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h}h")
    if m or h:
        parts.append(f"{m}m")
    parts.append(f"{sec}s")
    return " ".join(parts)


def render_session(report):
    c = report.get("cost") or {}
    d = report.get("duration") or {}
    cc = report.get("code_changes") or {}
    lines = []
    lines.append(f"Session ({report.get('platform', 'n/d')})")
    lines.append("")
    flag = "" if c.get("fidelity") == "authoritative" else f"  (estimado — {c.get('source', '?')})"
    total = c.get("total_usd")
    lines.append(f"  Total cost:            ${total:.2f}{flag}" if isinstance(total, (int, float)) else f"  Total cost:            n/d{flag}")
    lines.append(f"  Total duration (API):  {_fmt_dur(d.get('api_ms'))}")
    lines.append(f"  Total duration (wall): {_fmt_dur(d.get('wall_ms'))}")
    la, lr = cc.get("lines_added"), cc.get("lines_removed")
    if la is not None or lr is not None:
        lines.append(f"  Total code changes:    {la or 0} lines added, {lr or 0} lines removed")
    if report.get("parse_mode"):
        lines.append(f"  Parse mode:            {report['parse_mode']}")
    em = report.get("estimate_model")
    if em:
        lines.append(
            f"  Estimate model:        ctx~{_fmt_tokens(em.get('unique_context_tokens'))}"
            f" x {em.get('turns')} turns, resend {em.get('context_resend_factor')}"
            f"{', thinking medido' if em.get('thinking_measured') else ''}"
        )
    lines.append("  Usage by model:")
    for model, u in sorted(report.get("usage_by_model", {}).items(),
                           key=lambda kv: kv[1].get("cost_usd", 0), reverse=True):
        lines.append(
            f"    {model}:  {_fmt_tokens(u['input_tokens'])} input, "
            f"{_fmt_tokens(u['output_tokens'])} output, "
            f"{_fmt_tokens(u['cache_read_tokens'])} cache read, "
            f"{_fmt_tokens(u['cache_write_tokens'])} cache write "
            f"(${u['cost_usd']:.2f})"
        )
    attr = (report.get("attribution") or {}).get("subagents") or []
    if attr:
        lines.append("")
        lines.append("  Attribution by subagent:")
        for a in attr:
            share = f" — {a['share']*100:.0f}%" if a.get("share") is not None else ""
            lines.append(f"    {a['agent_type']}: ${a['cost_usd']:.2f}{share} ({a['count']}x)")
    lines.append("")
    lines.append(f"  * {report.get('fidelity_note', '')}")
    return "\n".join(lines)


def find_latest_session(root, session_id=None):
    pattern = os.path.join(root, "*", "sessions", "*.json")
    files = glob.glob(pattern)
    if session_id:
        files = [f for f in files if os.path.basename(f) == f"{session_id}.json"]
    if not files:
        return None
    files.sort(key=os.path.getmtime, reverse=True)
    with open(files[0], "r", encoding="utf-8") as fh:
        return json.load(fh)


def render_week(root, platform):
    p = os.path.join(root, "ledger.jsonl")
    subdir = finops_subdir(platform)
    if not os.path.exists(p):
        return f"Sem ledger ainda ({subdir}/ledger.jsonl)."
    cutoff = (dt.datetime.now() - dt.timedelta(days=7)).strftime("%Y-%m-%d")
    latest = {}
    with open(p, "r", encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            # dedup por id estavel (sessao OU subagente); ultimo vence.
            rid = rec.get("id") or rec.get("session_id")
            latest[rid] = rec
    total = 0.0
    sub_total = 0.0
    by_day = {}
    sessions = 0
    subagents = 0
    for rec in latest.values():
        if (rec.get("date") or "") < cutoff:
            continue
        v = rec.get("total_usd") or 0
        total += v
        by_day[rec["date"]] = by_day.get(rec["date"], 0) + v
        if rec.get("kind") == "subagent":
            subagents += 1
            sub_total += v
        else:
            sessions += 1
    out = ["Current week (rolling 7d)", "",
           f"  Sessions: {sessions}  (+{subagents} subagents)",
           f"  Total: ${total:.2f}  (incl. ${sub_total:.2f} de subagentes)", ""]
    for day in sorted(by_day):
        out.append(f"    {day}: ${by_day[day]:.2f}")
    out.append("")
    out.append("  * Cursor: custo ESTIMADO (modelo agentico). Use como tendencia, nao fatura.")
    return "\n".join(out)


def render_cycle(root, cycle_id=None):
    if cycle_id is None:
        cycle_id, _ = read_current_cycle(root)
    man = read_cycle_manifest(root, cycle_id) or rebuild_cycle(root, cycle_id)
    if not man or not man.get("sessions"):
        return f"Ciclo '{cycle_id}' sem sessoes registradas."
    t = man.get("totals", {})
    st = man.get("subagents_total", {})
    lines = [f"Cycle: {man.get('label', cycle_id)}  [{man.get('status', '?')}]", ""]
    lines.append(f"  Sessions: {man.get('session_count', 0)}  (+{man.get('subagent_count', 0)} subagents)")
    flag = "" if man.get("cost_fidelity") == "authoritative" else "  (estimado/misto)"
    lines.append(f"  Total cost:  ${t.get('cost_usd', 0):.2f}{flag}")
    if st.get("cost_usd"):
        lines.append(f"    dos quais subagentes: ${st.get('cost_usd', 0):.2f}")
    lines.append("  Usage by model:")
    for model, u in sorted(man.get("by_model", {}).items(),
                           key=lambda kv: kv[1].get("cost_usd", 0), reverse=True):
        lines.append(
            f"    {model}:  {_fmt_tokens(u['input_tokens'])} input, "
            f"{_fmt_tokens(u['output_tokens'])} output, "
            f"{_fmt_tokens(u['cache_read_tokens'])} cache read, "
            f"{_fmt_tokens(u['cache_write_tokens'])} cache write "
            f"(${u['cost_usd']:.2f})"
        )
    lines.append("")
    lines.append("  * input/output baixa fidelidade; custo autoritativo apenas com statusLine.")
    return "\n".join(lines)


def read_stdin_json():
    try:
        data = sys.stdin.read()
        return json.loads(data) if data.strip() else {}
    except (json.JSONDecodeError, ValueError):
        return {}


def main(argv):
    models, meta = load_pricing()

    event = None
    platform = "auto"
    render = False
    render_target = None
    render_wk = False
    render_cyc = False
    render_cyc_id = None
    cycle_start = None
    cycle_label = None
    cycle_end = False
    cycle_current = False
    doctor = False
    rebuild_cyc = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--event":
            i += 1
            event = argv[i] if i < len(argv) else None
        elif a == "--platform":
            i += 1
            platform = argv[i] if i < len(argv) else "auto"
        elif a == "--render":
            render = True
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                render_target = argv[i]
        elif a == "--render-week":
            render_wk = True
        elif a == "--render-cycle":
            render_cyc = True
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                render_cyc_id = argv[i]
        elif a == "--doctor":
            doctor = True
        elif a == "--rebuild-cycle":
            rebuild_cyc = "__current__"
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                i += 1
                rebuild_cyc = argv[i]
        elif a == "--cycle-start":
            i += 1
            cycle_start = argv[i] if i < len(argv) else None
        elif a == "--label":
            i += 1
            cycle_label = argv[i] if i < len(argv) else None
        elif a == "--cycle-end":
            cycle_end = True
        elif a == "--cycle-current":
            cycle_current = True
        i += 1

    resolved_platform = detect_platform({}, platform)

    if doctor:
        root = finops_root({}, resolved_platform)
        print(render_doctor(root, resolved_platform))
        return 0

    if rebuild_cyc is not None:
        root = finops_root({}, resolved_platform)
        cid = rebuild_cyc
        if cid == "__current__":
            cid, _ = read_current_cycle(root)
        man = rebuild_cycle(root, cid)
        print(f"Ciclo recomputado: {cid} ({man.get('session_count', 0)} sessoes, "
              f"{man.get('subagent_count', 0)} subagentes)")
        return 0

    if cycle_start or cycle_end or cycle_current:
        root = finops_root({}, resolved_platform)
        if cycle_start:
            meta_c = set_current_cycle(root, cycle_start, cycle_label)
            print(f"Ciclo ativo: {meta_c['id']} ({meta_c['label']})")
        elif cycle_end:
            cid = end_current_cycle(root)
            print(f"Ciclo encerrado: {cid}")
        elif cycle_current:
            cid, m = read_current_cycle(root)
            label = (m or {}).get("label", cid)
            status = (m or {}).get("status", "n/d")
            print(f"Ciclo atual: {cid} ({label}) [{status}]")
        return 0

    if render or render_wk or render_cyc:
        root = finops_root({}, resolved_platform)
        if render_wk:
            print(render_week(root, resolved_platform))
            return 0
        if render_cyc:
            print(render_cycle(root, render_cyc_id))
            return 0
        rep = find_latest_session(root, render_target)
        subdir = finops_subdir(resolved_platform)
        if not rep:
            print(f"Nenhum relatorio de sessao encontrado em {subdir}/.")
            return 0
        print(render_session(rep))
        return 0

    payload = read_stdin_json()
    resolved_platform = detect_platform(payload, platform)
    try:
        if event == "subagent_stop":
            handle_subagent_stop(payload, models, meta, resolved_platform)
        elif event == "session_end":
            handle_session_end(payload, models, meta, resolved_platform)
        elif event == "pre_compact":
            handle_pre_compact(payload, resolved_platform)
        elif event == "turn_stop":
            handle_turn_stop(payload, resolved_platform)
        elif event == "agent_response":
            handle_agent_response(payload, resolved_platform)
        elif event == "agent_thought":
            handle_agent_thought(payload, resolved_platform)
    except Exception as exc:  # noqa: BLE001
        # Invariante: hook nunca quebra a sessao (exit 0). Mas a falha NAO pode
        # ser invisivel — registra em .diagnostics/errors.log (ver --doctor).
        sys.stderr.write(f"[finops-tracker] erro nao-fatal: {exc}\n")
        try:
            log_error(finops_root(payload, resolved_platform), f"event={event}", exc)
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
