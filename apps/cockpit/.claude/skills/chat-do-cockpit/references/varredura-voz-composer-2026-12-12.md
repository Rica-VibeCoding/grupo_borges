# Voz, composer e entrega no cockpit v2

**Prioridade imediata** — manter o microfone sob controle, preservar a fala inteira e impedir que uma resposta perdida gere outra ordem ao agente. Começaria pelos achados 1, 2 e 5, que afetam a gravação, o conteúdo da ordem e a continuidade da conversa.

Auditoria estática do commit `89a297a0`. Rodei 313 testes unitários existentes em 15 arquivos do cockpit, todos aprovados pelo executor do projeto (`apps/cockpit/package.json:15`). Os exemplos abaixo descrevem caminhos do código. Sem sessão em produção ou iPhone físico, não medi latência, quadros por segundo nem abertura do teclado. P, M e G indicam esforço pequeno, médio e grande.

**O que já funciona no código**

- A referência de Telegram/WhatsApp aqui é o gesto. Segurar inicia o pedido de captura, 72 px à esquerda armam o descarte e 56 px para cima armam a trava. O toque curto também trava. A decisão ocorre ao soltar (`apps/cockpit/components/shell/usa-gesto-de-voz.ts:50-68,73-119`, `apps/cockpit/components/shell/voz.ts:69-79,122-126`).
- O cockpit prevê revisão do ditado (`docs/cockpit-v2-composer.md:315-329`). O envio explícito cria a bolha otimista com a marca de voz antes do POST (`apps/cockpit/components/shell/composer.tsx:389-427`). A bolha de reprodução lê a resposta do agente (`apps/cockpit/components/feed/bolha-voz.tsx:25-26,106-126`).
- Se o navegador só oferece MP4, a seleção aceita esse formato. O teste cobre AAC com `mp4a.40.2`, normalização de `video/mp4` e assinatura `ftyp` (`apps/cockpit/components/shell/voz.test.ts:214-236,370-380`). O cliente manda `voice.mp4` e a API aceita `audio/mp4` antes da conversão (`packages/cockpit-core/src/api.ts:515-529`, `apps/api/routers/agents.py:3440-3441,3902-3918`).
- O texto comum e o ditado revisado têm rascunho por agente e por modo (`apps/cockpit/lib/usa-rascunho.ts:35-38,84-113`, `apps/cockpit/lib/usa-rascunho.test.ts:6-19`). Enter envia no desktop, Shift+Enter quebra linha e a guarda de composição cobre o código 229. No toque, Enter envia com anexo (`apps/cockpit/components/shell/campo-do-composer.tsx:200-237`, `apps/cockpit/components/shell/usa-teclado-touch.ts:14-28`).

## 1. Microfone aberto sem controles após falha · bug · alta

**Cena.** A transcrição por arquivo falha. Sem fechar o aviso, Rica toca de novo para gravar com as mãos livres. Se o canal ao vivo não devolver palavras, nem Parar nem Descartar aparecem. Fechar o aviso nesse momento muda a tela para ociosa sem encerrar a captura.

**Prova.** O novo gesto limpa só `impedimento`. A falha da transcrição permanece até subir outro arquivo ou chegar texto (`apps/cockpit/components/shell/usa-gesto-de-voz.ts:62-68`, `apps/cockpit/components/shell/usa-voz-do-composer.ts:46-51,63-65,85-90,113-127`). O teste confirma que `falaFalhou` vence a captura (`apps/cockpit/components/shell/modo-da-fala.test.ts:49-54`, `apps/cockpit/components/shell/modo-da-fala.ts:58-63`). Os dois controles exigem `modo === 'travada'`, mas o microfone ignora novo toque nessa fase (`apps/cockpit/components/shell/base-da-caixa.tsx:86-106`, `apps/cockpit/components/shell/slots-da-base.tsx:103-121`, `apps/cockpit/components/shell/usa-gesto-de-voz.ts:52-54`). Dispensar chama `limparImpedimento`, que só muda estado (`apps/cockpit/components/shell/linha-da-voz.tsx:86-89`, `apps/cockpit/components/shell/usa-gravador.ts:285-288`).

