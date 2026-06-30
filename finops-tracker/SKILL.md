---
name: finops-tracker
description: >-
  FinOps automatico e persistente para desenvolvimento assistido com IA no Cursor
  (e Claude Code). Captura, ao final de cada sessao e subagente, custo estimado por
  modelo via hooks, gravando relatorios JSON em .cursor/finops/. Use SEMPRE que o
  usuario mencionar finops, FinOps de IA, custo da sessao, quanto custou, quanto
  gastei, custo por modelo, custo dos subagentes, uso de tokens, relatorio de custo,
  rastrear custo, instalar/configurar tracker de custo, session cost, token usage
  report, ou qualquer pedido de medir/agregar/persistir consumo de tokens e custo
  no Cursor ou Claude Code. Dispara para INSTALAR captura (hooks Cursor) ou
  LER/RENDERIZAR relatorios ja coletados.
---

# finops-tracker

FinOps de desenvolvimento assistido com IA. Persiste custo e tokens por sessao e
subagente, com breakdown por modelo.

## Plataformas

| Plataforma | Persistencia | Instalador | Fidelidade de custo |
|---|---|---|---|
| **Cursor** | `<projeto>/.cursor/finops/` | `scripts/install-cursor.py` | **Estimada — modelo agentico** (output+thinking medidos + contexto reenviado/cache) |
| Claude Code | `<projeto>/.claude/finops/` | `scripts/install.py` | **Autoritativa** quando statusLine ativo |

Entenda o produto: **telemetria de tokens** em ambas as plataformas; **custo** e'
**autoritativo** so no Claude Code com statusLine. No Cursor nao ha equivalente ao
`/usage` fiel — o custo e' um **modelo deterministico**, util como **tendencia, nunca como
fatura**. Sempre comunique a fidelidade (`cost.fidelity`, `cost.source`).

**Como a estimativa do Cursor fica fiel** (custo de loop agentico = output real +
reenvio de contexto):
1. `afterAgentResponse`/`afterAgentThought` medem o **output real incluindo thinking**
   (a heuristica antiga ignorava thinking e subcontava output ~10-17x).
2. `preCompact` mede o **tamanho real do contexto** (sensor de fidelidade) — entra no
   modelo de input/cache, **nunca** como `input_tokens` cru.
3. Input modelado como **contexto unico lido 1x + reenvio nos turnos seguintes** (cache
   read), calibravel via `pricing.json` -> `_meta.cursor_estimate`.

Detalhes: `references/architecture.md`. Precos/calibracao: `references/pricing.json`.
Politica de dados: `references/FINOPS.md`.

---

## Cursor — INSTALAR / CONFIGURAR

```bash
python3 scripts/install-cursor.py            # PREVIEW
python3 scripts/install-cursor.py --apply    # grava ~/.cursor/hooks.json
python3 scripts/install-cursor.py --apply --project  # grava .cursor/hooks.json
```

Hooks registrados (todos com `timeout` curto — telemetria nunca segura a sessao):
- `sessionEnd` — consolida sessao + breakdown por modelo
- `subagentStop` — consolida subagente
- `preCompact` — sensor do tamanho REAL do contexto (alimenta input/cache; nao e' custo cru)
- `stop` — contagem de turnos
- `afterAgentResponse` — output real medido
- `afterAgentThought` — thinking real medido (chave da fidelidade de output)

**Sempre rode PREVIEW antes de `--apply`.** statusLine e opcional no Cursor (nao
instalado por padrao).

Validacao: Cursor Settings -> Hooks + output channel Hooks. Apos sessao curta,
confira `.cursor/finops/<data>/sessions/<conversation_id>.json` e rode
`python3 scripts/aggregate.py --platform cursor --doctor`.

> **Captura e' per-dev** (B7.06). Recomendado: cada dev roda `install-cursor.py --apply`
> na propria maquina (hooks **globais** em `~/.cursor/hooks.json`), e o `hooks.json` de
> captura **nao e' versionado** — evita gerar dado cru em CI/clones e em cloud agents.
> O modo `--project` existe e e' valido, mas versiona os hooks (todos os devs e cloud
> agents passam a capturar e gravar raw no repo): so use de forma deliberada. Os dados
> crus continuam **gitignored** nos dois modos; so o resumo sanitizado e' versionado.
> Politica completa e trade-offs: `references/FINOPS.md`.

---

## Claude Code — INSTALAR / CONFIGURAR

