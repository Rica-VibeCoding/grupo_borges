# Auditoria do chat v2 · feed e streaming

**Prioridade** — Corrigir a retomada da conversa e a expiração do envio antes de otimizar a abertura. Uma sessão antiga pode continuar visível depois da reconexão, e uma confirmação ausente pode segurar as próximas mensagens indefinidamente (achados 1 e 2).

Revisão de leitura do commit `89a297a0`. Os cenários abaixo derivam do código e dos testes locais. Não medi tempos na VPS, no Safari ou no desktop. Os esforços são estimativas em pequeno (P), médio (M) e grande (G).

**O que já funciona** — A lista virtualiza as linhas, o corpo compara as propriedades por item e o Markdown tem `memo` (`apps/cockpit/components/feed/feed.tsx:84-94`, `apps/cockpit/components/feed/feed.tsx:220-234`, `apps/cockpit/components/feed/corpo-do-item.tsx:274-275`, `apps/cockpit/components/renderers/markdown.tsx:260-291`). O teste de acréscimo simples reprocessa 2 de 1.041 mensagens (`apps/cockpit/lib/spike/render-items-incremental.test.ts:226-244`). O proxy encaminha o sinal de cancelamento, o corpo do stream e `no-transform` (`apps/cockpit/lib/repasse-sse.ts:33-51`). Não encontrei evidência de que cada evento refaça todo o Markdown.

## 1. Reconexão mistura conversas do mesmo agente · bug · alta

**Cena** — O iPhone perde a rede na conversa A, no evento 900. No desktop, Rica retoma B, cujo último evento é 12. Ao voltar, o celular pode continuar mostrando A e anexar a próxima resposta de B.

**Prova** — O cliente envia `since_id` do acumulador, sem fixar a sessão na rota real. Em `replay-start`, publica `{ ...state, sessaoResolvida }` e depois faz `state.messages.concat(batch)`. A API resolve B de novo e aplica `id > 900`. O teste de cursor acima do máximo confirma o replay vazio. O teste de reconexão entre sessões começa com a antiga vazia. Um rewind na mesma sessão também pode passar despercebido, pois a conexão nova parte da sequência atual de resets.

`apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:78-82` · `apps/cockpit/lib/spike/canario-stream-controller.ts:113-119,165-188` · `apps/cockpit/lib/spike/canario-stream-cache.ts:80-96` · `apps/cockpit/lib/spike/canario-stream-cache.test.ts:228-244` · `apps/api/routers/agents.py:3047-3053,3072-3084` · `apps/api/tests/test_messages_stream.py:538-553` · `apps/api/db/store.py:2233-2252` · `apps/api/services/rewind.py:506-531`

**Correção · M**  
Vincular o cursor a uma sessão e a uma revisão persistente do histórico, atualizada também no rewind.  
Se divergirem, zerar mensagens, lote pendente e cursor antes de carregar a nova cauda. Testar A preenchida → B antiga e rewind com o celular desconectado.

## 2. Envio sem eco pode prender a fila · bug · alta

**Cena** — O POST é aceito, mas o agente fica em silêncio. Mesmo após 45 s, a bolha provisória pode continuar lá e o texto seguinte ficar na fila local.

**Prova** — O prazo só é aplicado por `reconciliaPendentes`, chamado quando mudam agente, mensagens ou anexos. O heartbeat só rearma o vigia. Enquanto `temPendencia(agentSlug)` for verdadeiro, o controle agenda outro exame em 3,5 s. O teste envelhece a pendência em 200 s e ainda obtém `true`. A fila só drena em `ocioso` ou `confirmado`.

`apps/cockpit/app/agente/[slug]/usa-eco-otimista.ts:47-59` · `apps/cockpit/components/shell/composer.tsx:409-427` · `apps/cockpit/lib/eco-pendente.ts:52,115-118,157-175` · `apps/cockpit/lib/eco-pendente.test.ts:159-179` · `apps/cockpit/lib/controle-envio.ts:28,152-177` · `apps/cockpit/lib/spike/canario-stream-controller.ts:236-238` · `apps/cockpit/components/shell/porta-de-envio.ts:123-125,229-237` · `apps/cockpit/components/shell/fila-de-envio.ts:125-132`