**Conserto · P**  
Limpar o aviso anterior no início do gesto e dar precedência à captura real na escolha dos controles.  
Separar dispensar aviso de alterar a fase. Testar duas gravações seguidas com o canal ao vivo indisponível.

## 2. Uma transcrição parcial pode apagar o fim da instrução · bug · alta

**Cena.** O rascunho mostra “prepare o envio”. A rede cai antes de “mas espere minha aprovação”. Mesmo com a gravação local completa, o texto fica pronto para revisão sem indicar o corte.

**Prova.** O parser reconhece falhas, mas o consumidor só trata parcial e final. Com o socket fechado, retorna `tinhaTexto`. Após a espera de 4 s, retorna `veio !== null || tinhaTexto`. Um final vazio também satisfaz a primeira condição (`apps/cockpit/components/shell/fala-ao-vivo.ts:54-69`, `apps/cockpit/components/shell/usa-fala-ao-vivo.ts:36,135-155,167-198`). Esse sucesso pula o arquivo (`apps/cockpit/components/shell/ciclo-da-gravacao.ts:71-81`). Na abertura lenta há outra perda silenciosa. Depois de 200 blocos, cerca de 8,5 s a 48 kHz, os blocos seguintes ficam de fora até a conexão abrir (`apps/cockpit/components/shell/usa-fala-ao-vivo.ts:37-39,100-109,131-134`, `apps/cockpit/components/shell/fala-ao-vivo.ts:27-30`).

**Conserto · M**  
Aceitar como concluído apenas o final não vazio de uma captura sem lacunas. Marcar erro, estouro da fila e interrupção.  
Manter o parcial identificado enquanto se transcreve o arquivo completo e substituir só o trecho provisório.

## 3. Sem pré-escuta nem recuperação do áudio original · ux · alta

**Cena.** Depois de ditar por dois minutos, Rica perde a conexão na transcrição por arquivo. Precisa repetir a fala para tentar de novo. O aviso ainda sugere conferir se a mensagem entrou no chat, embora essa etapa só gere texto.

**Prova.** `solta()` limpa os blocos e o despacho usa o arquivo uma vez. Se a fala ao vivo bastar, sai antes de criar o arquivo (`apps/cockpit/components/shell/usa-gravador.ts:106-116,230-238`, `apps/cockpit/components/shell/ciclo-da-gravacao.ts:78-80,97-99,118-119`). O erro guarda apenas o diagnóstico (`apps/cockpit/components/shell/usa-voz-do-composer.ts:48-65`, `apps/cockpit/components/shell/diagnostico-da-voz.ts:91-95`). O botão diz “Enviar áudio”, mas `/transcription` só retorna texto e duração (`apps/cockpit/components/shell/slots-da-base.tsx:103-115`, `apps/api/routers/agents.py:4063-4069`).

**Conserto · M**  
Guardar o áudio local por gravação até envio ou descarte explícito. Oferecer “Ouvir”, “Transcrever de novo” e “Descartar” sem atrasar a revisão.  
Rotular a parada como “Parar e revisar” e distinguir a falha de transcrição de uma entrega incerta ao agente.

## 4. A versão provisória pode ser enviada ou sobrescrever a edição · bug · alta

**Cena.** Rica solta o microfone, corrige um número enquanto aguarda o texto final e perde a correção. Se clicar em Enviar antes da revisão final, o agente pode receber o parcial e a versão final reaparecer no campo. Na transcrição por arquivo, o retorno ainda força foco e cursor ao fim, mesmo se ele já estiver editando outra frase.

**Prova.** `readOnly` cobre só a captura. O envio aparece com `temConteudo && modo !== 'travada'` e a porta não recebe a fase da voz (`apps/cockpit/components/shell/campo-do-composer.tsx:160-169,219-238`, `apps/cockpit/components/shell/modo-da-fala.ts:58-63,75-77`, `apps/cockpit/components/shell/composer.tsx:210,255-270,459-462`). O final reconstrói o campo com a base antiga. Já o arquivo acrescenta ao texto atual e chama `focus()` e `setSelectionRange` (`apps/cockpit/components/shell/usa-voz-do-composer.ts:54-62,75-93`).

