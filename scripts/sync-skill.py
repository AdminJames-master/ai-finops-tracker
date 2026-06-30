#!/usr/bin/env python3
"""Espelha a skill canonica finops-tracker/ para Claude Code e Cursor.

Fonte canonica unica: <repo>/finops-tracker/.
Destinos (instalacao da skill):
  - Claude Code: ~/.claude/skills/finops-tracker/
  - Cursor:      ~/.cursor/skills/finops-tracker/

PREVIEW por padrao (nao escreve nada). Use --apply para copiar.
Sem dependencias externas (somente stdlib).
"""
from __future__ import annotations

import argparse
import filecmp
import os
import shutil
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(REPO_ROOT, "finops-tracker")

TARGETS = {
    "claude": os.path.expanduser("~/.claude/skills/finops-tracker"),
    "cursor": os.path.expanduser("~/.cursor/skills/finops-tracker"),
}

IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")


def _iter_files(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for name in filenames:
            if name.endswith(".pyc") or name == ".DS_Store":
                continue
            full = os.path.join(dirpath, name)
            yield os.path.relpath(full, root)


def _plan(dest: str) -> dict[str, list[str]]:
    new, changed, same = [], [], []
    for rel in sorted(_iter_files(SOURCE)):
        src = os.path.join(SOURCE, rel)
        dst = os.path.join(dest, rel)
        if not os.path.exists(dst):
            new.append(rel)
        elif not filecmp.cmp(src, dst, shallow=False):
            changed.append(rel)
        else:
            same.append(rel)
    return {"new": new, "changed": changed, "same": same}


def _copy(dest: str) -> None:
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    shutil.copytree(SOURCE, dest, ignore=IGNORE)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="copia de fato (default e' PREVIEW)")
    ap.add_argument("--only", choices=("claude", "cursor"), help="espelha so um destino")
    ap.add_argument("--dest", help="sobrescreve o diretorio de destino (implica um destino unico)")
    args = ap.parse_args()

    if not os.path.isdir(SOURCE):
        print(f"ERRO: fonte canonica nao encontrada: {SOURCE}", file=sys.stderr)
        return 1

    if args.dest:
        targets = {"custom": os.path.abspath(os.path.expanduser(args.dest))}
    elif args.only:
        targets = {args.only: TARGETS[args.only]}
    else:
        targets = dict(TARGETS)

    mode = "APPLY" if args.apply else "PREVIEW"
    print(f"[{mode}] fonte: {SOURCE}")
    for label, dest in targets.items():
        plan = _plan(dest)
        print(f"\n-> {label}: {dest}")
        print(f"   novos={len(plan['new'])} alterados={len(plan['changed'])} iguais={len(plan['same'])}")
        for rel in plan["new"]:
            print(f"   + {rel}")
        for rel in plan["changed"]:
            print(f"   ~ {rel}")
        if args.apply:
            _copy(dest)
            print(f"   gravado em {dest}")

    if not args.apply:
        print("\nPREVIEW apenas. Rode novamente com --apply para espelhar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