```bash
python3 scripts/install.py            # PREVIEW
python3 scripts/install.py --apply    # grava .claude/settings.json (LOCAL, nao commitar)
```

Registra statusLine + hooks SessionEnd/SubagentStop (B7.05). Detalhe em
`references/architecture.md` secao Claude. **Per-dev**: rode na sua maquina; nao
versione esse `settings.json` de captura (ver `references/FINOPS.md`).

---

## RELATORIO / quanto custou

```bash
python3 scripts/aggregate.py --platform cursor --render
python3 scripts/aggregate.py --platform cursor --render <conversation_id>
python3 scripts/aggregate.py --platform cursor --render-week     # inclui subagentes
python3 scripts/aggregate.py --platform cursor --render-cycle [cycle_id]
python3 scripts/aggregate.py --platform cursor --doctor          # saude da captura
python3 scripts/aggregate.py --platform cursor --rebuild-cycle [cycle_id]  # recomputo completo
```

Claude Code: omita `--platform cursor` ou use `--platform claude`.

Os rollups de **semana e ciclo agora incluem o custo dos subagentes** (antes ficavam de
fora — subfaturamento). O custo de subagente tem transcript proprio e e' somado
explicitamente; nao esta embutido no total da sessao.

---

## RESUMO SANITIZADO (B7.07 — unico artefato versionavel)

Os relatorios crus ficam **LOCAIS e gitignored**. O **unico** artefato que entra no git
e' o **resumo agregado e SEM PII** gerado por `summarize.py`:

```bash
python3 scripts/summarize.py --input .cursor/finops --input .claude/finops \
  --out docs/finops --format both
# conveniencia no repo:  pnpm finops:summary
```

Remove/normaliza diretorio de trabalho, usuario e caminhos absolutos; preserva **so**
agregados (data, plataforma, modelo, custo, tokens, no de sessoes). Escreve
`docs/finops/summary.{md,json}` (committaveis). `--stdout` imprime sem gravar; `--input`
e' repetivel. Politica: `docs/FINOPS.md`.

---

## Ciclos

```bash
python3 scripts/aggregate.py --platform cursor --cycle-start <cycle_id> --label "<desc>"
python3 scripts/aggregate.py --platform cursor --cycle-current
python3 scripts/aggregate.py --platform cursor --cycle-end
```

Agregados em `.cursor/finops/cycles/<cycle_id>/cycle.json`.

---

## Layout de arquivos (Cursor)

```
<projeto>/.cursor/finops/
├── current_cycle.json
├── .live/<conversation_id>.json       # accumulator durante sessao (turnos, output/thinking, context_peak)
├── .snapshots/<id>.json               # opcional (statusLine com cost)
├── .diagnostics/                      # observabilidade (gitignored)
│   ├── health.json                    # heartbeat: sessoes gravadas / sem dado
│   └── errors.log                     # falhas nao-fatais (ver --doctor)
├── ledger.jsonl
├── cycles/<cycle_id>/cycle.json
└── <YYYY-MM-DD>/
    ├── sessions/<conversation_id>.json
    └── subagents/<id>__<agent>.json
```

---

## Invariantes

- Hooks NUNCA quebram a sessao: exit code 0 sempre no modo evento.
- Falha nao e' invisivel: toda excecao vai para `.diagnostics/errors.log` (ver `--doctor`).
- Escrita atomica (tmp + rename).
- Nada sai da maquina: sem rede, so leitura local de transcripts.
- **Raw e' gitignored; so o resumo sanitizado (`docs/finops/`) e' versionado** (B7.07).
- `preCompact` mede **contexto**, nao tokens cobrados — entra no modelo de input/cache,
  nunca como `input_tokens` cru.
- Custo de subagente nao esta no total da sessao, mas **e' somado** nos rollups de ciclo/semana.

---

## No monorepo James

- **Governanca:** `.claude/skills/finops-tracker/` e' a fonte canonica; `.cursor/skills/finops-tracker/`
  e' o **espelho identico**. Editou um, espelhe no outro.
- **B7.05** = captura Claude Code · **B7.06** = captura Cursor · **B7.07** = resumo sanitizado + politica.
- Walkthrough de uso/troubleshooting: `references/WALKTHROUGH.md`.
- Politica de dados (raw local x resumo versionado, captura per-dev): `references/FINOPS.md`.
- Smoke test do nucleo (custo/parser/rollup): `python3 scripts/selftest.py`.