**Conserto · M**  
Separar a prévia do ditado do rascunho editável. Validar a mesma versão tanto no botão quanto no Enter.  
Se a pessoa já editou, enviou ou mudou o foco, oferecer inserir a transcrição sem repor texto nem mover o cursor.

## 5. Sem mensagem nova, a fila pode esperar para sempre · bug · alta

**Cena.** O POST volta 200, o texto esperado não aparece e o feed só recebe batimentos. Passam os 45 s previstos, mas a tela segue esperando. A próxima mensagem fica na fila, mesmo que exista recibo por identificador.

**Prova.** O teste envelhece o envio em 200 s e ainda encontra `temPendencia(...) === true`. A expiração acontece na reconciliação (`apps/cockpit/lib/eco-pendente.test.ts:159-179`, `apps/cockpit/lib/eco-pendente.ts:52,116-118,160-169`). O efeito depende de agente, mensagens ou anexos. O batimento só rearma o monitor da conexão (`apps/cockpit/app/agente/[slug]/usa-eco-otimista.ts:55-59`, `apps/cockpit/lib/spike/canario-stream-controller.ts:236-238`). O controle repete a espera antes de observar o recibo por ID. A porta enfileira enquanto estiver em `aceito` (`apps/cockpit/lib/controle-envio.ts:28,152-177,245-247`, `apps/cockpit/components/shell/porta-de-envio.ts:123-125,229-237`).

**Conserto · M**  
Agendar a expiração de cada pendência pelo seu prazo, inclusive para revogar URLs de anexos sem atividade no feed (`apps/cockpit/lib/anexo-pendente.ts:160-182`).  
Vincular a espera ao ID em voo e observar o recibo sem depender de uma nova mensagem. Testar com relógio simulado e só batimentos.

## 6. Reenvio de texto pode executar a mesma ordem duas vezes · bug · alta

**Cena.** A conexão cai depois da entrega e antes da resposta. Mesmo se o texto aparecer no feed, o aviso pode continuar oferecendo “Mandar de novo”. Repetir cria uma segunda tentativa independente.

**Prova.** Sem resposta, o teste confirma que o controle não abre stream (`apps/cockpit/lib/usa-envio.test.ts:219-237`). O eco do feed chega via `confirmarPorEco`, mas o redutor rejeita eventos sem fronteira (`apps/cockpit/lib/usa-envio.ts:40-43`, `apps/cockpit/lib/controle-envio.ts:284-299`, `apps/cockpit/lib/envio.ts:184-190,245-255`). Cada POST gera `idempotency_key = safeUUID()`. A API valida a chave, gera outro `delivery_id` e chama o envio sem consultar a chave (`packages/cockpit-core/src/api.ts:483-508`, `apps/api/routers/agents.py:2612-2617,3364-3414`). Um HTTP 500 genérico chega a virar “não saiu” no teste (`apps/cockpit/lib/usa-envio.test.ts:246-261`).

**Conserto · G**  
Gerar uma chave por intenção de envio e guardar o resultado no servidor por agente e chave, incluindo tentativas em curso.  
Reusar a chave no reenvio, consultar o recibo após reconectar e manter falhas ambíguas como incertas até haver prova.

## 7. Anexo incerto recebe instrução de reenviar · bug · alta

**Cena.** O terminal pode ter recebido a foto e a legenda. A API não consegue provar a entrega. Mesmo assim, a tela afirma que o arquivo não chegou e pede outro envio.

**Prova.** O driver distingue `refused` e `uncertain`, ambos com `delivered=false`. No segundo caso fornece `mensagem` e `safe_to_resend=false` (`apps/api/services/tmux_driver.py:129-147,343-353`). A rota reduz o resultado a booleano e consulta o estado mais recente do canal (`apps/api/routers/agents.py:863-878,4318-4331`). O cliente decide por `incerto: canal === null`, onde `canal` é apenas a frase. O teste exige “toque em enviar de novo” quando há frase (`apps/cockpit/lib/anexo.ts:118-121,194-208`, `apps/cockpit/lib/anexo.test.ts:314-336`).

