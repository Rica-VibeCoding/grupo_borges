---
name: conversas-do-cockpit
description: Histórico paginado do agente no cockpit — lista lenta, carregar conversas e mensagens anteriores, busca/favoritas, catálogo SQLite, Nova conversa, Retomar, estacionar, briefing e trava de uso. Usar quando o Rica falar de puxar conversa antiga, carregamento lento, botão de continuar sumido, troca de conversa ou Telegram/MCP que caiu após trocar.
---

# conversas-do-cockpit

Desenho completo e histórico das fases: `docs/conversas/PLANO.md` (ler só quando for mexer no desenho).

## Mapa

- API: `apps/api/routers/conversas.py` — lista `GET /{slug}/conversas`, leitura `/{id}/leitura`, `POST /nova`, `POST /{id}/retomar`, `POST /estacionar` (o `scripts/estacionar.sh` chama), `GET /operacao` (fase da troca, a tela consulta a cada 2 s), `GET /{id}/briefing` (gancho SessionStart).
- `services/conversas.py` (resumos, filtros e trava), `services/conversas_catalogo.py` (catálogo persistente), `services/conversas_cursor.py` (cursores), `services/conversas_leitura.py` (mensagens por página), `services/operacao_conversa.py` (fases e prazos), `services/troca_claude.py` (nota pelo Haiku, `/resume` na sessão, limpeza de tarefas em segundo plano).
- Sessão viva: `services/claude_runtime.py` lê o `~/.claude/sessions/<pid>.json` do processo no pane (formato interno do CC: pode mudar de versão).

## Como a troca funciona (desde 17/12/2026)

1. **Troca na hora, nota depois** (sessão confirmada pelo processo vivo): antes do `/clear` ou `/resume` a conversa que sai é marcada (`estacionada_em`, nota vazia; conversa sem fala não é marcada) e, com o comando entregue, o Haiku (`claude -p --safe-mode`, sem ferramentas, sem sessão gravada, segredos mascarados, prazo 20 s, uma nova tentativa) escreve em segundo plano título ≤6 palavras e nota ≤200 caracteres lendo o fim do JSONL dela. Comando nem entregue desfaz a marca; falha do Haiku deixa a conversa sem nota, com o título da ordem de queda, e registra no log. Sem confirmação da sessão, o cockpit ainda pede a nota ao próprio agente e espera (~30 s no Opus). Na Nova a fase vira `pronta` antes do `/rename`, que é melhor esforço.
2. **Retomar:** para tarefas em segundo plano da conversa que sai (regra do Rica: morrem na troca) e manda `/resume <id>` na sessão viva — MCPs e bot do Telegram não reiniciam. Medido: 8 s no Fluyt Pós. Falha técnica do `/resume` ou tarefa que não dá pra parar com segurança → caminho antigo (derruba e sobe com `--resume <id>`).
3. Agente ocupado sem `forcar` → 409 `ocupado`, nunca derruba. Relaunch recusa 409 `operacao_em_curso` durante uma troca.

## Checkpoint: várias sessões, uma conversa só (Rica, 26/12/2026)

O Checkpoint dá `/clear`, e o CC abre outro arquivo. Para o Rica é a mesma conversa; só o botão Nova conversa cria outra. `services/checkpoints.py` segue a corrente gravada em `~/.local/state/checkpoint/medicao.jsonl`:

- **Lista:** só a ponta aparece, com os turnos somados. Parte antiga volta à lista se virar a conversa em uso ou for escrita mais de 2 min depois do Checkpoint.
- **Nome:** nome dado pelo Rica > estacionada > `/rename` > título da nota do Checkpoint > automático do CC. Nome do Rica e ⭐ passam para a parte nova uma vez só, no inventário do catálogo.
- **Leitura e chat:** acabou uma parte, continuam na de antes (cursor `<parte>~<cursor>`; no chat, os eventos saem com o id da sessão pedida).
- **Excluir** manda todas as partes para a lixeira.
- Aviso de máquina (tarefa que acabou, plugin, cabeçalho de recado) não dá nome a conversa nenhuma.

## Armadilhas