**Correção · M**  
Agendar a expiração por mensagem no registro da pendência e conferir o prazo ao voltar ao primeiro plano.  
Remover a prévia vencida, sinalizar entrega incerta e aceitar o recibo tardio sem reenviar automaticamente.

## 3. Reinício da API pula mensagens do intervalo · bug · alta

**Cena** — O agente termina enquanto a API está parada. Na configuração padrão, a resposta já escrita no JSONL pode ficar fora do chat mesmo após recarregar a página.

**Prova** — `jsonl_backfill_current` é falso por padrão. O watcher começa com `_offsets[str(jsonl)] = jsonl.stat().st_size`. O teste confirma arquivo preenchido, cursor no fim e zero eventos no banco. A rota lê o banco. A configuração efetiva da VPS não foi consultada.

`apps/api/config.py:63` · `apps/api/main.py:71-85` · `apps/api/orchestrator/jsonl_watcher.py:813-818,896-916` · `apps/api/tests/test_jsonl_backfill_current.py:105-112` · `apps/api/routers/agents.py:3078-3084`

**Correção · M**  
Persistir por arquivo a posição da última linha confirmada, com identificação de substituição e truncamento.  
Na partida, recuperar o intervalo em lotes idempotentes, sem reexecutar efeitos antigos de tarefas. Validar o caso em que não chega outra linha.

## 4. A última resposta pode ficar esperando outra escrita · bug · alta

**Cena** — Um bloqueio transitório do SQLite atinge a última linha do turno. O watcher volta a funcionar, mas a resposta só reaparece quando alguém movimenta aquele arquivo.

**Prova** — Na falha, o offset fica antes da linha e a exceção reinicia `_observar`. O caminho que falhou no fluxo normal não entra em `_catchup_paths`. A volta processa os caminhos de recuperação do boot e as mudanças novas. O próprio teste escreve `depois-do-lock` para provocar a recuperação.

`apps/api/orchestrator/jsonl_watcher.py:891-894,938-978,1028-1044` · `apps/api/tests/test_jsonl_watcher_supervisao.py:148-174`

**Correção · M**  
Registrar os caminhos ainda pendentes do lote antes de processá-lo e retirá-los só após sucesso.  
Ao religar, drenar a lista mesmo sem nova modificação. Testar uma única falha na última linha, sem escrita de estímulo.

## 5. Pergunta do MCP pode ficar sem resposta no chat · bug · alta

**Cena** — O agente pede uma escolha via `ask_user`. Rica pode ver “Esperando você” e o nome da pergunta, mas não consegue responder ao pedido identificado pelo servidor pelo próprio feed. A espera pode durar 25 minutos.

**Prova** — A API emite `ask_user` na abertura e ao vivo, depois aguarda `event.wait()` com `timeout=1500`. O controlador não assina esse evento. O item `ask-user` existente só mostra estado e perguntas. O backend espera respostas por `request_id`.

`apps/api/routers/ask_user.py:146-163,169-183` · `apps/cockpit/components/feed/execucao-do-item.ts:43-58` · `apps/api/routers/agents.py:3133-3143,3254-3259` · `apps/cockpit/lib/spike/canario-stream-controller.ts:178-242` · `apps/cockpit/components/feed/linha-do-agora.tsx:72-82` · `apps/cockpit/components/feed/corpo-do-item.tsx:262-269` · `apps/cockpit/components/renderers/alvo-da-execucao.ts:48-60`

**Correção · M**  
Consumir os eventos por `request_id` e reconciliar a lista pendente com as atualizações de resposta e expiração.  
Exibir as opções uma vez, enviar ao endpoint de resposta e desativar a interação se o outro dispositivo já respondeu.

## 6. Primeira mensagem espera o replay inteiro · performance · alta