**Conserto · M**  
Devolver em `/file` o desfecho e a segurança de reenvio da própria tentativa, como em `/input` (`apps/api/routers/agents.py:3415-3426`).  
Oferecer reenvio direto apenas para recusa comprovada. Nos demais casos, preservar o anexo e reconciliar pelo recibo.

## 8. Mensagens na fila ou recusadas perdem a cópia recuperável · bug · alta

**Cena.** Rica manda duas mensagens seguidas e recarrega a página enquanto a segunda aguarda. O campo volta vazio e a fila some. Se a primeira foi recusada, mandar uma terceira também pode tirar o acesso a “Tentar de novo” da primeira.

**Prova.** A fila é `useState(FILA_VAZIA)`. Enfileirar limpa o campo, e o efeito remove a chave vazia do armazenamento (`apps/cockpit/components/shell/composer.tsx:166-167,287-295`, `apps/cockpit/lib/usa-rascunho.ts:98-110`). Na recusa, o eco é retirado. A retomada usa apenas `ultimoEnviado` e outro envio pode substituir o estado `falhou` (`apps/cockpit/components/shell/composer.tsx:119-121,390-425,484-488`, `apps/cockpit/lib/controle-envio.ts:261-268`, `apps/cockpit/lib/envio.ts:126-153`). O controle é descartado ao desmontar (`apps/cockpit/lib/usa-envio.ts:26-35`).

**Conserto · M**  
Guardar por agente e conversa cada item pendente ou recusado, com corpo, origem e estado, antes de esvaziar o campo.  
Restaurar a lista ao voltar e oferecer editar, copiar ou tentar de novo por item. Reconciliar tentativas incertas antes de repeti-las.

## 9. A queda da conexão leva a legenda do documento · bug · alta

**Cena.** Rica anexa um PDF, escreve instruções e envia. Se a conexão cair sem resposta, fica o aviso com o nome do arquivo. Não há como recuperar a legenda pelo composer, nem recolocar o PDF com um toque.

**Prova.** O campo é limpo antes do upload. Só imagem e vídeo ganham bolha local e a legenda só volta se a entrega retornar `false` (`apps/cockpit/components/shell/composer.tsx:325-359`). A exceção de rede é incerta. Esse ramo retorna `true` e guarda só nome e motivo (`apps/cockpit/lib/anexo.ts:145-157`, `apps/cockpit/lib/usa-anexo.ts:158-172`, `apps/cockpit/lib/fase-do-anexo.ts:46-57`). O teste confirma o retorno `true` inclusive sem resposta (`apps/cockpit/lib/usa-anexo.test.ts:298-309`).

**Conserto · M**  
Distinguir sucesso, recusa e incerteza no retorno. Conservar arquivo e legenda numa pendência recuperável também para documentos.  
Oferecer “Copiar legenda” e “Recuperar rascunho” sem disparar outro upload.

## 10. Uma gravação cancelada pode interferir na seguinte · bug · alta

**Cena.** Rica cancela A enquanto o acesso ao canal ao vivo está sendo solicitado. Começa B. Se a resposta de A falhar depois que B montou a captura, o tratamento de erro de A desconecta o áudio ao vivo de B. Se chegar com sucesso, pode substituir a conexão de B. A gravação local é independente.

**Prova.** A abertura aguarda o módulo e o bilhete. Depois dessas esperas, usa `desmontaAudio()` ou atribui `wsRef.current = ws` sem conferir a tentativa. O fechamento limpa referências compartilhadas e não invalida a abertura pendente (`apps/cockpit/components/shell/usa-fala-ao-vivo.ts:60-79,83-99,107-134,161-175`). O gesto também aceita outro ponteiro em `gravando` e não confere o dono ao soltar (`apps/cockpit/components/shell/usa-gesto-de-voz.ts:50-68,96-106`).

**Conserto · M**  
Identificar cada captura e seu ponteiro. Ignorar eventos de outro dedo, invalidar a tentativa ao cancelar e verificar a identidade depois de cada espera.  
Guardar conexão, fila, temporizadores e fontes por captura. Testar A cancelada, B aberta e só então o retorno de A.

## 11. Permissão pode virar uma gravação fictícia · bug · alta

