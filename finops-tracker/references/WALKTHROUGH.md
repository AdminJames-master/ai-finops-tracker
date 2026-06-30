# Walkthrough — OKF + finops-tracker no Cursor

Guia passo a passo para instalar, usar e interpretar as skills **OKF** e **finops-tracker** adaptadas do Claude Code para o Cursor.

---

## O que foi adaptado

| Skill | Escopo | Dependência de plataforma |
|-------|--------|---------------------------|
| **okf** | Spec Open Knowledge Format v0.1 (markdown + frontmatter) | Nenhuma — port direto |
| **finops-tracker** | Custo/tokens por sessão e subagente | Alta — hooks, paths, parser de transcript |

**Decisões da fase 1:**

- Fonte versionada em `Skills/cursor/` + sync para `~/.cursor/skills/`
- FinOps prioriza **hooks** (não statusLine)
- Custo no Cursor é **estimado** até haver usage/cost nativo nos transcripts ou hooks

---

## Arquitetura

```mermaid
flowchart LR
  subgraph claude [Claude Code]
    SL[statusLine cost fiel]
    H1[SessionEnd hook]
    T1["~/.claude/projects/*.jsonl"]
    P1[".claude/finops/"]
    SL --> P1
    H1 --> P1
    T1 --> P1
  end

  subgraph cursor [Cursor fase 1]
    H2[sessionEnd hook]
    H3[subagentStop hook]
    ACC[preCompact + stop]
    T2["~/.cursor/projects/.../agent-transcripts/*.jsonl"]
    P2[".cursor/finops/"]
    ACC --> P2
    H2 --> P2
    H3 --> P2
    T2 --> P2
  end
```

### Layout do repositório

```
Skills/
├── okf.skill                    # export Claude (ZIP)
├── finops-tracker.skill         # export Claude (ZIP)
├── cursor/
│   ├── okf/
│   │   ├── SKILL.md
│   │   └── references/
│   └── finops-tracker/
│       ├── SKILL.md
│       ├── scripts/
│       │   ├── aggregate.py
│       │   ├── install-cursor.py
│       │   ├── install.py          # Claude Code
│       │   └── statusline.py       # opcional
│       ├── references/
│       │   ├── architecture.md
│       │   └── pricing.json
│       └── assets/
│           └── hooks.snippet.cursor.json
├── scripts/
│   └── sync-cursor-skills.sh
├── README.md
└── WALKTHROUGH-CURSOR.md        # este arquivo
```

---

## Passo 1 — Instalar as skills no Cursor

A partir da raiz do repo `Skills/`:

```bash
./scripts/sync-cursor-skills.sh
```

Isso copia `cursor/okf` e `cursor/finops-tracker` para:

```
~/.cursor/skills/okf/
~/.cursor/skills/finops-tracker/
```

O agente passa a reconhecer as skills pelos triggers descritos em cada `SKILL.md`.

**Re-sync** sempre que editar arquivos em `Skills/cursor/`.

---

## Passo 2 — Registrar hooks do finops-tracker

Preview (não grava nada):

```bash
python3 cursor/finops-tracker/scripts/install-cursor.py
```

Aplicar em hooks globais (`~/.cursor/hooks.json`):

```bash
python3 cursor/finops-tracker/scripts/install-cursor.py --apply
```

Hooks registrados (todos com `timeout` curto):

| Evento Cursor | Função |
|---------------|--------|
| `sessionEnd` | Consolida sessão + breakdown por modelo |
| `subagentStop` | Consolida subagente (Task) |
| `preCompact` | Sensor do **tamanho real do contexto** (alimenta input/cache; não é custo cru) |
| `stop` | Contagem de turnos por sessão |
| `afterAgentResponse` | **Output real** medido |
| `afterAgentThought` | **Thinking real** medido (fidelidade de output) |

Modo **por projeto** (grava `<projeto>/.cursor/hooks.json`, **versionado** no git):

```bash
python3 cursor/finops-tracker/scripts/install-cursor.py --apply --project
```

> ⚠️ **Trade-off:** com `--project` os hooks entram no git e **todos os devs e cloud agents**
> passam a capturar (gerando raw em checkouts/CI). O raw continua **gitignored**, mas é
> gerado em ambientes efêmeros. O modo **global** (`--apply` sem `--project`, em
> `~/.cursor/hooks.json`) é o **recomendado** para captura per-dev. Política e trade-offs:
> `references/FINOPS.md`.

**Validação:** Cursor → Settings → Hooks + output channel **Hooks**, e
`python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --doctor`.

---

## Passo 3 — Usar uma sessão normal