**Cena** — Ao abrir um link direto no celular, a área do chat pode ficar branca mesmo depois de começarem a chegar mensagens. Pela lista de agentes já existe pré-aquecimento, mas a primeira exibição ainda espera o lote completo.

**Prova** — O layout aguarda a frota e a página aguarda o agente. O chat pede até 300 eventos recentes. Entre `beginReplay()` e `endReplay()`, `flush()` retorna sem publicar. O teste recebe `message` e ainda encontra `messages: []`. O estado inicial sem histórico devolve `'nada'`.

`apps/cockpit/app/layout.tsx:54-62` · `apps/cockpit/app/agente/[slug]/page.tsx:55-58,135-147` · `apps/cockpit/components/shell/tropa-ao-vivo.tsx:91-104` · `apps/cockpit/lib/preaquece-conversa.ts:46-66` · `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:78-82` · `packages/cockpit-core/src/stream-coalescer.ts:63-69,100-110` · `apps/cockpit/lib/spike/use-canario-stream.test.ts:117-126` · `apps/cockpit/lib/decide-vazio.ts:24-32` · `apps/api/routers/fleet.py:337-355`

**Correção · G**  
Entregar primeiro uma janela pequena que cubra a última troca visível e permita montar a conversa sem esperar toda a frota.  
Carregar blocos anteriores em segundo plano ou ao subir. Medir do toque à primeira fala legível em abertura direta e troca pela lista.

## 7. O stream da frota repete o conteúdo pesado · performance · alta

**Cena** — Rica acompanha um agente pelo 4G. A saída extensa de uma ferramenta pode chegar pelo feed enxuto e novamente pelo canal global, junto com saídas dos outros agentes.

**Prova** — O provedor abre `/api/stream`. A consulta seleciona o `payload` completo e a rota executa `json.dumps(ev, ...)` no gerador assíncrono. O cliente faz `JSON.parse(raw)` inclusive para `jsonl:user` e `jsonl:assistant`. O corte de resultados e a remoção de campos ficam na rota de mensagens.

`apps/cockpit/components/shell/frota-provider.tsx:10-18` · `apps/cockpit/lib/usa-frota-ao-vivo.ts:98-113,135-154` · `apps/cockpit/lib/frota-activity.ts:20-34,95-113` · `apps/api/db/store.py:1896-1920` · `apps/api/routers/stream.py:51-74` · `apps/api/routers/agents.py:3056-3063`

**Correção · M**  
Oferecer uma projeção de atividade para a frota com ID, agente, estado e detalhe curto. Calcular a classificação perto da ingestão.  
Manter os recibos de entrega e consumidores do formato completo em caminhos compatíveis. Comparar bytes dos dois canais no mesmo turno.

## 8. Verificação de ferramentas cresce de forma quadrática · performance · alta

**Cena** — Em uma conversa longa mantida aberta, cada novo lote exige mais trabalho no celular, mesmo com poucas linhas visíveis.

**Prova** — `state.messages.concat(batch)` conserva a sessão inteira após a carga inicial. `encerraOrfas` percorre o histórico e avalia `[...vistos].some(...)` para cada resposta, antes até de verificar as ferramentas. Com 300 respostas de IDs distintos no mesmo fluxo, são 0 + … + 299 = 44.850 referências copiadas por chamada. Além disso, o mapa de resultados e os textos do usuário são refeitos.

`apps/cockpit/lib/spike/canario-stream-controller.ts:113-119` · `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:138-139,162-166` · `apps/cockpit/components/feed/orfas-do-turno.ts:55-81` · `packages/cockpit-core/src/render-items.ts:178-208` · `apps/cockpit/app/agente/[slug]/usa-eco-otimista.ts:55-59` · `apps/cockpit/lib/textos-do-usuario.ts:25-50`

**Correção · P**  
Substituir a cópia por uma consulta ao tamanho do conjunto e a `has`. Com um único ID posterior, comparar com o da resposta atual, inclusive quando este faltar.  
Testar IDs repetidos, respostas sem ID e subagentes. Medir separadamente as outras passagens lineares antes de criar novos índices.