**Cena.** No primeiro toque, o botão pode mudar para Parar antes de o microfone abrir. Se a permissão for negada enquanto o dedo ainda estiver pressionado, soltar em seguida pode trocar o aviso de bloqueio por uma gravação travada sem áudio.

**Prova.** `getUserMedia` precede `gravador.start()`. A recusa define `impedida` e retorna sem limpar `pressionadoRef` (`apps/cockpit/components/shell/usa-gravador.ts:163-191,249-269`). Soltar com zero segundos produz `continuar` e chama `setFase('travada')`, independentemente do resultado da permissão (`apps/cockpit/components/shell/voz.ts:122-126`, `apps/cockpit/components/shell/usa-gesto-de-voz.ts:96-113`). A instrução para desbloquear no iPhone só aparece se o estado continuar impedido (`apps/cockpit/components/shell/diagnostico-da-voz.ts:115-121`, `apps/cockpit/components/shell/usa-voz-do-composer.ts:113-116`).

**Conserto · P**  
Separar a intenção de travar da fase de captura. Manter a espera visível até o gravador iniciar e finalizar o gesto em toda recusa.  
Testar permissão concedida e negada antes e depois de levantar o dedo. Medir no iPhone o intervalo do toque ao primeiro áudio capturado.

## 12. Cancelar o ditado muda o significado do texto anterior · bug · média

**Cena.** Rica escreve `/compact`, começa a ditar, vê palavras e arrasta para cancelar. O texto parece restaurado. Ao enviar, o painel inicia a espera da compactação, porém a API recebe a origem de voz e entrega `🎙 /compact`.

**Prova.** Descartar depois de um parcial chama `aoTexto('', true)`. A mescla faz `trimEnd()` e o retorno grava `'stt'` incondicionalmente (`apps/cockpit/components/shell/usa-fala-ao-vivo.ts:167-175`, `apps/cockpit/components/shell/voz.ts:153-159`, `apps/cockpit/components/shell/usa-voz-do-composer.ts:81-93`). O composer reconhece o comando antes do prefixo que a API adiciona (`apps/cockpit/components/shell/composer.tsx:91,240-246,376-379,421-426`, `apps/api/routers/agents.py:3382-3384`).

**Conserto · P**  
Guardar texto exato, origem e seleção antes do primeiro parcial. Restaurar esse conjunto no descarte.  
Separar cancelar de receber uma transcrição vazia e testar o cancelamento sobre um comando digitado.

## 13. A pergunta lateral deixa o anexo para a mensagem principal · bug · média

**Cena.** Na lateral, Rica cola um print e pergunta “o que está errado?”. Só a pergunta segue. Ao voltar à conversa principal, a foto continua selecionada e pode acompanhar uma mensagem sem relação. Com a foto sozinha, tocar em enviar não faz nada.

**Prova.** Há dois rascunhos, mas apenas um `usaAnexo(agentSlug)`, e o arquivo conta para mostrar o botão (`apps/cockpit/components/shell/composer.tsx:101-106,132-139,210`). A colagem e a miniatura usam esse mesmo controle (`apps/cockpit/components/shell/campo-do-composer.tsx:185-192`, `apps/cockpit/components/shell/caixa-do-composer.tsx:128-134`). A lateral retorna cedo sem texto e posta apenas `{ id, pergunta }`. O envio principal recolhe o arquivo retido (`apps/cockpit/components/shell/composer.tsx:255-261,307-347,447-461`, `apps/cockpit/lib/lateral.ts:93-115`).

**Conserto · P**  
Enquanto a lateral aceitar só texto, esconder ali o arquivo da principal e tratar colagem de imagem com aviso explícito.  
Calcular conteúdo, tecla de envio e botão pelo modo ativo. Restaurar a miniatura apenas ao retornar à principal.

## 14. “Enviar mesmo assim” recoloca a pausa · bug · média

**Cena.** A primeira mensagem falha e a segunda fica na fila. Rica toca em “enviar mesmo assim”. A segunda segue parada sem nova tentativa.

