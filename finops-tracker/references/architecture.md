# finops-tracker — Arquitetura & Referência

Documento de referência carregado sob demanda. Cobre fontes de dados, esquema dos
relatórios, modelo de custo e casos de borda.

## Sumário

1. Fontes de dados e fidelidade
2. Fluxo de eventos
3. Modelo de custo
4. Esquema dos relatórios JSON
5. Layout de arquivos
6. Casos de borda

---

## 1. Fontes de dados e fidelidade

| Sinal | Fonte | Fidelidade |
|---|---|---|
| Custo total da sessão (`total_cost_usd`) | statusLine (`cost`) | **Fiel** (mesmo accounting do `/usage`) |
| Duração API/wall, linhas +/- | statusLine (`cost`) | **Fiel** |
| `cache_read_input_tokens` | transcript JSONL | **Fiel** (~1x) |
| `cache_creation_input_tokens` | transcript JSONL | **Fiel** (~1x) |
| `input_tokens` | transcript JSONL | **Baixa** (placeholder de streaming; subconta ~100x) |
| `output_tokens` | transcript JSONL | **Baixa** (não inclui thinking; subconta ~10–17x) |
| Custo por modelo | rateio do total fiel pelas proporções do JSONL | **Reconciliado** |

Por isso a arquitetura é híbrida: o statusLine ancora o total verdadeiro; o JSONL dá o
formato (quais modelos, em que proporção, com cache exato). O custo por modelo é o total
fiel distribuído pelas proporções de custo bruto do JSONL — soma sempre fecha no total.

Sem snapshot do statusLine (skill instalada só com hooks, ou statusLine de terceiros não
encadeado), o relatório usa o custo bruto do JSONL e marca `cost.source = estimated_jsonl`
e `cost.fidelity = estimated`. Comunique isso.

## 2. Fluxo de eventos

```
statusLine (a cada update) ── grava ──▶ .snapshots/<session>.json   (custo cumulativo fiel)

SubagentStop ── aggregate.py --event subagent_stop ──▶ <data>/subagents/<session>__<agent>.json
   (parseia agent_transcript_path; custo estimado via JSONL)

SessionEnd  ── aggregate.py --event session_end  ──▶ <data>/sessions/<session>.json
   (parseia transcript main + lê snapshot fiel + rateia por modelo
    + agrega atribuição dos subagentes + escreve ledger.jsonl)
```

## 3. Modelo de custo

Preços por MTok em `pricing.json`. Custo bruto de um conjunto de tokens:

```
custo = input·P_in + output·P_out + cache_read·(P_in·0.1) + cache_write·(P_in·1.25)
```

(todos os preços convertidos de por-MTok para por-token). O multiplicador de cache write
assume cache de 5 min (1.25x); o JSONL não distingue 5m de 1h. Cache read = 0.1x input.

Reconciliação no SessionEnd: `fator = total_fiel / soma(custos_brutos)`; cada modelo recebe
`custo_bruto · fator`. Garante `Σ custo_por_modelo == total_fiel`.

## 4. Esquema dos relatórios JSON

### Sessão (`<data>/sessions/<session_id>.json`)

```json
{
  "schema_version": "1.2",
  "kind": "session",
  "session_id": "...",
  "cycle": "forja-c3",
  "project": "nome-do-projeto",
  "cwd": "/abs/path",
  "started_at": "ISO-8601 | null",
  "ended_at": "ISO-8601",
  "end_reason": "exit | clear | ...",
  "request_count": 42,
  "cost": { "total_usd": 19.57, "source": "statusline|estimated_jsonl", "fidelity": "authoritative|estimated" },
  "duration": { "api_ms": 4676000, "wall_ms": 12179000 },
  "code_changes": { "lines_added": 4215, "lines_removed": 513 },
  "usage_by_model": {
    "<model-id>": {
      "input_tokens": 0, "output_tokens": 0,
      "cache_read_tokens": 0, "cache_write_tokens": 0,
      "cost_usd": 14.69,
      "cost_source": "reconciled|estimated",
      "low_fidelity_tokens": ["input_tokens","output_tokens"],
      "pricing_key": "<chave em pricing.json>"
    }
  },
  "attribution": { "subagents": [ { "agent_type": "Explore", "cost_usd": 1.2, "count": 1, "share": 0.06 } ], "subagents_total_usd": 1.2, "note": "..." },
  "estimate_model": { "unique_context_tokens": 120000, "context_peak_tokens": 120000, "turns": 10, "context_resend_factor": 0.85, "thinking_measured": true },
  "context_peak_tokens": 120000,
  "totals": { "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "total_tokens": 0 },
  "fidelity_note": "..."
}
```

> `estimate_model` e `context_peak_tokens` so aparecem no Cursor (cost.source =
> `estimated_model`). No Claude com statusLine, o custo e' autoritativo e esses campos sao
> nulos/ausentes.

### Subagente (`<data>/subagents/<session>__<agent_id>.json`)