## 9. Perda de conexão parece silêncio do agente · ux · alta

**Cena** — Na mudança de Wi-Fi para rede móvel, o histórico continua na tela e o chat pode seguir dizendo “Pensando”. Se a abertura ainda não terminou, a área pode ficar vazia. Falta indicação de que o feed está desatualizado.

**Prova** — O controlador publica `status: 'reconnecting'` preservando `isRunning`. A retomada por visibilidade chama `connect()` diretamente. No chat, `status` alimenta a decisão de vazio, enquanto a linha de atividade recebe o estado da frota e do turno. A tela de voz já tem aviso de reconexão.

`apps/cockpit/lib/spike/canario-stream-controller.ts:145-155,249-256` · `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:225-241,253-263` · `apps/cockpit/lib/decide-vazio.ts:28-32` · `apps/cockpit/components/feed/linha-do-agora.tsx:72-82` · `apps/cockpit/components/conversa/tela-conversa.tsx:139`

**Correção · P**  
Mostrar “Reconectando…” junto ao chat, inclusive sem histórico, e qualificar a atividade como último estado conhecido.  
Sinalizar a retomada ao sair do fundo e remover o aviso após sincronizar. Distinguir conexão perdida de agente desligado.

## 10. Subir a conversa termina no corte de 300 eventos · ux · média

**Cena** — Depois de muitas ferramentas, Rica procura a instrução que iniciou o trabalho. Chega ao topo sem conseguir buscar o trecho anterior nem saber se a sessão realmente começou ali.

**Prova** — A rota pede `recentes: true` com limite 300. O banco escolhe os últimos eventos e o SSE avança por `id > ?`. Ferramentas consecutivas viram um só item, então 300 eventos podem render bem menos de 300 linhas. `aoRolar` apenas atualiza distância, novidades e âncora.

`apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:78-82` · `apps/cockpit/lib/preaquece-conversa.ts:46` · `apps/api/db/store.py:2233-2245,2255-2272,2283-2288` · `apps/api/tests/test_messages_stream.py:666-693` · `apps/cockpit/components/feed/grupo-ferramentas.ts:140-162` · `apps/cockpit/components/feed/feed.tsx:104-126`

**Correção · G**  
Adicionar paginação retroativa por sessão, com cursor anterior e indicação de fim real, independente do cursor ao vivo.  
Ao inserir o lote no topo, preservar a primeira chave visível e seu deslocamento. Reconciliar grupos na junção e descartar respostas de sessões antigas.

## 11. Repetição após falha pode duplicar uma bolha · bug · média

**Cena** — A API grava a resposta, mas falha ao atualizar o estado do agente. Quando o watcher relê a linha, o mesmo texto pode aparecer duas vezes com a mesma chave visual.

**Prova** — No caminho padrão, `insert_task_event` ocorre antes de lifecycle, heartbeat e checkpoint. O offset só avança após essas etapas. Sem `content_hash`, a nova tentativa faz outro `INSERT` com ID maior. O filtro do cliente aceita esse ID e `chaveDe` reutiliza o UUID. O teste de reconexão cobre a repetição do mesmo ID.

`apps/api/orchestrator/jsonl_watcher.py:1028-1044,1082-1116` · `apps/api/db/store.py:1345-1366,1386-1403` · `apps/cockpit/lib/spike/canario-stream-controller.ts:194-206` · `apps/cockpit/components/feed/chave.ts:40-41` · `apps/cockpit/components/feed/reconexao.test.ts:98-125`

**Correção · M**  
Tornar a gravação idempotente por agente, sessão, tipo e UUID. Para linhas sem UUID, usar identidade estável da linha.  
Controlar separadamente os efeitos pendentes para que a repetição complete o trabalho. Testar falha depois do primeiro INSERT e conferir uma única bolha.

## 12. Aviso de fila some antes do consumo · bug · média