**Prova.** O botão só chama `soltaPausa` (`apps/cockpit/components/shell/bloco-da-fila.tsx:148-156`, `apps/cockpit/components/shell/composer.tsx:538-542`). A drenagem reaplica `reagiuAsFases` antes de escolher o item. Com `falhou` ou `nao-confirmado`, ela reinstala a pausa. Mesmo sem pausa, só despacha em `ocioso` ou `confirmado` (`apps/cockpit/components/shell/usa-drenagem-da-fila.ts:45-58,68-70`, `apps/cockpit/components/shell/fila-de-envio.ts:112-116,125-138`). O teste do toque usa fases já livres (`apps/cockpit/components/shell/fila-de-envio.test.ts:88-100`).

**Conserto · P**  
Se a tentativa anterior precisa ser resolvida, trocar o botão por uma ação que a abra para revisão.  
Se for permitido avançar, autorizar uma única saída preservando o item anterior e testar o clique ainda em falha.

## 15. Há onda, mas faltam tempo e orientação para travar · ux · média

**Cena.** Ao segurar no iPhone, Rica vê as barras sem saber quantos segundos gravou ou se já subiu o dedo o bastante para soltar. Na gravação travada, tocar em Parar antes do primeiro segundo descarta a fala silenciosamente.

**Prova.** A base monta `OndaCompacta` e os botões (`apps/cockpit/components/shell/base-da-caixa.tsx:160-173,194-218`). O cadeado e o relógio estão em outro painel (`apps/cockpit/components/shell/captura-voz.tsx:56-77,82-109`). O teste verifica a string “cancelar / travar”, mas a linha recebe `sr-only` salvo no aviso longo da trava (`apps/cockpit/components/shell/voz.test.ts:255-260`, `apps/cockpit/components/shell/linha-da-voz.tsx:123-142`, `apps/cockpit/components/shell/usa-voz-do-composer.ts:127-132`). O cronômetro começa após `start()` e o botão usa o piso de um segundo (`apps/cockpit/components/shell/usa-gravador.ts:249-269`, `apps/cockpit/components/shell/voz.ts:94,132-134`, `apps/cockpit/components/shell/usa-gesto-de-voz.ts:131-139`).

**Conserto · P**  
Mostrar tempo, pista lateral de cancelar e cadeado com progresso dentro do espaço já reservado. Confirmar visualmente quando a trava estiver armada.  
Distinguir a espera pelo microfone do primeiro segundo gravado e explicar a duração mínima antes de descartar.

## 16. Pausar a leitura pode deixar o áudio começar sozinho · bug · média

**Cena.** Rica pede para ouvir uma resposta e pausa antes de chegar o primeiro trecho. A interface indica pausa, mas a chegada do áudio pode iniciar a reprodução. O mesmo vale no intervalo entre dois trechos.

**Prova.** A bolha marca `tocando` antes do pedido e chama a função global `pausa()` (`apps/cockpit/components/feed/bolha-voz.tsx:90-101,126,144-147,167-179`). Ela só chama `elemento?.pause()`. A fila decide iniciar por `!tocando` e consulta a variável interna `pausada`, alterada apenas por `sequencia.pausa()` (`apps/cockpit/components/feed/reprodutor-unico.ts:123-130,158-180,193-200`).

**Conserto · P**  
Guardar a sequência da bolha e usar os métodos de pausa e retomada dela, inclusive ao tocar uma fala já guardada.  
Testar pausa antes do primeiro trecho e no intervalo entre dois eventos de áudio.

## 17. Colar outro print durante o upload não dá retorno · bug · média

**Cena.** Enquanto o vídeo sobe, Rica cola uma captura no campo. A captura não aparece nem fica esperando. Se copiar várias imagens juntas, só a primeira é considerada.

**Prova.** O campo usa `.find(...)`, cancela a colagem com `preventDefault()` e chama `escolher`. Durante o upload, o controle retorna imediatamente (`apps/cockpit/components/shell/campo-do-composer.tsx:185-192`, `apps/cockpit/lib/usa-anexo.ts:96-100`). O teste confirma que a segunda escolha mantém o estado anterior (`apps/cockpit/lib/usa-anexo.test.ts:182-191`). O botão de anexar já fica desabilitado nesse estado (`apps/cockpit/components/shell/gaveta-anexo.tsx:78-86`).

