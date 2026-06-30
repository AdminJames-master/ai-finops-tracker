#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
summarize.py — Gerador de RESUMO SANITIZADO do finops-tracker (B7.07).

Le os relatorios CRUS de sessao (.claude/finops e/ou .cursor/finops) e emite um
resumo AGREGADO e SEM PII: nenhum caminho de maquina, usuario ou diretorio local
sai daqui. Preserva apenas agregados — data, plataforma, modelo, custo, tokens e
numero de sessoes.

Politica (docs/FINOPS.md): o raw fica LOCAL e gitignored; somente este resumo
sanitizado e' versionado (default: docs/finops/summary.{md,json}).

Sanitizacao por construcao:
  - Le SOMENTE campos da allowlist de cada relatorio de sessao (nunca `cwd`,
    `project`, `session_id`, paths, atribuicao ou notas de fidelidade).
  - Nunca ecoa o caminho de entrada (`--input`) na saida.
  - Guarda defensiva: qualquer string emitida que case com padrao de PII vira
    "[redacted]".

Uso:
  python3 summarize.py --input .cursor/finops --input .claude/finops \\
      --out docs/finops --format both
  python3 summarize.py --input <finops_root> --platform cursor --stdout

Sem dependencias externas — apenas stdlib.
"""

import sys
import os
import re
import json
import glob
import datetime as dt

SCHEMA = "finops-summary/1.0"


def _build_pii_regex():
    """Padrao de PII a barrar na SAIDA. Derivado do AMBIENTE (portatil) — nada de
    nome de usuario hardcoded. Cobre caminhos POSIX e Windows, e-mails e o usuario
    corrente, sem vazar quem roda a skill.
    """
    parts = [
        r"/users/",            # macOS
        r"/home/",             # Linux
        r"[a-z]:\\users\\",    # Windows (C:\Users\...)
        r"\\users\\",
        r"\bcwd\b",
        r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}",  # e-mail
    ]
    # nome de usuario corrente + basename do HOME (ex.: /Users/<eu>).
    for cand in (
        os.environ.get("USER"),
        os.environ.get("USERNAME"),
        os.environ.get("LOGNAME"),
        os.path.basename(os.path.expanduser("~")),
    ):
        if cand and cand not in ("", "/", "~") and len(cand) >= 2:
            parts.append(re.escape(cand))
    return re.compile(r"(?i)(" + "|".join(parts) + r")")


_PII_RE = _build_pii_regex()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _scrub(value):
    """Guarda defensiva: redige qualquer string que case com PII."""
    if isinstance(value, str) and _PII_RE.search(value):
        return "[redacted]"
    return value


def _empty_tokens():
    return {f: 0 for f in _TOKEN_FIELDS}


def _add_tokens(dst, src):
    for f in _TOKEN_FIELDS:
        dst[f] += int(src.get(f, 0) or 0)


def _num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _norm_platform(raw):
    p = (raw or "").strip().lower()
    if p in ("cursor", "claude"):
        return p
    return _scrub(p) or "unknown"


def _date_from_path(path, fallback_iso=None):
    # .../<YYYY-MM-DD>/sessions/<file>.json  ->  <YYYY-MM-DD>
    parent = os.path.basename(os.path.dirname(os.path.dirname(path)))
    if _DATE_RE.match(parent):
        return parent
    if fallback_iso and isinstance(fallback_iso, str) and len(fallback_iso) >= 10:
        head = fallback_iso[:10]
        if _DATE_RE.match(head):
            return head
    return "unknown"


def _fmt_tokens(n):
    n = int(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}m"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_cost(v):
    return f"${_num(v):.4f}"


def _tokens_phrase(tk):
    return (
        f"{_fmt_tokens(tk['input_tokens'])} in / "
        f"{_fmt_tokens(tk['output_tokens'])} out / "
        f"{_fmt_tokens(tk['cache_read_tokens'])} cache r / "
        f"{_fmt_tokens(tk['cache_write_tokens'])} cache w"
    )


# --------------------------------------------------------------------------- #
# Coleta (apenas allowlist)
# --------------------------------------------------------------------------- #
def iter_session_files(inputs):
    seen = set()
    for root in inputs:
        root = os.path.expanduser(root)
        if not os.path.isdir(root):
            continue
        for path in glob.glob(os.path.join(root, "*", "sessions", "*.json")):
            ap = os.path.abspath(path)
            if ap not in seen:
                seen.add(ap)
                yield path


def load_session(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def aggregate(inputs, platform_filter="all"):
    totals = {"sessions": 0, "cost_usd": 0.0, **_empty_tokens()}
    by_platform = {}
    by_date = {}      # (date, platform) -> agg
    by_model = {}     # (platform, model) -> agg
    sources_scanned = 0

    for path in iter_session_files(inputs):
        rep = load_session(path)
        if not isinstance(rep, dict) or rep.get("kind") != "session":
            continue
        platform = _norm_platform(rep.get("platform"))
        if platform_filter != "all" and platform != platform_filter:
            continue

        sources_scanned += 1
        date = _date_from_path(path, rep.get("ended_at"))
        cost = _num((rep.get("cost") or {}).get("total_usd"))
        sess_tokens = _empty_tokens()
        _add_tokens(sess_tokens, rep.get("totals") or {})

        # Totais
        totals["sessions"] += 1
        totals["cost_usd"] += cost
        _add_tokens(totals, sess_tokens)

        # Por plataforma
        pslot = by_platform.setdefault(
            platform, {"sessions": 0, "cost_usd": 0.0, **_empty_tokens()}
        )
        pslot["sessions"] += 1
        pslot["cost_usd"] += cost
        _add_tokens(pslot, sess_tokens)

        # Por data x plataforma
        dslot = by_date.setdefault(
            (date, platform), {"sessions": 0, "cost_usd": 0.0, **_empty_tokens()}
        )
        dslot["sessions"] += 1
        dslot["cost_usd"] += cost
        _add_tokens(dslot, sess_tokens)

        # Por modelo (allowlist de campos de uso)
        for raw_model, usage in (rep.get("usage_by_model") or {}).items():
            model = _scrub(str(raw_model)) or "unknown"
            mslot = by_model.setdefault(
                (platform, model),
                {"sessions": 0, "cost_usd": 0.0, **_empty_tokens()},
            )
            mslot["sessions"] += 1
            mslot["cost_usd"] += _num((usage or {}).get("cost_usd"))
            _add_tokens(mslot, usage or {})

    def _round(slot):
        slot = dict(slot)
        slot["cost_usd"] = round(slot["cost_usd"], 4)
        slot["total_tokens"] = sum(slot[f] for f in _TOKEN_FIELDS)
        return slot

    totals = _round(totals)

    dates = [d for (d, _p) in by_date.keys() if d != "unknown"]
    summary = {
        "schema": SCHEMA,
        "generated_at": dt.datetime.now().astimezone().isoformat(),
        "sanitized": True,
        "scope": {
            "platform": platform_filter,
            "sources_scanned": sources_scanned,
            "date_from": min(dates) if dates else None,
            "date_to": max(dates) if dates else None,
        },
        "totals": totals,
        "by_platform": [
            {"platform": p, **_round(slot)}
            for p, slot in sorted(by_platform.items())
        ],
        "by_date": [
            {"date": d, "platform": p, **_round(slot)}
            for (d, p), slot in sorted(by_date.items())
        ],
        "by_model": [
            {"platform": p, "model": m, **_round(slot)}
            for (p, m), slot in sorted(
                by_model.items(), key=lambda kv: kv[1]["cost_usd"], reverse=True
            )
        ],
        "notes": [
            "Resumo AGREGADO e SANITIZADO: sem caminhos de maquina, usuario ou diretorio local.",
            "Custos sao ESTIMADOS (ver fidelity nas fontes); raw fica local e gitignored. Politica: docs/FINOPS.md.",
        ],
    }
    return summary


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def render_markdown(s):
    sc = s["scope"]
    t = s["totals"]
    lines = []
    lines.append("# FinOps — Resumo sanitizado")
    lines.append("")
    lines.append(
        f"Gerado em **{s['generated_at']}** · Plataforma **{sc['platform']}** · "
        f"Janela **{sc.get('date_from') or 'n/d'} → {sc.get('date_to') or 'n/d'}** · "
        f"Fontes lidas: **{sc['sources_scanned']}**"
    )
    lines.append("")
    lines.append("## Totais")
    lines.append("")
    lines.append(f"- Sessoes: **{t['sessions']}**")
    lines.append(f"- Custo estimado: **{_fmt_cost(t['cost_usd'])}** (USD)")
    lines.append(f"- Tokens: **{_fmt_tokens(t['total_tokens'])}** ({_tokens_phrase(t)})")
    lines.append("")

    lines.append("## Por plataforma")
    lines.append("")
    lines.append("| Plataforma | Sessoes | Custo (USD) | Tokens |")
    lines.append("|---|---:|---:|---|")
    for r in s["by_platform"]:
        lines.append(
            f"| {r['platform']} | {r['sessions']} | {_fmt_cost(r['cost_usd'])} | "
            f"{_fmt_tokens(r['total_tokens'])} |"
        )
    lines.append("")

    lines.append("## Por modelo")
    lines.append("")
    lines.append("| Plataforma | Modelo | Sessoes | Custo (USD) | in | out | cache r | cache w |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for r in s["by_model"]:
        lines.append(
            f"| {r['platform']} | {r['model']} | {r['sessions']} | {_fmt_cost(r['cost_usd'])} | "
            f"{_fmt_tokens(r['input_tokens'])} | {_fmt_tokens(r['output_tokens'])} | "
            f"{_fmt_tokens(r['cache_read_tokens'])} | {_fmt_tokens(r['cache_write_tokens'])} |"
        )
    lines.append("")

    lines.append("## Por data")
    lines.append("")
    lines.append("| Data | Plataforma | Sessoes | Custo (USD) | Tokens |")
    lines.append("|---|---|---:|---:|---|")
    for r in s["by_date"]:
        lines.append(
            f"| {r['date']} | {r['platform']} | {r['sessions']} | {_fmt_cost(r['cost_usd'])} | "
            f"{_fmt_tokens(r['total_tokens'])} |"
        )
    lines.append("")
    lines.append("> " + " ".join(s["notes"]))
    lines.append("")
    return "\n".join(lines)


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv):
    opts = {
        "inputs": [],
        "platform": "all",
        "out": "docs/finops",
        "format": "both",
        "name": "summary",
        "stdout": False,
    }
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--input":
            i += 1
            if i < len(argv):
                opts["inputs"].append(argv[i])
        elif a == "--platform":
            i += 1
            opts["platform"] = argv[i] if i < len(argv) else "all"
        elif a == "--out":
            i += 1
            opts["out"] = argv[i] if i < len(argv) else opts["out"]
        elif a == "--format":
            i += 1
            opts["format"] = argv[i] if i < len(argv) else "both"
        elif a == "--name":
            i += 1
            opts["name"] = argv[i] if i < len(argv) else "summary"
        elif a == "--stdout":
            opts["stdout"] = True
        i += 1
    if not opts["inputs"]:
        opts["inputs"] = [".cursor/finops", ".claude/finops"]
    return opts


def main(argv):
    opts = parse_args(argv)
    summary = aggregate(opts["inputs"], opts["platform"])
    md = render_markdown(summary)
    js = json.dumps(summary, ensure_ascii=False, indent=2)

    if opts["stdout"]:
        print(md)
        return 0

    written = []
    if opts["format"] in ("md", "both"):
        p = os.path.join(opts["out"], f"{opts['name']}.md")
        _atomic_write(p, md + "\n" if not md.endswith("\n") else md)
        written.append(p)
    if opts["format"] in ("json", "both"):
        p = os.path.join(opts["out"], f"{opts['name']}.json")
        _atomic_write(p, js + "\n")
        written.append(p)

    n = summary["totals"]["sessions"]
    print(f"finops-summary: {n} sessao(oes) agregada(s). Gravado: {', '.join(written) or '(nada)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