**Cena** — Rica manda uma frase durante um turno. A bolha ainda diz “na fila”, mas o aviso do campo pode desaparecer antes de o agente consumir a mensagem.

**Prova** — A observação direta distingue `fila` de `user`. Já `textosDoUsuario` inclui `queued` e repassa só texto e hora. A reconciliação avisa por texto e `confirmarPorEco` injeta `{ id: Date.now(), papel: 'user' }`. Se a fila já tinha sido confirmada, esse segundo caminho pode apagar `fila` com o próprio recibo de entrada.

`apps/cockpit/components/feed/corpo-do-item.tsx:140-148` · `packages/cockpit-core/src/render-items.ts:610-614` · `apps/cockpit/lib/leitura-do-envio.ts:56-61` · `apps/cockpit/lib/textos-do-usuario.ts:25-34` · `apps/cockpit/lib/eco-pendente.ts:160-178` · `apps/cockpit/lib/usa-envio.ts:40-43` · `apps/cockpit/lib/controle-envio.ts:126-134,288-299` · `apps/cockpit/lib/envio.ts:232-243` · `apps/cockpit/components/shell/composer.tsx:197-201` · `apps/cockpit/components/shell/aparencia-envio.ts:163-181`

**Correção · M**  
Preservar ID real, sessão e papel do evento durante a reconciliação. Deduplicar o mesmo recibo observado pelos dois caminhos.  
Testar as duas ordens de chegada. A marca deve persistir até haver evidência de consumo.

## 13. Importação cronológica pode esconder a resposta mais recente · bug · média

**Cena** — Com `jsonl_backfill_current` ligado, uma resposta recente já está no banco quando uma mensagem mais antiga é recuperada. A ordem do replay pode fazer a resposta recente sumir do feed. O recurso é opcional e vem desligado por padrão.

**Prova** — O teste insere primeiro “recente” e exige a ordem “anterior, recente” depois da importação. Com IDs 1 e 2, isso produz a sequência 2 → 1. A API ordena por horário no replay inicial, mas o acumulador avança o maior ID já no `push` e o cliente descarta `payload.id <= lastId`, inclusive durante o replay.

`apps/api/config.py:63` · `apps/api/tests/test_jsonl_backfill_current.py:93-102` · `apps/api/db/store.py:2255-2260,2283-2288` · `apps/api/routers/agents.py:3097-3103` · `packages/cockpit-core/src/stream-coalescer.ts:88-97` · `apps/cockpit/lib/spike/canario-stream-controller.ts:191-206` · `apps/cockpit/lib/spike/use-canario-stream.test.ts:225-262`

**Correção · M**  
Separar a ordem visual do cursor de transporte. No replay inicial, deduplicar por identidade e confirmar o cursor máximo ao terminar o lote.  
Se a carga inicial cair no meio, refazê-la sem pular IDs menores ainda não recebidos. Cobrir 2 → 1 → 3 com o controlador real.

## 14. Expandir uma execução pode pular o início · ux · média

**Cena** — No fim do chat, Rica abre um diff maior que uma tela e não rola imediatamente. O feed pode levá-lo às últimas linhas justo quando começa a ler o topo.

**Prova** — A expansão muda `aberta` e monta o corpo. O toque pausa o seguidor, mas a saída agenda `seguirOFim()` após 300 ms. Se não houve rolagem que desmarque `coladoRef`, a expansão conta como distância até o fim. Acima de uma tela, `modoDeSeguir` escolhe `'salto'`.

`apps/cockpit/components/renderers/linha-execucao.tsx:159-165,197-201,245-256` · `apps/cockpit/components/feed/feed.tsx:104-125,143-158` · `apps/cockpit/components/feed/use-seguir-o-fim.ts:28-65` · `apps/cockpit/components/feed/seguir-o-fim.ts:36,77-86`

**Correção · M**  
Antes de expandir, ancorar o cabeçalho tocado e suspender a retomada automática durante a leitura.  
Retomar quando o usuário voltar ao fim. Validar com diff longo, grupo animado e movimento reduzido.