- **"Continuar esta" sumiu / "Em uso em outro lugar":** conversa escrita há menos de 120 s (`ESCRITA_RECENTE_SEGUNDOS`) que não é a atual fica 🔒. Religar o agente escreve no JSONL e trava a conversa por 2 min. Esperar e reabrir.
- **Telegram não volta depois de religar:** o CC guarda falha de plugin por 15 min entre processos e pula o plugin. `/mcp reconnect all` resolve (o Recarregar do painel de MCP já manda). No Arsenal a Nova conversa religa o processo, e o vigia de `maquina/agentes.py` manda `/mcp reconnect plugin:telegram:telegram` sozinho; o resultado fica em `~/.local/state/cockpit-maquina/reconnect.log`.
- **Mensagem chega e não vira turno depois da troca:** o CC às vezes deixa a fila parada (`enqueue` sem `dequeue` no fim do JSONL, agente ocioso; Bambu, 17/12). O vigia único `maquina/vigia.py` (`vigia.timer`, 30 s; nas três máquinas) manda Esc, só com o agente ocioso, grava a prova em `~/.local/state/cockpit-maquina/vigia/` e avisa pelo Avisos da Tropa. Tela `/login` aberta pelo CC após OAuth 401 segura a fila do mesmo jeito; o vigia fecha. Up/Enter não entram: com a fila vazia, reenviariam a mensagem velha do histórico. Detalhe: `ze-shared/memory/shared_mensagem_no_meio_do_turno_nao_vira_turno.md`.
- **`NO_COLOR=1` no ambiente do agente** pode impedir o driver de ver a caixa vazia e empurrar o Retomar para o caminho de religar (os agentes do Arsenal tiram a variável).

## Histórico paginado

- Lista e leitura: `limite=20` por padrão (máximo 100), `cursor` opaco, `proximo_cursor=null` no fim. A lista mantém **30 dias + favoritas**, não 30 conversas; busca por todas as palavras, sem distinguir caixa/acento, sobre título e nota do conjunto permitido.
- `conversa_catalogo` no SQLite guarda resumo e posição lida do JSONL. O observador de arquivos avisa mudanças; reconciliação a cada 15 s recupera alterações perdidas. Importação inicial em lotes, sem bloquear a resposta. JSONL é a fonte; `conversa_meta` continua guardando escolhas do usuário.
- `indexando` indica catálogo incompleto; `erros_indexacao` conta arquivos que falharam. Arquivo ilegível não impede os saudáveis. Conferir o registro `Catálogo de conversas` e permissões do arquivo antes de reiniciar ou apagar qualquer coisa. A reconciliação tenta recuperá-lo.
- A resposta traz `conversa_atual` separada: não ocupa a página. O cliente antigo `fetchConversas` a mescla para os consumidores de “Em uso”; não é mais uma consulta à lista inteira.
- Cursores são temporários: reiniciar a API os invalida. 400 = cursor inválido/expirado; 409 = lista ou arquivo mudou. A tela recomeça de modo limitado, sem perder de imediato as linhas já abertas. Acrescentar conteúdo ao fim mantém a posição da leitura; substituição/truncamento invalida o cursor.
- Página de mensagens vazia **com cursor** não é fim: pode ser trecho só de ferramentas. A tela atravessa até 5 trechos e oferece “Continuar procurando”. IDs estáveis distinguem falas iguais.
- Cliente: `components/gaveta/loja-do-historico.ts`, `loja-da-leitura.ts`, `paginas-do-historico.ts` e `usa-rolagem-do-historico.ts`. Dados e posição ficam separados por agente/filtro/busca; reabrir revalida sem esvaziar a tela.
- `gatilho-do-lote.ts`: uma entrada do marcador pede um lote. Não recriar o observador ao mudar `pode` nem disparar com visibilidade antiga após a resposta: isso encadeia todas as páginas. Testar rolagem única e Enter no botão, com a observação seguinte atrasada. Foco na gaveta usa `--ck-gv-foco`; o fio global é transparente nesse escopo.
- Consultar somente a primeira página não precisa analisar todos os históricos. Pendências usam os resumos da página; o filtro explícito de pendências é a exceção. A espera pelo Git tem orçamento compartilhado de 250 ms na lista e na conversa atual; sondas lentas continuam em segundo plano, com fila limitada e sem duplicar por repositório. `pendencia=null` significa desconhecida, não zero; o filtro explícito responde 503 se faltarem dados. Retomar/excluir continuam conferindo a sessão viva no momento da ação.

Referências: [SQLite — paginação por posição](https://www.sqlite.org/rowvalue.html) · [React — busca e armazenamento temporário de dados](https://react.dev/reference/react/useEffect#what-are-good-alternatives-to-data-fetching-in-effects).

## Testar e publicar

- `cd apps/api && .venv/bin/python -m pytest -q tests/test_conversas_*.py`
- Interface: `cd apps/cockpit && node --test components/gaveta/*.test.ts` e `pnpm exec tsc --noEmit`; cliente: `cd packages/cockpit-core && node --test src/*.test.ts`.
- Na tela, Canário com `browser-harness`: lista em 3 páginas sem repetição, busca além da primeira página, favoritas/concluídas, mensagens anteriores sem salto e reabertura preservando posição. Confirmar o cartão atual enquanto a indexação acontece. Não retomar/excluir conversa real para testar; usar cenário descartável autorizado.
- Publicação VPS: `cockpit-api` (8002) antes do front, depois `scripts/publicar-cockpit.sh`. Não compilar sobre `.next` em uso. Outros computadores têm publicação própria; não presumir que receberam a versão da VPS.