**Conserto · P**  
Informar no campo quando a colagem não puder ser aceita e quantas imagens ficaram de fora.  
Aplicar a mesma decisão ao seletor e à colagem, preservando o texto e o arquivo que já está subindo.

## 18. Arquivo aprovado pela extensão é recusado depois do upload · bug · média

**Cena.** Uma planilha `.xlsx` identificada como `application/octet-stream` passa na escolha, recebe legenda e só então volta com 422. Repetir o mesmo arquivo repete a recusa.

**Prova.** O teste aprova exatamente essa planilha. O cliente usa a extensão como segunda opção e acrescenta o arquivo original ao formulário (`apps/cockpit/lib/anexo.test.ts:43-54`, `apps/cockpit/lib/regras-do-anexo.ts:172-179`, `apps/cockpit/lib/anexo.ts:136-150`). O servidor decide só por MIME e rejeita tipos fora das listas antes da validação de conteúdo (`apps/api/routers/agents.py:3527-3536,3832-3844,4265-4282`).

**Conserto · M**  
Definir um mapeamento comum para arquivos com MIME ausente ou genérico. Confirmar o conteúdo no servidor antes de aceitar a extensão.  
Testar o multipart completo para XLSX genérico, Markdown sem tipo e HEIC sem tipo.

## 19. O botão e o Enter dão destinos diferentes a /voltar · bug · média

**Cena.** No desktop, digitar `/voltar` e pressionar Enter abre o histórico. Digitar o mesmo comando no iPhone e tocar no botão de envio pode mandar a palavra ao agente. Se houver um arquivo selecionado na principal, ela pode virar legenda.

**Prova.** A interpretação do comando só ocorre no tratamento do Enter, que exige teclado não touch ou anexo (`apps/cockpit/components/shell/campo-do-composer.tsx:219-238`, `apps/cockpit/components/shell/comandos-do-cockpit.ts:11-19`). O botão é `type="submit"` e a função do formulário chama diretamente `enviarDoCampo(texto)` (`apps/cockpit/components/shell/slots-da-base.tsx:238-241`, `apps/cockpit/components/shell/composer.tsx:255-261,340-350,457-462`). O teste cobre o reconhecimento isolado (`apps/cockpit/components/shell/comandos-do-cockpit.test.ts:28-32`).

**Conserto · P**  
Centralizar a resolução de comandos antes de escolher entre envio principal, legenda e conversa lateral.  
Preservar Shift+Enter e as guardas de composição. Testar o mesmo comando pelo teclado e pelo botão.

## 20. Onda e texto ao vivo atualizam mais do que a captura · performance · média

**Cena.** Durante um ditado longo, cada quadro da onda atualiza o estado do composer inteiro, mesmo em silêncio. A cada mudança de texto, a caixa também mede a altura e grava o rascunho. É trabalho demonstrável no caminho da interação. O impacto em fluidez no iPhone precisa de medição.

**Prova.** `requestAnimationFrame(tick)` chama `setNiveis` com um array novo produzido por `.map` (`apps/cockpit/components/shell/usa-gravador.ts:130-144`, `apps/cockpit/components/shell/voz.ts:145-150`). Esse estado pertence ao hook chamado pelo composer (`apps/cockpit/components/shell/usa-voz-do-composer.ts:95-109`, `apps/cockpit/components/shell/composer.tsx:188,203-215`). Cada texto alterado dispara `height = 'auto'`, leitura de `scrollHeight` e persistência (`apps/cockpit/components/shell/usa-forma-da-caixa.ts:47-52`, `apps/cockpit/lib/usa-rascunho.ts:98-110`). A medição só depende de `[texto]`, portanto uma mudança de largura sem edição não recalcula a altura do campo. O teto é 200 px (`apps/cockpit/components/shell/campo-do-composer.tsx:253-259`, `apps/cockpit/app/globals.css:150,318`).

**Conserto · M**  
Isolar a atualização da onda nas barras e pular quadros visualmente idênticos. Medir o custo com ditado e teclado abertos.  
Recalcular altura também quando a largura útil mudar e agrupar gravações provisórias do rascunho, salvando a versão final antes de sair.