1. Abra um projeto no Cursor
2. Trabalhe no Agent Chat (2–3 turns bastam para teste)
3. Encerre a conversa (ou deixe completar)

Ao final, o hook `sessionEnd` grava automaticamente:

```
<projeto>/.cursor/finops/<YYYY-MM-DD>/sessions/<conversation_id>.json
```

Também são atualizados:

```
<projeto>/.cursor/finops/ledger.jsonl
<projeto>/.cursor/finops/cycles/uncycled/cycle.json
```

---

## Passo 4 — Ler relatórios de custo

Sessão mais recente:

```bash
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render
```

Sessão específica:

```bash
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render <conversation_id>
```

Rollup dos últimos 7 dias:

```bash
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render-week
```

Agregado por ciclo:

```bash
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render-cycle
```

### Exemplo de saída

```
Session (cursor)

  Total cost:            $0.02  (estimado — estimated_heuristic)
  Total duration (wall): 3m 0s
  Parse mode:            estimated_heuristic
  Usage by model:
    composer-2.5-fast:  12.0k input, 139 output, 0 cache read, 0 cache write ($0.02)
```

---

## Passo 5 — Ciclos de trabalho (opcional)

Útil para agrupar sessões por projeto/ciclo metodológico:

```bash
# Ativar ciclo
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor \
  --cycle-start forja-c3 --label "Forja ciclo 3"

# Ver ciclo ativo
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --cycle-current

# Encerrar ciclo
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --cycle-end

# Relatório do ciclo
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render-cycle forja-c3
```

Sem ciclo ativo, tudo cai em `uncycled`.

---

## Passo 6 — Usar OKF

A skill dispara quando você menciona, por exemplo:

- OKF, Open Knowledge Format, knowledge bundle
- concept document, OKF frontmatter, OKF conformance
- AGENTS.md knowledge structure, `.cursor/rules` knowledge base

### Conformidade mínima

Todo concept (`.md` exceto `index.md` e `log.md`) precisa de:

```markdown
---
type: Metric
---

Descrição do conceito em markdown livre.
```

Checklist completo e referências detalhadas:

| Tarefa | Arquivo |
|--------|---------|
| Estrutura do bundle | `cursor/okf/references/bundle-structure.md` |
| Frontmatter | `cursor/okf/references/frontmatter.md` |
| Corpo do documento | `cursor/okf/references/body-conventions.md` |
| Cross-links | `cursor/okf/references/cross-linking.md` |
| index.md / log.md | `cursor/okf/references/reserved-files.md` |
| Regras de conformidade | `cursor/okf/references/conformance.md` |

### OKF vs convenções Cursor

| Padrão | Papel |
|--------|-------|
| **OKF bundle** | Catálogo interoperável de conhecimento |
| `AGENTS.md` / `.cursor/rules` | Instruções locais do projeto — complementam OKF |
| `CLAUDE.md` | Equivalente no Claude Code |

---

## Como o finops-tracker estima custo no Cursor

O Cursor **não expõe** hoje um `/usage` fiel. O tracker usa cascata e, quando não há
`usage` nativo, aplica um **modelo agêntico** (cost.source = `estimated_model`):

1. **claude_jsonl** — transcript com `type: assistant` + `message.usage` (compatibilidade)
2. **cursor_jsonl** — transcript com `role` + `message.usage` (se existir)
3. **modelo agêntico** (caso comum no Cursor):
   - **output** = texto final (`afterAgentResponse`) **+ thinking** (`afterAgentThought`) medidos;
   - **contexto único** = `max(conteúdo do transcript + overhead, context_peak do preCompact)`;
   - **input** = contexto lido 1x (fresh) **+ reenvio nos turnos seguintes** (cache read),
     atenuado por `context_resend_factor` (`pricing.json` → `_meta.cursor_estimate`).

Por que isso é mais fiel: em loop agêntico o custo é dominado por (a) thinking, que a
heurística ignorava, e (b) o contexto reenviado a cada turno (majoritariamente cache), que
a soma de texto do usuário não capturava. O `preCompact` é o sensor do tamanho **real** do
contexto — entra no modelo, **nunca** como `input_tokens` cru.

**Calibração:** compare o estimado com o uso real do Cursor (quando disponível) e ajuste
`context_resend_factor`/`system_overhead_tokens` em `references/pricing.json`.

Campos importantes no JSON de sessão:

