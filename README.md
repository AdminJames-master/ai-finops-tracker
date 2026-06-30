# finops-tracker

FinOps de desenvolvimento assistido por IA: **telemetria de tokens** e **custo** por
sessão e por subagente, com breakdown por modelo, para **Cursor** e **Claude Code**.

Funciona via *hooks* (sem rede, só leitura local de transcripts), persiste relatórios
JSON por projeto e gera um resumo agregado e sem PII para versionar.

> Entenda o produto em uma frase: **medição de tokens nas duas plataformas**; o **custo é
> autoritativo apenas no Claude Code com `statusLine`**. No Cursor não há `/usage` fiel, então
> o custo é um **modelo estimado** — use como **tendência, nunca como fatura**.

---

## Estrutura do repositório

```
ai-finops-tracker/
├── finops-tracker/                    # FONTE CANÔNICA da skill (única)
├── scripts/
│   └── sync-skill.py                  # espelha a skill para Claude Code e Cursor
├── docs/
│   └── RELATORIO-VEREDITO.md          # revisão em 3 perspectivas + veredito do produto
├── .gitignore
└── README.md                          # este arquivo
```

A skill tem **uma única fonte canônica** (`finops-tracker/`). Para instalá-la nas duas
plataformas, espelhe-a com `scripts/sync-skill.py` (ver [Instalação da skill](#instalação-da-skill)).
A pasta canônica contém:

```
finops-tracker/
├── SKILL.md                           # gatilhos + guia operacional da skill
├── scripts/
│   ├── aggregate.py                   # núcleo: parsing, custo, ciclos, render, doctor
│   ├── install-cursor.py              # registra hooks no Cursor (~/.cursor/hooks.json)
│   ├── install.py                     # registra statusLine + hooks no Claude Code
│   ├── statusline.py                  # statusLine + captura de custo fiel (Claude)
│   ├── summarize.py                   # resumo sanitizado e SEM PII (artefato versionável)
│   └── selftest.py                    # smoke test do núcleo (custo/parser/rollup/PII)
├── references/
│   ├── architecture.md                # fontes, modelo de custo, esquema JSON, casos de borda
│   ├── pricing.json                   # preços por modelo (ESTIMADOS) + calibração do Cursor
│   ├── FINOPS.md                      # política de dados (raw local x resumo versionado)
│   └── WALKTHROUGH.md                 # passo a passo de uso e troubleshooting
└── assets/
    ├── hooks.snippet.cursor.json      # exemplo de hooks.json (formato Cursor)
    └── settings.snippet.json          # exemplo de settings.json (Claude Code)
```

---

## Fidelidade por plataforma

| Plataforma | Persistência | Custo |
|---|---|---|
| **Cursor** | `<projeto>/.cursor/finops/` | **Estimado — modelo agêntico** (`cost.source = estimated_model`) |
| **Claude Code** | `<projeto>/.claude/finops/` | **Autoritativo** quando `statusLine` ativo (reconciliação fecha no total) |

---

## Instalação da skill

A skill vive em `finops-tracker/`. Para o Claude Code e o Cursor a reconhecerem, espelhe-a
para os diretórios de skills de cada plataforma com o script de sincronização
(PREVIEW por padrão — não escreve nada sem `--apply`):

```bash
python3 scripts/sync-skill.py            # PREVIEW: mostra o que mudaria nos 2 destinos
python3 scripts/sync-skill.py --apply    # espelha para ~/.claude/skills/ e ~/.cursor/skills/
python3 scripts/sync-skill.py --only cursor --apply   # só um destino
python3 scripts/sync-skill.py --dest <caminho> --apply # destino customizado
```

Destinos padrão: `~/.claude/skills/finops-tracker/` e `~/.cursor/skills/finops-tracker/`.

---

## Início rápido

> Comandos a partir da pasta `finops-tracker/`. **Sempre rode PREVIEW antes de `--apply`.**

### Cursor — instalar captura

```bash
python3 scripts/install-cursor.py             # PREVIEW (não grava nada)
python3 scripts/install-cursor.py --apply     # grava ~/.cursor/hooks.json (per-dev, recomendado)
python3 scripts/install-cursor.py --apply --project   # grava <projeto>/.cursor/hooks.json (versionado — ver trade-off)
```

Hooks registrados (todos com `timeout` curto — telemetria nunca segura a sessão):

| Hook | Função |
|---|---|
| `sessionEnd` | Consolida sessão + breakdown por modelo |
| `subagentStop` | Consolida subagente (Task) |
| `preCompact` | **Sensor** do tamanho real do contexto (alimenta input/cache; não é custo cru) |
| `stop` | Contagem de turnos |
| `afterAgentResponse` | **Output real** medido |
| `afterAgentThought` | **Thinking real** medido (chave da fidelidade de output) |

### Claude Code — instalar captura

```bash
python3 scripts/install.py            # PREVIEW
python3 scripts/install.py --apply    # grava .claude/settings.json (statusLine + hooks; LOCAL, não commitar)
```

### Relatórios

```bash
python3 scripts/aggregate.py --platform cursor --render                 # última sessão
python3 scripts/aggregate.py --platform cursor --render <conversation_id>
python3 scripts/aggregate.py --platform cursor --render-week            # rolling 7d (inclui subagentes)
python3 scripts/aggregate.py --platform cursor --render-cycle [cycle_id]
python3 scripts/aggregate.py --platform cursor --doctor                 # saúde da captura
python3 scripts/aggregate.py --platform cursor --rebuild-cycle [cycle_id]  # recomputo completo
```

Para Claude Code, omita `--platform cursor` ou use `--platform claude`.

### Ciclos

```bash
python3 scripts/aggregate.py --platform cursor --cycle-start forja-c3 --label "Forja ciclo 3"
python3 scripts/aggregate.py --platform cursor --cycle-current
python3 scripts/aggregate.py --platform cursor --cycle-end
```

### Resumo sanitizado (único artefato versionável)

```bash
python3 scripts/summarize.py --input .cursor/finops --input .claude/finops --out docs/finops --format both
```

Emite `docs/finops/summary.{md,json}` com agregados sem PII (data, plataforma, modelo, custo,
tokens, nº de sessões). O dado cru permanece **local e gitignored**.

---

## Como a estimativa do Cursor fica fiel

O custo de um loop agêntico é dominado por dois termos que a heurística antiga ignorava:

1. **Output real, incluindo thinking** — medido por `afterAgentResponse` + `afterAgentThought`
   (antes o thinking era ignorado, subcontando output ~10–17x).
2. **Input = contexto reenviado a cada turno** (em maioria *cache read*) — modelado como
   **contexto único lido 1x (fresh) + reenvio nos turnos seguintes**, atenuado por
   `context_resend_factor`.

O `preCompact` é o **sensor do tamanho real do contexto**: entra no modelo de input/cache e
**nunca** vira `input_tokens` cru (esse era o bug que inflava toda sessão compactada).

Calibração em `references/pricing.json → _meta.cursor_estimate`:

| Knob | Default | Significado |
|---|---|---|
| `context_resend_factor` | 0.85 | fração média do contexto relida (cache) por turno subsequente |
| `system_overhead_tokens` | 1500 | system prompt + ferramentas não vistos no texto |
| `thinking_fallback_ratio` | 0.0 | thinking assumido quando não há `afterAgentThought` (0 = não inventa) |

Detalhes: `references/architecture.md` (seção *Cursor adapter*).

---

## Política de dados (resumo)

- **Raw é local e gitignored** (`.cursor/finops/`, `.claude/finops/`). **Só o resumo
  sanitizado** (`docs/finops/`) é versionado.
- Captura é **per-dev** (modo global recomendado). O modo `--project` versiona os hooks e faz
  todos os devs e cloud agents capturarem — use de forma deliberada (o raw segue gitignored).
- `.gitignore` sugerido:

```gitignore
.cursor/finops/
.claude/finops/
!docs/finops/
```

Política completa e trade-offs: `references/FINOPS.md`.

---

## Layout dos dados (por projeto)

```
<projeto>/.cursor/finops/            # (ou .claude/finops/)
├── current_cycle.json
├── .live/<id>.json                  # accumulator durante a sessão (turnos, output/thinking, context_peak)
├── .snapshots/<id>.json             # opcional (statusLine com custo)
├── .diagnostics/                    # observabilidade (gitignored)
│   ├── health.json                  # heartbeat: sessões gravadas / sem dado
│   └── errors.log                   # falhas não-fatais (ver --doctor)
├── ledger.jsonl
├── cycles/<cycle_id>/cycle.json     # inclui subagentes nos totais
└── <YYYY-MM-DD>/
    ├── sessions/<id>.json
    └── subagents/<id>__<agent>.json
```

---

## Invariantes

- Hooks **nunca** quebram a sessão (exit code 0 no modo evento).
- Falha **não é invisível**: toda exceção vai para `.diagnostics/errors.log` (ver `--doctor`).
- Escrita atômica (tmp + rename); instaladores em PREVIEW por padrão, com backup antes de `--apply`.
- Nada sai da máquina: sem rede, só leitura local de transcripts.
- `preCompact` mede **contexto**, não tokens cobrados.
- Custo de subagente não está no total da sessão, mas **é somado** nos rollups de ciclo/semana.

---

## Desenvolvimento

Sem dependências externas — apenas Python 3 (stdlib).

```bash
cd finops-tracker
python3 scripts/selftest.py     # smoke test: modelo de custo, reconciliação, rollup, PII, observabilidade
```

A skill tem **fonte canônica única** em `finops-tracker/`. Edite ali e, ao instalar/atualizar
nas plataformas, rode `python3 scripts/sync-skill.py --apply` a partir da raiz do repositório.

---

## Avaliação do produto

A revisão completa em três perspectivas (Factual, Preservacionista, Negacionista) e o veredito
estão em [`docs/RELATORIO-VEREDITO.md`](./docs/RELATORIO-VEREDITO.md).
