#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
install-cursor.py — Registra finops-tracker em ~/.cursor/hooks.json (ou projeto).

Hooks:
  sessionEnd        -> aggregate.py --platform cursor --event session_end
  subagentStop      -> aggregate.py --platform cursor --event subagent_stop
  preCompact        -> aggregate.py --platform cursor --event pre_compact   (contexto, sensor)
  stop              -> aggregate.py --platform cursor --event turn_stop
  afterAgentResponse-> aggregate.py --platform cursor --event agent_response (output medido)
  afterAgentThought -> aggregate.py --platform cursor --event agent_thought  (thinking medido)

PREVIEW por padrao. Use --apply para gravar (backup .bak antes).
"""

import sys
import os
import json
import shutil
import datetime as dt

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
AGG = os.path.join(SCRIPTS_DIR, "aggregate.py")

# Timeout curto: telemetria nunca deve segurar o fim da sessao.
HOOK_TIMEOUT_S = 10

EVENTS = {
    "sessionEnd": "session_end",
    "subagentStop": "subagent_stop",
    "preCompact": "pre_compact",
    "stop": "turn_stop",
    "afterAgentResponse": "agent_response",
    "afterAgentThought": "agent_thought",
}


def command_for(event_key):
    event = EVENTS[event_key]
    return f"python3 {AGG} --platform cursor --event {event}"


def resolve_hooks_path(argv):
    if "--settings" in argv:
        return os.path.expanduser(argv[argv.index("--settings") + 1])
    if "--project" in argv:
        proj = os.environ.get("CURSOR_PROJECT_DIR") or os.getcwd()
        return os.path.join(proj, ".cursor", "hooks.json")
    return os.path.expanduser("~/.cursor/hooks.json")


def load_hooks(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError) as exc:
            print(f"AVISO: nao consegui ler {path} ({exc}). Tratando como vazio.")
    return {"version": 1, "hooks": {}}


def hook_list_has(entries, needle):
    for entry in entries or []:
        cmd = entry.get("command") or ""
        if needle in cmd:
            return True
    return False


def merge_hook(hooks_data, event_key):
    needle = AGG
    hooks = hooks_data.setdefault("hooks", {})
    entries = hooks.setdefault(event_key, [])
    if hook_list_has(entries, needle):
        return False
    entries.append({"command": command_for(event_key), "timeout": HOOK_TIMEOUT_S})
    return True


def main(argv):
    apply = "--apply" in argv
    path = resolve_hooks_path(argv)

    if not os.path.exists(AGG):
        print(f"ERRO: aggregate.py nao encontrado em {SCRIPTS_DIR}.")
        return 1

    data = load_hooks(path)
    data.setdefault("version", 1)

    results = {}
    for event_key in EVENTS:
        results[event_key] = "adicionado" if merge_hook(data, event_key) else "ja existia"

    print(f"Alvo: {path}")
    for event_key, status in results.items():
        print(f"  hook {event_key}: {status}")
    print()
    print("Resultado (hooks.json):")
    print(json.dumps(data, ensure_ascii=False, indent=2))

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
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    print(f"Gravado: {path}")
    print("Valide em Cursor Settings -> Hooks e rode uma sessao curta.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