| Campo | Significado |
|-------|-------------|
| `cost.fidelity` | `estimated` (Cursor) ou `authoritative` (statusLine com cost) |
| `cost.source` | `estimated_model` (Cursor, padrão), `estimated_jsonl`, `statusline`, etc. |
| `estimate_model` | parâmetros do modelo agêntico: `unique_context_tokens`, `turns`, `context_resend_factor`, `thinking_measured` |
| `context_peak_tokens` | maior contexto observado (sensor, não é custo) |
| `parse_mode` | Qual estratégia de parsing foi usada |
| `usage_by_model` | Breakdown por modelo — objetivo principal da fase 1 |
| `platform` | `"cursor"` ou `"claude"` |

Detalhes completos: `cursor/finops-tracker/references/architecture.md` (seção **Cursor adapter**).

---

## Onde ficam os arquivos

### Skills (agente)

```
~/.cursor/skills/okf/
~/.cursor/skills/finops-tracker/
```

### Hooks (execução automática)

```
~/.cursor/hooks.json          # global (instalado por padrão)
<projeto>/.cursor/hooks.json  # por projeto (--project)
```

### Dados FinOps (por workspace)

```
<projeto>/.cursor/finops/
├── current_cycle.json
├── .live/<conversation_id>.json       # durante a sessão
├── .snapshots/<id>.json              # opcional (statusLine)
├── ledger.jsonl
├── cycles/<cycle_id>/cycle.json
└── <YYYY-MM-DD>/
    ├── sessions/<conversation_id>.json
    └── subagents/<id>__<agent>.json
```

### Transcripts Cursor (leitura only)

```
~/.cursor/projects/<workspace-sanitized>/agent-transcripts/<id>/<id>.jsonl
```

---

## Manutenção de preços

Edite `cursor/finops-tracker/references/pricing.json` quando surgirem novos model IDs.

Chaves Cursor incluídas na fase 1:

- `composer-2-fast`, `composer-2.5-fast`
- `gpt-5-codex`, `gpt-5-medium`, etc.
- Tabela Claude mantida (Cursor também roda modelos Anthropic)

Modelo desconhecido → cai em `default` (conservador).

---

## Troubleshooting

### Nenhum relatório em `.cursor/finops/`

1. Confirme hooks em Settings → Hooks
2. Reinicie o Cursor se `hooks.json` foi editado manualmente
3. Verifique output channel **Hooks** por erros de `python3`
4. Confirme que a sessão terminou (`sessionEnd` dispara no fim)

### `transcript_path` null (CLI)

O script tenta resolver automaticamente em `~/.cursor/projects/.../agent-transcripts/`.
Também respeita a env `CURSOR_TRANSCRIPT_PATH` se definida.

### Custo parece baixo/alto demais

Fidelidade no Cursor é **estimada** (`cost.source = estimated_model`). Confira `parse_mode`,
`estimate_model` e `context_peak_tokens` no JSON. Se estiver consistentemente alto/baixo,
**calibre** `context_resend_factor`/`system_overhead_tokens` em `references/pricing.json`
comparando com o uso real. Rode `--doctor` para ver sessões "sem dado" (captura quebrada).

### Diagnóstico rápido da captura

```bash
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --doctor
```

Mostra sessões gravadas, sessões sem custo/tokens e os últimos erros não-fatais
(`.cursor/finops/.diagnostics/errors.log`).

### Hooks apontam para caminho errado após mover o repo

Reinstale:

```bash
python3 cursor/finops-tracker/scripts/install-cursor.py --apply
```

### Skill não dispara no agente

Re-sync:

```bash
./scripts/sync-cursor-skills.sh
```

---

## Fluxo de desenvolvimento

```bash
# 1. Editar skill em Skills/cursor/<nome>/
# 2. Sync
./scripts/sync-cursor-skills.sh

# 3. Se mudou scripts de hook, reinstalar
python3 cursor/finops-tracker/scripts/install-cursor.py --apply

# 4. Testar sessão + render
python3 cursor/finops-tracker/scripts/aggregate.py --platform cursor --render
```

---

## Fora de escopo (fase 1)

- `project-prioritization`, `sdd-data-infra`, `trees-component`
- `knowledge-repo` e skills de produtividade (`~/.claude/skills/`)
- StatusLine com custo fiel no Cursor (reativar quando Cursor expuser `cost`)
- Validação completa em Cloud Agents

---

## Referências rápidas

| Recurso | Caminho |
|---------|---------|
| README do repo | `README.md` |
| Skill OKF | `cursor/okf/SKILL.md` |
| Skill finops | `cursor/finops-tracker/SKILL.md` |
| Arquitetura FinOps | `cursor/finops-tracker/references/architecture.md` |
| Spec OKF upstream | https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md |
| Cursor Hooks docs | https://cursor.com/docs/hooks |
