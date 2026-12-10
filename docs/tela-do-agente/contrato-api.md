# Tela do agente — contrato para a UI

Backend na VPS, **um worker**, montado em `/api/tela-agente`; identidade Tailscale
igual ao resto da API. No front use caminhos relativos pelo rewrite existente.
SSE + POST mantém o transporte já usado no cockpit. Conferidos a
[doc de rewrites](https://nextjs.org/docs/app/api-reference/config/next-config-js/rewrites)
e o [código oficial do Next 16.2.6](https://github.com/vercel/next.js/blob/v16.2.6/packages/next/src/server/lib/router-utils/proxy-request.ts):
o proxy de rewrite **suporta upgrade WS** (`proxy.ws`). A escolha de SSE é por
compatibilidade com a API atual, sem acrescentar um transporte no front.

## Entrada em Abertos

`GET /api/tela-agente/chromes` → lista `{id, maquina, rotulo}`. `id` é
**BH_MAQUINA**, por exemplo `campanha-arsenal`; não é PID, item de Abertos nem target CDP.
Cruze `maquina` + `rotulo` com Abertos, só `grupo=agente`. Não faça correspondência
aproximada: rótulo desconhecido/ambíguo não oferece a ação. As portas vêm do `bh.sh`.
A lista é cadastro, não sonda disponibilidade; abrir pode retornar 502.
Rota da UI a implementar: **`/maquinas/{maquina}/chrome/{chrome}`**, por exemplo
`https://borges.tailfe77db.ts.net:3446/maquinas/arsenal/chrome/campanha-arsenal`.

## Ver, assumir e devolver

Ver **sem assumir é permitido**, sem lock e sem trazer janela para frente.
Só uma tela por Chrome, inclusive observador (evita screencasts conflitantes).
Na abertura prefere a aba com foco; sem foco do SO usa a primeira aba visível.
A lista de abas permite escolher outra depois de Assumir.

1. `POST /chromes/{chrome}/sessoes` (sem corpo) → 201
   `{id, chrome, aba, inatividade_s:180, sem_fluxo_s:20}`. Guarde `id` em memória.
2. Conecte `EventSource('/api/tela-agente/sessoes/'+id+'/quadros')`.
   Evento `quadro`: `{id, aba, jpeg, largura, altura, viewport:{largura,altura}}`.
   `jpeg` é base64, use `data:image/jpeg;base64,${jpeg}`. `id` do quadro é string.
   Evento `estado`: `{assumido, aba, pedido}` ao conectar e a cada ~2s, com ou sem
   quadros fluindo; também ao encerrar normalmente a sessão. Comentário ping a cada 5s.
3. `POST /sessoes/{id}/assumir` → `{controle}`. Só funciona com SSE conectado.
   Guarde o token em memória; mande `X-Tela-Controle: <controle>` nas entradas e Devolver.
   Corpo opcional `{largura:390, altura:700}` em **CSS px do cliente**, inteiros
   positivos até 4096. Cada dimensão tem piso aplicado de 320px. Sem corpo mantém
   o viewport atual. Enquanto assumido, a página recebe essa largura/altura via
   [`Emulation.setDeviceMetricsOverride`](https://chromedevtools.github.io/devtools-protocol/tot/Emulation/#method-setDeviceMetricsOverride)
   (`deviceScaleFactor:2`, `mobile:false`): muda o layout sem o viewport virtual
   largo de sites antigos na emulação mobile. A UI precisa mandar as dimensões
   ao Assumir para obter esse comportamento.
4. `POST /sessoes/{id}/devolver` → `{devolvido:true}`. Libera posse e mantém a visualização.
5. Ao sair: `DELETE /sessoes/{id}` → `{encerrada:true}`; feche também o EventSource.
   Exceção: saindo com a posse (foi pegar código no SMS, a página recarregou), a tela
   não manda o DELETE — guarda sessão e token no `sessionStorage` da aba e, voltando
   em até 55 s, religa o fluxo na mesma sessão, já no controle.

Assumir pega os **mesmos locks do bh.sh**: flock VPS e, no Linux remoto, o flock
que as invocações locais usam; no PC também a pasta em `%TEMP%` e sua renovação.
Ocupado retorna **409**, sem tomar posse à força. Outra identidade recebe 403.
Devolver invalida o token. Sem entrada por **180s**, sem fluxo por **20s** (**60s** com
posse), queda CDP ou encerramento da API: fecha a sessão e solta a trava. Fluxo que cai
sem posse fecha na hora; com posse, a sessão espera a volta: o fluxo novo derruba o
velho, recomeça os quadros e o token segue valendo. `POST` de sessão no mesmo Chrome,
pela mesma identidade, com a anterior sem leitor, encerra a anterior e abre a nova.
O override é retirado **antes** de liberar a trava em Devolver e nesses caminhos
de encerramento; se a limpeza CDP falhar, fecha a conexão CDP antes da liberação.
Ao trocar aba, limpa a anterior e aplica na nova enquanto houver controle.
Aplicar/retirar o ajuste invalida quadros antigos: espere uma imagem nova para tocar.
SSE/heartbeat não contam como atividade humana. Processo morto fecha pipe/locks;
a trava PC usa também o mecanismo de dono/expiração já existente no harness.

No `onerror`, feche o EventSource, desabilite entrada e reabra uma sessão: não use
a reconexão automática do EventSource (a volta com posse é só a do item 5). 410 significa sessão encerrada.
Uma resposta 200 de entrada confirma CDP, **não** o efeito final do site.

## Entrada (JSON)

`POST /sessoes/{id}/entrada` com token → `{entregue_cdp:true}`.

- Clique/toque: `{tipo:"clique", quadro:"7", x:0.3, y:0.4}`.
  Coordenadas normalizadas **dentro da imagem**, excluindo bordas/faixas de `object-fit`;
  `0 ≤ x,y < 1`. Backend escala para viewport CSS do quadro, inclusive zoom.
  Durante o override usa `innerWidth/innerHeight`, incluindo a barra de rolagem
  que aparece no JPEG; o tamanho físico do JPEG pode diferir por causa do zoom.
- Rolar: `{tipo:"rolagem", quadro:"7", x:0.5, y:0.5, delta_y:300, delta_x:0}`.
  Deltas em pixels CSS, positivo para baixo/direita, limite ±3000 por evento.
- Digitar: `{tipo:"texto", texto:"Olá"}` — `Input.insertText`, até 4096 caracteres.
- Tecla: `{tipo:"tecla", tecla:"Enter"}`; também `Tab` e `Backspace`.
- Trocar aba: `{tipo:"aba", aba:"<target-id>"}`. Lista em
  `GET /sessoes/{id}/abas` → `[{id,titulo,url}]`. Só trocar exige posse.
- Ir a um ponto: `{tipo:"ir", x:0.5, y:0.8}` — frações do documento inteiro
  (`0 ≤ x,y ≤ 1`); centraliza esse ponto na vista e recomeça os quadros.

Arrasto (peça de captcha de quebra-cabeça): `{tipo:"arrasto", fase:"inicio"|"meio"|"fim",
quadro, x, y}` — início aperta o botão, meio move com ele apertado, fim solta. Devolver,
fechar ou trocar de aba com arrasto aberto solta o botão antes. Na tela: dedo parado
450 ms vira "puxar"; no mouse, arrastar já puxa (a roda rola).

Foco ao assumir um pedido, em ordem: `foco` do agente → captcha de iframe (reCAPTCHA,
hCaptcha, Turnstile, `[data-sitekey]`) → GeeTest → imagem com "captcha" no nome, fora
de cabeçalho/menu/rodapé, sem SVG e com 60px ou mais (o logo de site casava).

Mapa da página: `GET /sessoes/{id}/pagina` com token → `{jpeg, pagina:{largura,altura},
vista:{x,y,largura,altura}, trecho:{y,altura}}`, CSS px. A imagem é só o trecho de
três telas acima a quatro abaixo da vista (largura até 800); `vista` é a janela que o
Chrome mostra agora. A tela mostra o trecho na largura da moldura, rolando: a página
inteira encolhida virava faixa fina em página comprida.

Não envie entrada antes de receber quadro; use o id **da imagem exibida**.
Quadro de outra aba, viewport alterado ou histórico com mais de 10s: 409, espere
imagem nova. A imagem mais recente permanece válida em página estática.
Troca de aba limpa coordenadas antigas. Mudança de visibilidade reavalia a aba ativa;
se todas estiverem ocultas/minimizadas, encerra com liberação da posse.
Não há arraste, barra de endereço, upload ou captura de janela nativa nesta etapa.

JPEG qualidade 45. Assistindo: lado máximo 960px, teto 2 quadros/s. Com a posse:
lado máximo 1600px, teto 10 quadros/s (com 2 o arrasto parecia travado; medido em
10/12: 8,8 q/s e 45 ms do toque ao quadro). Screencast com `maxFramesInFlight:1`: o
ACK sai quando o quadro é consumido ou descartado, fila de tamanho 1; rede lenta
descarta intermediários. No Chrome do Arsenal (Wayland, zoom 0,8125) o screencast
chega com 317px de largura num viewport de 390, mesmo com escala 2; o
`captureScreenshot` sai em 780x1400. Página estática não gera
quadros repetidos. Medido em campanha/Arsenal: 126165 bytes SSE em 11,54s
(**10934 bytes/s**, ~87 kbit/s), incluindo clique/navegação e alteração visual.
Não é teto universal de bytes: depende da imagem. Erros HTTP: 403 posse/identidade,
404 Chrome/aba desconhecido, 409 ocupado/quadro inválido, 410 sessão morta,
422 corpo inválido, 502 Chrome/túnel indisponível. Erro após abrir SSE encerra o fluxo.

## O agente pede ajuda

`bh.sh humano "resolve o captcha"` cria o pedido **antes de pegar qualquer trava**,
avisa via `registrar_evento(..., nivel="urgente")` e bloqueia por SSE. Não invocar
de dentro de um heredoc que já segura o Chrome: o wrapper detecta e sai 2.
`--foco '<seletor CSS>'` antes do motivo diz onde a página deve abrir.
`BH_HUMANO_PRAZO_S`: padrão 600, 2–1800s; `BH_AGENTE`: identificação no aviso.
`BH_COCKPIT_URL`: API, padrão `https://borges.tailfe77db.ts.net:3445`;
na bancada use `http://127.0.0.1:8015`. Não aponta para :3446 (essa é a UI).
Saídas: **0** Devolver explícito; **3** prazo; **4** API/rede/reinício interrompeu
espera; **2** uso inválido. O comando não navega nem fecha aba; ao retomar, o agente
confere o estado real e usa `BH_ALVO` quando precisa preservar um alvo específico.

- `POST /pedidos` → 201; JSON `{chrome,motivo,agente,prazo_s:600,foco?}`.
  Com o pedido aberto, o Assumir esconde propaganda e rodapé (folha adotada, que a
  CSP não barra) e rola até `foco` — sem ele, até o primeiro captcha conhecido
  (reCAPTCHA, hCaptcha, Turnstile, `[data-sitekey]`). O Devolver tira a folha.
  Opcional `teste:true` pula apenas o aviso urgente (`aviso_enviado:false`);
  pedido, prazo, associação à tela e conclusão funcionam igual. Padrão `teste:false`.
- `GET /pedidos/{pedido}` → `{id,chrome,motivo,foco,agente,prazo_s,expira_em,status,
  aviso_enviado,url}`. `expira_em` é epoch em segundos.
- `GET /pedidos/{pedido}/esperar` → SSE `estado` (até 5s) e `terminado`.
  Status: `aguardando`, `em_atendimento`, `devolvido`, `expirado`, `interrompido`.

A URL urgente usa a rota da UI acima com **`?pedido=<id>`**. Na UI, passe esse
parâmetro ao abrir: `POST /chromes/{chrome}/sessoes?pedido=<id>`.
Sem ele, a sessão adota o pedido pendente do Chrome, se houver. A resposta de abrir
e o evento SSE `estado` incluem **`pedido`** (objeto acima ou null): mostre motivo,
agente e prazo junto de Assumir/Devolver. Um pedido que chega com a tela já aberta
também entra no `estado`, sem sondagem pelo front. Só um pedido pendente por Chrome.
Pedido pendente não reserva o Chrome; exclusividade começa ao Assumir.

Devolver explícito primeiro solta a trava e depois conclui o pedido. Queda da tela
ou inatividade soltam a posse, mantêm o pedido aguardando e permitem reabrir até o
prazo. Prazo vencido fecha a sessão associada, solta posse e acorda o agente com 3.
O aviso tem confirmação de entrega em `aviso_enviado`; falha no envio não apaga o
pedido e o cliente imprime o problema. Pedidos ficam em memória, com retenção
limitada; reinício é interrupção (4), nunca sucesso. O evento urgente fica persistido
no resumo até o pedido terminar: devolvido, expirado ou interrompido, ele sai do bom-dia
(`descartar_por_texto` pelo `?pedido=<id>`). Subir API nova exige carregar também o `bh.sh` atualizado no ze_claude.
A publicação da API e a implementação da UI ficam pendentes; produção não foi reiniciada.
