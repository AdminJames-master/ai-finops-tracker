#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
install.py — Registra o finops-tracker no settings.json do Claude Code.

Liga, de forma idempotente e NAO-destrutiva:
  - statusLine            -> scripts/statusline.py        (captura do custo fiel)
  - hook SessionEnd       -> aggregate.py --event session_end   (consolida a sessao)
  - hook SubagentStop     -> aggregate.py --event subagent_stop (consolida subagentes)

Por padrao roda em modo PREVIEW (mostra o resultado e nao grava nada). Use --apply
para escrever (faz backup .bak antes). Alvo padrao: .claude/settings.json do projeto
(coerente com a persistencia por-projeto); use --global para ~/.claude/settings.json
ou --settings <caminho> para um arquivo especifico.

Regras de seguranca:
  - NUNCA sobrescreve um statusLine existente de terceiros (apenas avisa). Use
    --force-statusline para assumir o controle ciente do trade-off (sem statusLine
    nosso o custo cai para 'estimated').
  - Faz merge nos arrays de hooks sem remover entradas de outros plugins.
  - Idempotente: detecta entradas que ja apontam para 'aggregate.py' e nao duplica.

Sem dependencias externas.
"""

import sys
import os
import json
import shutil
import datetime as dt

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
AGG = os.path.join(SCRIPTS_DIR, "aggregate.py")
STATUS = os.path.join(SCRIPTS_DIR, "statusline.py")

SESSION_CMD = f"python3 {AGG} --event session_end"
SUBAGENT_CMD = f"python3 {AGG} --event subagent_stop"
STATUS_CMD = f"python3 {STATUS}"


def resolve_settings_path(argv):
    if "--settings" in argv:
        return os.path.expanduser(argv[argv.index("--settings") + 1])
    if "--global" in argv:
        return os.path.expanduser("~/.claude/settings.json")
    # padrao: projeto
    proj = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return os.path.join(proj, ".claude", "settings.json")


def load_settings(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"AVISO: nao consegui ler {path} ({exc}). Tratando como vazio.")
    return {}


def _hook_group_has(groups, needle):
    for g in groups or []:
        for h in g.get("hooks", []):
            if needle in (h.get("command") or ""):
                return True
    return False


def merge_hook(settings, event, command, needle=None):
    needle = needle or AGG  # caminho absoluto do nosso aggregate.py
    hooks = settings.setdefault("hooks", {})
    groups = hooks.setdefault(event, [])
    if _hook_group_has(groups, needle):
        return False  # ja registrado
    groups.append({"hooks": [{"type": "command", "command": command}]})
    return True


def merge_statusline(settings, force):
    existing = settings.get("statusLine")
    if not existing:
        settings["statusLine"] = {"type": "command", "command": STATUS_CMD}
        return "set"
    cmd = existing.get("command", "") if isinstance(existing, dict) else str(existing)
    if STATUS in cmd:  # ja e' o NOSSO (caminho absoluto), nao substring generica
        return "already"
    if force:
        settings["statusLine"] = {"type": "command", "command": STATUS_CMD}
        return "forced"
    return "kept"  # statusLine de terceiros preservado


def main(argv):
    apply = "--apply" in argv
    force_sl = "--force-statusline" in argv
    path = resolve_settings_path(argv)

    if not os.path.exists(AGG) or not os.path.exists(STATUS):
        print(f"ERRO: scripts nao encontrados em {SCRIPTS_DIR}.")
        return 1

    settings = load_settings(path)

    sl_result = merge_statusline(settings, force_sl)
    se = merge_hook(settings, "SessionEnd", SESSION_CMD)
    sa = merge_hook(settings, "SubagentStop", SUBAGENT_CMD)

    print(f"Alvo: {path}")
    print(f"  statusLine: {sl_result}")
    if sl_result == "kept":
        print("    -> statusLine de terceiros preservado. SEM o nosso, o custo cai para")
        print("       'estimated' (so JSONL). Para encadear, rode com --force-statusline")
        print("       ou chame ambos manualmente.")
    print(f"  hook SessionEnd:  {'adicionado' if se else 'ja existia'}")
    print(f"  hook SubagentStop:{'adicionado' if sa else 'ja existia'}")
    print()
    print("Resultado (settings.json):")
    print(json.dumps(settings, ensure_ascii=False, indent=2))

    if not apply:
        print()
        print(">>> PREVIEW (nada gravado). Rode novamente com --apply para escrever.")
        return 0

    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        bak = path + ".bak-" + dt.datetime.now().strftime("%Y%m%d%H%M%S")
        shutil.copy2(path, bak)
        print(f"\nBackup: {bak}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    print(f"Gravado: {path}")
    print("Valide no Claude Code com /hooks e rode uma sessao curta.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