Mesma forma reduzida: `kind: "subagent"`, com `agent_id`, `agent_type`, `cost.source =
estimated_jsonl` (subagente não tem snapshot próprio de custo fiel).

### Ledger (`ledger.jsonl`, append-only)

Uma linha por sessão: `{date, session_id, project, total_usd, cost_source, total_tokens}`.
Base para `--render-week` e futuros rollups diários/mensais.

## 5. Layout de arquivos (por projeto)

```
<projeto>/.claude/finops/
├── current_cycle.json                   # ponteiro do ciclo ativo {id,label,status,started_at}
├── .snapshots/<session_id>.json         # custo fiel cumulativo (statusLine)
├── ledger.jsonl                         # append-only, 1 linha/sessão (inclui "cycle")
├── cycles/
│   └── <cycle_id>/cycle.json            # agregado idempotente do ciclo
└── <YYYY-MM-DD>/
    ├── sessions/<session_id>.json       # relatório consolidado da sessão (campo "cycle")
    └── subagents/<session>__<agent>.json
```

### Ciclos

Ciclo é a unidade de agregação da metodologia (projetos / ciclos / ADRs). Mecânica:

- `current_cycle.json` aponta o ciclo ativo; default `uncycled` quando ausente.
- No `SessionEnd`/`SubagentStop`, o relatório é carimbado com o `cycle` ativo.
- `cycles/<cycle_id>/cycle.json` é **recomputado** a cada `SessionEnd` varrendo os
  relatórios de sessão com aquele `cycle` (dedup por `session_id`) — idempotente, sem
  dupla contagem em reprocessamento (resume). Contém `sessions[]`, `session_count`,
  `totals`, `by_model` e `cost_fidelity` (`authoritative` vs `mixed_or_estimated`).
- CLI: `--cycle-start <id> [--label ...]`, `--cycle-current`, `--cycle-end`,
  `--render-cycle [id]`.
- O `cycle_id` pode espelhar o ciclo do Knowledge Repo (cross-reference por convenção;
  a skill não lê o repo — separação de responsabilidades).

## 6. Casos de borda

- **Sem snapshot:** custo cai para estimado (JSONL). Marcado e comunicado.
- **statusLine de terceiros já configurado:** não clobrar; encadear ou abrir mão do snapshot.
- **Modelo desconhecido em pricing.json:** normaliza (tira sufixo de data, casa família) e,
  por fim, cai em `default`. Adicione o id novo à tabela quando aparecer.
- **Linhas corrompidas / JSON inválido no transcript:** puladas silenciosamente.
- **Requests duplicados (streaming):** deduplicados por `uuid`.
- **Atribuição de subagente:** numerador estimado (JSONL) sobre denominador fiel →
  `share` é aproximado. Skills/plugins não são resolvíveis localmente (só o `/usage`
  interno do Claude Code os conhece).
- **Cache write 5m vs 1h:** assume-se 5m (1.25x). Para workloads com cache de 1h, ajuste
  `_meta.cache_multipliers` ou trate como aceitável (impacto pequeno após reconciliação).
- **Cursor sem `afterAgentThought`:** se os hooks de thinking não estiverem instalados, o
  output cai para o texto visível (subconta thinking). `thinking_fallback_ratio` permite uma
  correção grosseira, mas o ideal é instalar os 6 hooks.
- **preCompact ausente (sessão sem compactação):** `context_peak` fica 0 e `U` usa o conteúdo
  textual + overhead. Sessões longas sem compactação tendem a subcontar input — calibre
  `system_overhead_tokens` se necessário.
- **Falha não-fatal:** registrada em `.diagnostics/errors.log`; o hook ainda sai 0. Use
  `--doctor` para detectar "capturando mas sem dado".

---

## 7. Cursor adapter (fase 1)

### Fontes de dados no Cursor

| Sinal | Fonte | Fidelidade |
|---|---|---|
| Custo total da sessão | pricing × tokens estimados | **Estimada** |
| Breakdown por modelo | transcript + heuristica + `.live/` | **Estimada** |
| `duration_ms` (wall) | hook `sessionEnd` | **Fiel** |
| `context_tokens` por modelo | hook `preCompact` → `.live/` | **Proxy** (contexto, nao billing) |
| Turn count | hook `stop` → `.live/` | **Fiel** (contagem) |
| Custo autoritativo | statusLine com bloco `cost` | **Raro no Cursor** (opcional) |

O Cursor nao expoe hoje um equivalente ao `/usage` fiel. Transcripts em
`~/.cursor/projects/<workspace>/agent-transcripts/<id>/<id>.jsonl` usam formato
`role`/`message.content` sem bloco `usage` na maioria das sessoes.

### Parser em cascata + modelo agentico