## 15. Bolha provisória invalida o processamento incremental · performance · média

**Cena** — Enquanto a confirmação demora, o agente continua emitindo passos. Cada lote novo pode reconstruir o histórico no momento em que Rica está digitando outra mensagem.

**Prova** — `comEco` anexa objetos provisórios recém-criados. Quando chega um evento real, a posição do último provisório muda ou ele é recriado. `samePrefix` compara a última referência anterior e falha. Assim, `boundary = 0` e `buildRenderItems` recebe tudo. O comparador de linha também rejeita objetos novos, mesmo que tenham o mesmo conteúdo.

`apps/cockpit/app/agente/[slug]/usa-eco-otimista.ts:61-71,92-104` · `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:136-139` · `apps/cockpit/lib/spike/fronteira-da-cauda.ts:23-28` · `apps/cockpit/lib/spike/render-items-incremental.ts:167-173,193-203` · `apps/cockpit/components/feed/mesmo-item.ts:80-88`

**Correção · M**  
Manter o classificador incremental sobre a sequência real e compor as prévias separadamente, com identidade estável por envio.  
Estender o teste de 1.041 eventos com uma pendência, vários passos e o eco. Conferir o volume reprocessado e a ausência de bolha dupla.

## 16. Chat e voz mantêm dois streams do mesmo agente · performance · média

**Cena** — Rica abre a voz e volta ao texto. O painel de voz continua montado e recebe as mesmas mensagens. Ao visitar vários agentes, conexões já sem leitores ainda podem trabalhar por 30 s.

**Prova** — O chat pede 300 eventos e a voz 500. O limite integra `streamKey`. O painel passa `!ativa` ao modo de voz, mas a assinatura permanece incondicional. Cada conexão consulta o SQLite, inclusive os rewinds, e espera 250 ms por ciclo. O teste comprova o fechamento após o prazo ocioso.

`apps/cockpit/components/conversa/pager-do-agente.tsx:64,143-147,180-189` · `apps/cockpit/components/conversa/tela-conversa.tsx:80` · `apps/cockpit/components/conversa/use-modo-conversa.ts:40-59` · `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:78-82` · `apps/cockpit/lib/preaquece-conversa.ts:46-66` · `apps/cockpit/lib/spike/canario-stream-cache.ts:33-47,128-139` · `apps/cockpit/lib/spike/canario-stream-cache.test.ts:121-145` · `apps/api/routers/agents.py:2686,3150-3155,3284` · `apps/api/db/store.py:2165-2175,2246,2262-2272`

**Correção · M**  
Compartilhar a assinatura ao vivo por agente e sessão, buscando a profundidade extra da voz sob demanda.  
Separar o prazo do cache local da vida da conexão ociosa. Na API, acordar leitores após a gravação, preservando cursor e heartbeat.

## 17. Troca descarta o replay que a API já prepara · performance · média

**Cena** — Ao retomar outra conversa, o cliente fecha o canal que acabou de anunciar a troca e aguarda nova conexão para receber o histórico.

**Prova** — Após `conversa-trocada`, a API consulta a nova cauda e inicia outro replay na mesma conexão. O cache chama `recomeca()`, descarta o controlador e abre outro. O teste exige `velha.closed === true` e ignora a mensagem 12 da fonte anterior. O trabalho que chega a ser feito na primeira conexão depende do momento do cancelamento.

`apps/api/routers/agents.py:3179-3212` · `apps/cockpit/lib/spike/canario-stream-cache.ts:71-98` · `apps/cockpit/lib/spike/canario-stream-controller.ts:225-234,264-276` · `apps/cockpit/lib/spike/canario-stream-cache.test.ts:198-224`

**Correção · M**  
No evento de troca, iniciar nova geração e limpar mensagens, cursor e lote sem fechar o canal. Aceitar o replay que vem a seguir se a sessão coincidir.  
Manter a reabertura como recuperação caso o replay não comece ou a conexão caia.

