# Politica de dados do finops-tracker

Documento de referencia (antes citado como `docs/FINOPS.md`). Define o que e' o produto,
o que pode ser versionado e como a captura e' distribuida.

## O que o produto e' (e o que NAO e')

- **E':** telemetria de tokens por sessao/subagente, com breakdown por modelo.
- **Custo:** **autoritativo** apenas no **Claude Code com statusLine** (mesmo accounting do
  `/usage`). No **Cursor** o custo e' um **modelo estimado** — use como **tendencia**, nunca
  como fatura. Nao tome decisao financeira tratando o numero do Cursor como exato.

## Camadas de dados

| Camada | Conteudo | Versionar? |
|---|---|---|
| Raw (`.cursor/finops/`, `.claude/finops/`) | sessoes, subagentes, ledger, ciclos, `.live/`, `.snapshots/`, `.diagnostics/` | **NAO** — gitignored |
| Resumo sanitizado (`docs/finops/summary.{md,json}`) | agregados sem PII (data, plataforma, modelo, custo, tokens, nº de sessoes) | **SIM** |

Gere o resumo versionavel com:

```bash
python3 scripts/summarize.py --input .cursor/finops --input .claude/finops --out docs/finops --format both
```

A sanitizacao e' por **allowlist** (so campos agregados saem) + guarda de redacao de PII
derivada do ambiente (usuario corrente, HOME, caminhos POSIX/Windows, e-mails). Nenhum nome
de usuario fica hardcoded.

## Distribuicao da captura (per-dev x projeto)

Os hooks de captura sao **comando local** que escreve dados crus na maquina. Dois modos:

| Modo | Onde grava os hooks | Quem captura | Recomendacao |
|---|---|---|---|
| **Global** (default) | `~/.cursor/hooks.json` / `.claude/settings.json` local | so voce, na sua maquina | **Recomendado.** Per-dev, nao versionado. |
| **Projeto** (`--project`) | `<repo>/.cursor/hooks.json` (versionado) | todos os devs **e cloud agents** | Use de forma deliberada. |

**Trade-off do `--project`:** o `hooks.json` entra no git, entao todo mundo (e cloud agents
em CI) passa a capturar e gravar `.cursor/finops/` cru dentro do checkout. Os dados crus
continuam **gitignored** (nao sobem), mas sao **gerados** em ambientes efemeros. Prefira o
modo global salvo se o time decidiu padronizar captura no repo conscientemente.

> Regra pratica: **dado cru e' sempre gitignored**; **so o resumo sanitizado e' versionado**;
> o modo de hook muda apenas *quem roda a captura*, nao *o que e' versionado*.

## `.gitignore` sugerido

```gitignore
.cursor/finops/
.claude/finops/
!docs/finops/
```

## Observabilidade

- `python3 scripts/aggregate.py --platform cursor --doctor` — sessoes gravadas, sessoes sem
  custo/tokens, ultimo `parse_mode`/`cost.source` e ultimos erros.
- Falhas nao-fatais ficam em `.cursor/finops/.diagnostics/errors.log` (o hook ainda sai 0).