1. **claude_jsonl** — `type: assistant` + `message.usage` (compatibilidade) → usa usage real
2. **cursor_jsonl** — `role` + `message.usage` se presente → usa usage real
3. **modelo agentico** (`estimated_model`, caso comum no Cursor) — quando nao ha usage nativo:
   - **output** por modelo = texto final medido (`afterAgentResponse`) **+ thinking medido**
     (`afterAgentThought`). Fallback: output do transcript (heuristica `len/4`), sem thinking.
   - **contexto unico** `U` = `max(input_visivel + output + system_overhead, context_peak)`.
     `context_peak` vem do `preCompact` (tamanho REAL da janela).
   - **input** = `U` lido 1x (fresh) **+** `U·(turnos−1)·context_resend_factor` relido (cache).
   - distribui input/cache por participacao de cada modelo no output.

#### Modelo de custo do Cursor (por que e' mais fiel)

O custo de um loop agentico e' dominado por (a) **thinking** (ignorado pela heuristica antiga,
que subcontava output ~10-17x) e (b) **reenvio de contexto** a cada turno, em maioria **cache
read** (a soma de texto do usuario nao capturava isso, subcontando input em ~1 ordem de
grandeza). O novo modelo torna esses dois termos explicitos.

Parametros calibraveis em `pricing.json` → `_meta.cursor_estimate`:

| Knob | Default | Significado |
|---|---|---|
| `context_resend_factor` | 0.85 | fracao media do contexto relida (cache) por turno subsequente |
| `system_overhead_tokens` | 1500 | system prompt + ferramentas nao vistos no texto |
| `thinking_fallback_ratio` | 0.0 | thinking assumido quando NAO ha `afterAgentThought` (0 = nao inventa) |

**preCompact e' OBSERVACIONAL:** `context_tokens` mede o contexto (janela), nao tokens
cobrados; alimenta `U`/`context_peak`, **nunca** vira `input_tokens` cru (isso inflava o
custo de toda sessao compactada — bug corrigido).

Campos extras no relatorio: `platform: "cursor"`, `parse_mode`, `estimate_model`,
`context_peak_tokens`, `cost.source`: `estimated_model` | `estimated_jsonl` | `statusline`.

### Fluxo de eventos (Cursor)

```
preCompact         ──▶ .live/<id>.json   (context_peak_tokens — sensor, NAO custo)
stop               ──▶ .live/<id>.json   (turn_count++)
afterAgentResponse ──▶ .live/<id>.json   (output_tokens medido)
afterAgentThought  ──▶ .live/<id>.json   (thinking_tokens medido)

subagentStop ── aggregate.py --platform cursor --event subagent_stop
               ──▶ .cursor/finops/<data>/subagents/<id>__<agent>.json
               ──▶ ledger.jsonl (linha kind=subagent)

sessionEnd ── aggregate.py --platform cursor --event session_end
             ──▶ .cursor/finops/<data>/sessions/<conversation_id>.json
             ──▶ ledger.jsonl + update cycle (incremental; --rebuild-cycle recomputa)
             ──▶ .diagnostics/health.json (heartbeat)
             ──▶ remove .live/<id>.json
```

Rollups (`--render-week`, `--render-cycle`) **somam o custo dos subagentes** (antes ficavam
de fora). O custo de subagente tem transcript proprio e nao esta no total da sessao.

### Mapeamento de campos (hooks Cursor)

| Cursor hook field | aggregate.py |
|---|---|
| `conversation_id` | `session_id` |
| `transcript_path` | parse principal (resolve se null) |
| `workspace_roots[0]` | `project_dir` / `.cursor/finops/` root |
| `subagent_type` | `agent_type` |
| `agent_transcript_path` | transcript do subagente; basename → `agent_id` |
| `duration_ms` | `duration.wall_ms` |
| `model` / `model_id` | modelo default para heuristica/modelo agentico |
| `context_tokens` (preCompact) | `context_peak_tokens` (sensor; alimenta `U`) |
| `text` (afterAgentResponse) | `output_tokens` medido |
| `text` (afterAgentThought) | `thinking_tokens` medido |

Resolucao de transcript quando `transcript_path` e null (CLI):

```
~/.cursor/projects/<sanitized-workspace>/agent-transcripts/<id>/<id>.jsonl
```

Tambem consulta `CURSOR_TRANSCRIPT_PATH` e glob em `~/.cursor/projects/*/agent-transcripts/`.

### Layout Cursor

```
<projeto>/.cursor/finops/
├── current_cycle.json
├── .live/<conversation_id>.json
├── .snapshots/<id>.json          # opcional (statusLine)
├── ledger.jsonl
├── cycles/<cycle_id>/cycle.json
└── <YYYY-MM-DD>/
    ├── sessions/<conversation_id>.json
    └── subagents/<id>__<agent>.json
```

### Instalacao

`scripts/install-cursor.py --apply` → `~/.cursor/hooks.json` (ou `--project`).

Nao registra statusLine por padrao. Para custo fiel futuro, apontar
`~/.cursor/cli-config.json` statusLine para `scripts/statusline.py` quando Cursor
passar a enviar bloco `cost` no payload.