## 18. Botão de novidades conta linhas da lista · ux · média

**Cena** — Lendo acima do fim, Rica vê “mensagens novas” quando só surgiu uma delegação. Se uma delegação sai e uma resposta entra no mesmo lote, o tamanho pode ficar igual e o aviso não acende. Uma ou cinco respostas recebem o mesmo rótulo.

**Prova** — `itens.length > contagemRef.current` ativa um booleano. A lista inclui delegações e agrupa várias ferramentas. O botão escolhe entre `'mensagens novas ↓'` e `'↓'`. A seta sozinha exige distância maior que uma tela.

`apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx:205-220` · `apps/cockpit/components/feed/grupo-ferramentas.ts:140-162` · `apps/cockpit/components/feed/feed.tsx:114-136,143-148,284` · `apps/cockpit/components/feed/ancora.ts:55-57` · `apps/cockpit/components/feed/botao-volta-ao-fim.tsx:42-50,63-72`

**Correção · M**  
Guardar a última fala vista por sessão e contar IDs inéditos de respostas visíveis, excluindo histórico inserido no topo, replays, prévias e atividade técnica.  
Mostrar a contagem com rótulo acessível e zerar quando a última fala estiver visível.

## 19. Pausa antes do primeiro áudio pode ser ignorada · bug · média

**Cena** — Rica toca para ouvir uma resposta e pausa antes de chegar o primeiro trecho. A bolha pode indicar pausa enquanto o som começa no iPhone.

**Prova** — A bolha marca `tocando` antes de pedir o áudio. O botão chama a função global `pausa()`, que apenas pausa o elemento. A variável `pausada` da sequência continua falsa. Quando o SSE entrega uma URL, `enfileira` chama `toca()`. O teste de pausa usa o método da sequência, diferente do caminho do botão.

`apps/cockpit/components/feed/bolha-voz.tsx:90-101,126-146,167-179` · `apps/cockpit/components/feed/stream-voz.ts:72-74` · `apps/cockpit/components/feed/reprodutor-unico.ts:85-90,123-131,158-180,192-200` · `apps/cockpit/components/feed/reprodutor-apoio.test.ts:41-53`

**Correção · P**  
Guardar a sequência ativa na bolha e usar seus métodos de pausa e retomada. Encerrá-la ao desmontar junto com o cancelamento do stream.  
Testar pausa antes do primeiro áudio e entre sentenças, entregando o próximo trecho com a bolha já pausada.

## 20. Síntese de voz faz I/O síncrono no loop da API · performance · baixa

**Cena** — Ao ouvir uma resposta longa, cada sentença pode disputar o loop da API com a entrega de mensagens. Em disco lento, a gravação do log pode atrasar outros streams. A duração desse bloqueio não foi medida.

**Prova** — `_stream_tts` pode chamar `_minimax_do_agente` diretamente, lendo YAML e arquivo de configuração. A síntese chama `_registra_uso`, que faz `mkdir`, `open` e `write` síncronos. O cálculo dos picos já usa `asyncio.to_thread`.

`apps/api/routers/tts.py:235-255,275-276,286-310,354-355,497-513,579-587,607-610` · `apps/cockpit/components/feed/stream-voz.ts:93-109`

**Correção · P**  
Mover leitura e interpretação das configurações para uma thread e encaminhar os registros de uso a um escritor fora do loop.  
Preservar a atualização de voz por pedido e verificar a cadência do heartbeat durante uma síntese longa.

---

**Verificação local** — 560 testes passaram no Node (feed, renderers, stream, envio e core), 51 no pytest (mensagens, importação e watcher), sem falhas. O teste opcional que compara replays reais foi pulado por falta de `FEED_ENXUTO_REPLAYS` (`apps/cockpit/lib/spike/feed-enxuto.test.ts:134-138`). Os testes citados demonstram partes dos cenários. Os efeitos que dependem da combinação entre cliente e API ou do gesto na tela foram deduzidos do código.
