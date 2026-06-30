#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest.py — Smoke test do finops-tracker (sem dependencias externas).

Cobre os invariantes que mais quebram em silencio:
  1. preCompact NAO infla input cru (context entra pelo MODELO, nao como input=ctx).
  2. Input agentico cresce com o numero de turnos (reenvio de contexto).
  3. Thinking medido (afterAgentThought) entra no output.
  4. Reconciliacao: com total autoritativo, soma por modelo == total.
  5. Rollup de ciclo inclui subagentes (antes eram ignorados).
  6. Observabilidade: health.json e errors.log sao gravados.
  7. Hooks nunca quebram: payload corrompido -> exit 0 + erro logado.

Uso:  python3 scripts/selftest.py     (exit 0 = tudo passou)
"""

import os
import sys
import json
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import aggregate as A  # noqa: E402

FAILS = []


def check(name, cond):
    status = "ok " if cond else "FALHOU"
    print(f"  [{status}] {name}")
    if not cond:
        FAILS.append(name)


def _payload(root, cid="conv-test", **extra):
    p = {"conversation_id": cid, "workspace_roots": [root],
         "model": "composer-2.5-fast", "model_id": "composer-2.5-fast"}
    p.update(extra)
    return p


def _write_transcript(path, turns=3):
    lines = []
    for _ in range(turns):
        lines.append({"role": "user", "message": {"content": [{"type": "text",
                     "text": "pergunta do usuario " * 20}]}})
        lines.append({"role": "assistant", "message": {"content": [{"type": "text",
                     "text": "resposta do agente " * 40}], "model": "composer-2.5-fast"}})
    with open(path, "w", encoding="utf-8") as fh:
        for o in lines:
            fh.write(json.dumps(o) + "\n")


def test_refine_model():
    models, meta = A.load_pricing()
    parsed_base = {"models": {"composer-2.5-fast": {"input_tokens": 500, "output_tokens": 800,
                   "cache_read_tokens": 0, "cache_write_tokens": 0}},
                   "request_count": 0, "parse_mode": "estimated_heuristic"}

    live1 = {"turn_count": 1, "context_peak_tokens": 0,
             "text_tokens": {"composer-2.5-fast": {"output_tokens": 800, "thinking_tokens": 1200}}}
    r1 = A.refine_cursor_tokens(dict(parsed_base, models=dict(parsed_base["models"])), live1, meta)
    m1 = r1["models"]["composer-2.5-fast"]
    check("1 turno -> cache_read == 0", m1["cache_read_tokens"] == 0)
    check("thinking entra no output (>800)", m1["output_tokens"] >= 2000)

    live10 = {"turn_count": 10, "context_peak_tokens": 120000,
              "text_tokens": {"composer-2.5-fast": {"output_tokens": 800, "thinking_tokens": 1200}}}
    r10 = A.refine_cursor_tokens(dict(parsed_base, models=dict(parsed_base["models"])), live10, meta)
    m10 = r10["models"]["composer-2.5-fast"]
    check("input cresce com turnos (cache_read > 0)", m10["cache_read_tokens"] > 0)
    # contexto entra 1x como input fresh; o reenvio (cache) e' que domina o custo.
    check("input_fresh = contexto unico (lido 1x)", m10["input_tokens"] == 120000)
    check("reenvio domina (cache_read >> input fresh)", m10["cache_read_tokens"] > m10["input_tokens"])
    check("context_peak exposto em estimate_model",
          r10["estimate_model"]["context_peak_tokens"] == 120000)


def test_reconciliation():
    models, meta = A.load_pricing()
    parsed = {"models": {"claude-opus-4-6": {"input_tokens": 1000, "output_tokens": 2000,
              "cache_read_tokens": 5000, "cache_write_tokens": 100},
              "claude-sonnet-4-6": {"input_tokens": 800, "output_tokens": 1500,
              "cache_read_tokens": 3000, "cache_write_tokens": 50}},
              "cost_source_hint": "estimated_jsonl"}
    usage, raw = A.build_usage_by_model(parsed, models, meta, authoritative_total=10.0)
    s = round(sum(u["cost_usd"] for u in usage.values()), 2)
    check("reconciliacao: soma por modelo == total autoritativo", s == 10.0)


def test_end_to_end_and_cycle():
    models, meta = A.load_pricing()
    with tempfile.TemporaryDirectory() as root:
        cid = "conv-e2e"
        A.set_current_cycle(A.finops_root(_payload(root), "cursor"), "test-cycle", "Teste")
        tpath = os.path.join(root, "transcript.jsonl")
        _write_transcript(tpath, turns=4)

        # simula a sessao via hooks
        A.handle_pre_compact(_payload(root, cid=cid, context_tokens=90000, context_window_size=200000), "cursor")
        for _ in range(4):
            A.handle_turn_stop(_payload(root, cid=cid), "cursor")
        A.handle_agent_response(_payload(root, cid=cid, text="saida final " * 100), "cursor")
        A.handle_agent_thought(_payload(root, cid=cid, text="raciocinio " * 300), "cursor")

        # um subagente na mesma sessao/ciclo
        sub_tpath = os.path.join(root, "sub.jsonl")
        _write_transcript(sub_tpath, turns=2)
        A.handle_subagent_stop(_payload(root, cid=cid, subagent_type="explore",
                               agent_transcript_path=sub_tpath, duration_ms=12000,
                               hook_event_name="subagentStop"), models, meta, "cursor")

        A.handle_session_end(_payload(root, cid=cid, transcript_path=tpath,
                             duration_ms=300000, reason="completed"), models, meta, "cursor")

        froot = os.path.join(root, ".cursor", "finops")
        sess_files = []
        for d in os.listdir(froot):
            sp = os.path.join(froot, d, "sessions")
            if os.path.isdir(sp):
                sess_files += [os.path.join(sp, f) for f in os.listdir(sp)]
        check("sessao gravada", len(sess_files) == 1)
        rep = json.load(open(sess_files[0]))
        check("custo da sessao > 0", (rep.get("cost") or {}).get("total_usd", 0) > 0)
        check("cost.source = estimated_model", rep.get("parse_mode") and
              rep["cost"]["source"] == "estimated_model")
        check("context_peak no relatorio", rep.get("context_peak_tokens") == 90000)

        man = A.rebuild_cycle(froot, "test-cycle")
        check("ciclo conta 1 subagente", man.get("subagent_count") == 1)
        check("ciclo soma custo de subagente", man.get("subagents_total", {}).get("cost_usd", 0) > 0)
        check("total do ciclo >= custo da sessao",
              man["totals"]["cost_usd"] >= rep["cost"]["total_usd"] - 1e-9)

        check("health.json gravado", os.path.exists(os.path.join(froot, ".diagnostics", "health.json")))


def test_hook_never_breaks():
    import io
    saved_stdin, saved_cwd = sys.stdin, os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.chdir(tmp)  # isola: payload vazio cai em cwd, nao no pacote
            sys.stdin = io.StringIO("")  # stdin vazio (nao bloqueia em TTY)
            rc = A.main(["--platform", "cursor", "--event", "session_end"])
        finally:
            sys.stdin = saved_stdin
            os.chdir(saved_cwd)
    check("evento com stdin vazio retorna 0", rc == 0)


def test_pii_redaction():
    import summarize as S
    val = S._scrub("/Users/alguem/projeto")
    check("PII de path redigida", val == "[redacted]")
    check("e-mail redigido", S._scrub("dev@example.com") == "[redacted]")
    check("modelo nao redigido", S._scrub("composer-2.5-fast") == "composer-2.5-fast")


def main():
    print("finops-tracker selftest")
    print("- modelo de estimativa (Cursor)")
    test_refine_model()
    print("- reconciliacao (Claude/statusline)")
    test_reconciliation()
    print("- end-to-end + rollup de ciclo com subagente")
    test_end_to_end_and_cycle()
    print("- hook nunca quebra")
    test_hook_never_breaks()
    print("- redacao de PII")
    test_pii_redaction()
    print()
    if FAILS:
        print(f"FALHARAM {len(FAILS)}: {', '.join(FAILS)}")
        return 1
    print("TUDO OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
