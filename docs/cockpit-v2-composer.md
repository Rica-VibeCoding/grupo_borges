# O composer do Cockpit V2 — documento único

> Escrito em 15/08/2026 a pedido do Rica, no fim de um dia de sete publicações:
> *"quero que você e o Pavan façam um documento único do composer dentro do
> Cockpit V2. Escrito o que deu certo, o que não deu certo, o que funcionou.
> Temos que documentar tudo referente ao composer. Um guia do que vamos ter que
> ir fazendo e melhorando, onde pesquisar, o que deu pra fazer hoje, o que vai
> ter que ficar pra depois. A gente ir eliminando na medida que vai testando."*
>
> Este arquivo substitui `cockpit-v2-composer-contrato.md` (contrato funcional) e
> absorve `cockpit-v2-composer.md` (geometria). É **doc vivo**: a fila da §2 se
> risca conforme o Rica testa e aprova — nada sai daqui por ter sido codado, só
> por ter sido testado por ele.
>
> Antes de tocar em `components/shell/composer.tsx`,
> `app/agente/[slug]/palco-da-conversa.tsx` ou em qualquer coisa que decida
> altura, respiro ou posição da caixa de entrada: ler a §5.

---

## 1. Onde estamos

**Veredito do Rica em 15/08, depois de testar:** *"parece que melhorou, mas está
longe do ideal"* · sobre o anexo, *"já não existe um padrão"* · sobre a foto
vinda do Telegram, *"ruim também, para um Opus 5"*.

Ou seja: os três defeitos que ele reportou de manhã caíram e ele confirmou a
melhora, mas ele achou **quatro defeitos novos** que ninguém tinha visto, todos
em caminhos que a bateria automatizada não cobria — anexo, canal cruzado e
recuperação depois do botão parar.

### O que ficou provado funcionando (número medido, não impressão)

| O que | Antes | Depois |
|---|---|---|
| Tela muda depois do Enter (Claude Code, agente ocioso) | 18,8 s de tela muda | 0,0 s |
| Botão parar aparece quando o agente gera | nunca em 100 s | 1,54 s |
| Alarme "não consegui confirmar se entrou" | disparava em **todo** envio a agente ocioso | não dispara |
| Repouso nos dois motores | `■` pendurado, comendo o lugar do microfone | microfone |
| Bateria de ponta a ponta, Claude Code | — | **30/30** |
| Bateria de ponta a ponta, Codex | — | **25/30** (5 falhas, causa única: item 34) |

Publicado em 15/08: `0b62a75`, `dfddaaa`, `59348cb`, `ce37d05`, `ce5d39f`,
`70f9256` (Pavan) · `363d48f` alvo de toque de 44px, `1e7b43e` atalho vence
espalhamento, `7fe89d0` (Daniel). Commitado e **não** publicado: `fe1ebc6`
(tabela `delivery_attempts`).

**Fora do composer, mas provavelmente dentro do "longe do ideal":** cada
atualização do `/api/fleet` escrevia **229,5 MB** e levava **1.221 ms** — o
gráfico de barrinhas recalculado do zero, a cada segundo e meio, sobre 124 mil
eventos. Validade de 30 s em `279cf27`; no processo isolado deu 0,1 MB e 314 ms,
e na máquina real (medição do Pavan, amostragem de 2 em 2 segundos por 40 s) a
escrita caiu de 34 MB/s para 2,7 MB/s — **92%**. O que sobra, medido por mim às
16h35: uma rajada de ~167 MB concentrada em 1 segundo a cada 30 s, que é o
recálculo em si — some quando o total de tokens virar coluna materializada, em
vez de sair de `json_extract` no caminho de leitura. Rodada própria.

⚠️ O piso entre rajadas **os dois mediram e deu diferente**: 475 KB/s (Pavan, 18
janelas de 2 s) contra 12–111 KB/s (Daniel, janelas de 5 s) — fator de 4 a 40.
Nenhuma das duas colheitas foi com o painel fechado, então provavelmente são
cargas diferentes em horários diferentes, e não um erro de um dos lados. O que
está fechado é só a conclusão: **não existe fonte desconhecida de 78 GB/dia**. A
linha de base sem painel aberto nunca foi colhida; quem for atrás disso colhe
primeiro.

### O que não deu certo

O caro do dia não foi o produto — foi o instrumento. **Sete vezes** em 15/08 a
medição (ou o ambiente dela) acusou o composer por defeito que não existia.
Todas com a mesma assinatura: filtro largo demais, falha silenciosa, resultado
plausível. A §7 lista uma por uma; é a seção que mais protege quem chegar depois.

---

## 2. A fila — o que falta, em ordem

Risca-se com `[x]` **quando o Rica testar e aprovar**, não quando o commit subir.

### Achados dele em 15/08 — não reproduzidos por bancada nenhuma

- [ ] **F1 · O composer fica preso em vermelho depois de uma recusa.** Palavras
      dele: *"mandei a mensagem, dei parar. Quando fui mandar outra, o composer já
      ficou vermelho e não foi. Tive que destravar ele no painel."* São **dois**
      defeitos colados, e separá-los é o que evita consertar metade:
      **(a)** a recusa que aconteceu — item F2 abaixo; **(b)** a máquina de seis
      fases não sabe voltar de `falhou` sem gesto externo. O (b) é o que dói: ele
      bate de novo no próximo 409 de qualquer origem. **Dono: Pavan.**

      **No ar desde 15/08 (`4fbc8ab`), esperando o teste dele.** O (b) está
      feito: `agent_pane_unavailable` e `shared_turn_in_flight` esperam 1,2 s e
      3 s antes de virar vermelho, e durante a espera a fase continua
      `enviando` — então o que ele escrever nesses segundos vai para a fila, à
      vista, em vez de bater num vermelho que já não vale. Provado na tela com
      o 409 injetado (`recusa-que-passa-sozinha.py`), **os dois lados**: com
      recusa só na primeira, 2 POSTs e nenhum "Tentar de novo"; com recusa
      sempre, 3 POSTs e o vermelho de volta. O segundo caso é o que separa
      consertar de esconder. O (a) segue com o Daniel, no F2.
- [ ] **F2 · `409 agent_pane_unavailable` logo depois do parar, no motor Claude
      Code.** Sequência no `/tmp/cockpit-api.log`: `input 200` ×3 → `interromper
      200` → **`input 409`** → `interromper 200` → `input 200`. ⚠️ **Não
      reproduzido**: o caminho simples por `curl` (input → interromper → input
      imediato) devolve 200. A condição é mais estreita que "mandar logo depois
      do Escape" e **a causa ainda não é conhecida** — não tratar como fechado.
      **Dono: Daniel.**

      **Hipóteses vivas, e como decidir entre elas.** Duas caíram na medição e
      uma nasceu. (1) *Sugestão fantasma do próprio Claude Code lida como
      digitação* — **caiu**: rodei o classificador do próprio driver sobre os
      dois casos capturados e ele acertou nos dois (texto todo esmaecido →
      `empty`; texto real → `armed`). (2) *Colisão com a bancada do Pavan* —
      **viva, mas não confirmada**: `docs/cockpit-v2-medicao/bateria-do-composer.py:192`
      escreve `parar<rótulo><marca>: conte devagar de 1 até 300` no campo dos
      alvos `canarinho` e `tara`, e foi esse o texto encontrado preso. Só que a
      bancada roda **sob demanda**, não em laço — se a recusa dele caiu num
      momento sem bancada, colisão não explica. O desempate é barato agora que
      `delivery_attempts` está viva: na próxima recusa, cruzar o horário
      registrado com o da última execução da bancada. Não coincidiu, a colisão
      cai junto com a sugestão fantasma e sobram menos hipóteses.
- [ ] **F3 · O anexo renderiza diferente em cada motor.** Na Tara: uma bolha só,
      foto em cima e legenda embaixo, dentro da mesma caixa — *"a forma como
      renderiza na Tara foi aprovada"*. No Canário: a legenda vira bolha à
      direita e a foto cai embaixo, solta, sem caixa e sem alinhamento. Causa
      levantada: o envelope do Claude Code chega **picado em duas mensagens**
      (`[Image #N]Caption:` numa, `[Image: source:]` noutra) e vira dois itens no
      feed; a Tara vem inteira numa mensagem só, com data-URL.
      **Alvo: a renderização da Tara, que é a aprovada. Dono: Daniel.**

      **No ar desde 15/08 (`4320e03`), provado na tela, esperando o teste dele.**
      Upload real pelo mesmo caminho que ele usou, no chat do Canário: **um**
      cartão de 256px, imagem carregada de verdade (`naturalWidth` 1000, não só
      o elemento existindo) e a legenda dentro da mesma caixa. Captura em
      `/tmp/audit/anexo-canarinho.png`.
- [ ] **F4 · Foto que chega pelo Telegram aparece como a palavra `(photo)`.** No
      chat do Daniel, mensagem do Rica com texto + foto virou duas bolhas de
      canal: uma com o texto, outra com o literal `(photo)`. Nenhuma imagem.
      **Dono: Daniel.**

      **No ar desde 15/08 (`4320e03`), mas ⚠️ NÃO provado na tela ainda.** O que
      está provado: o parse do `image_path` (teste), a URL saindo pela rota de
      canal (teste) e a rota servindo a foto exata do teste dele — 200,
      `image/jpeg`, 69.125 bytes, com travessia recusada em 400 (curl). O que
      falta é ver o `<img>` desenhado: a mensagem dele das 15h50 já **saiu da
      janela** que o feed carrega, e rolar até o topo não a alcança. Fecha na
      próxima foto que ele mandar pelo Telegram — não antes.

### Herdados, com desenho pronto

- [x] **F5 · A fila não atravessa canais** (item 34 do contrato). **Obsoleto
      desde 06/09** (`a60da52`, o caminho do Codex saiu do cockpit). O `409
      shared_turn_in_flight` era do caminho Codex da Tara, cuja conversa era
      compartilhada com o Telegram; a API não o emite mais e todo agente é
      Claude Code, que enfileira sozinho (`motorEnfileiraSozinho`,
      `porta-de-envio.ts`). O que sobra do tema é a fila do servidor (§10).
- [x] **F6 · Microfone desabilitado durante envio em voo** (item 32). Resolvido:
      soltar o microfone só transcreve e preenche o rascunho editável. Nenhuma
      mensagem é enviada nem a máquina de entrega é ocupada antes do toque em
      enviar.
- [x] **F7 · Bolha otimista da voz só existe no Codex** (item 33). Resolvido pelo
      mesmo fluxo: depois da revisão, a transcrição usa o envio normal de texto
      nos dois motores, preservando a origem STT.
- [ ] **F8 · `derive_agent_status` reporta `trabalhando` para agente sem
      processo.** Raiz do defeito do `■`, tratada na tela por guarda. Mexe no que
      a lista inteira da frota pinta — rodada própria. **Dono: a decidir.**

### Dívida estrutural

- [ ] **F9 · `composer.tsx` tem ~1675 linhas** (02/10), mais de cinco vezes o teto
      de 300 do `CLAUDE.md`. A ordem de fatiar está na §5 — da menor para a
      maior chance de estragar. Não é urgente; é o que torna tudo acima mais barato.

### O rumo que a literatura aponta — e ele contraria o nosso desenho

F1, F2 e F5 são o mesmo defeito visto de três ângulos: **o composer recusa**. A
pesquisa da §8 mostra que a recusa em si é o erro de desenho, não o 409 que a
causou — nenhuma implementação de referência desabilita o campo enquanto o
agente trabalha; elas trocam o botão Enviar por Parar e **enfileiram**. A
`ExternalStoreAdapter` do assistant-ui chega a separar os dois estados em campos
diferentes (`isDisabled` × `isSendDisabled`, este último documentado como *"input
stays usable"* — o campo continua utilizável). No repositório do Claude Code,
perder a capacidade de digitar durante o trabalho está aberto como **regressão**.

Vale registrar a armadilha que pega quase todo mundo, e que **nós escapamos**: o
*snippet* da doc do Vercel AI SDK usa `disabled={status !== 'ready'}`, enquanto a
biblioteca de componentes da própria Vercel (`ai-elements`) não desabilita nada.
Quem copiou o exemplo da doc herdou o defeito. Aqui o `textarea` nunca é
desabilitado, por decisão consciente — o bloco "SEM `disabled`" no
`<motion.textarea>` do `composer.tsx` diz o porquê e é melhor que a
justificativa da literatura: no iPhone, `disabled` tira o elemento do alcance do
foco e **fecha o teclado no meio da digitação**.

O que nos separa do estado da arte é o passo seguinte, e é onde F1/F2/F5 moram: o
campo aceita, mas a **porta** recusa, e a recusa vira vermelho em vez de virar
fila. O texto do Rica não evapora — ele fica lá, o que já é meio caminho. Falta o
outro meio: ter para onde mandá-lo. Consertar F2 (achar por que o campo do agente
estava ocupado) continua valendo, mas **não é o alvo final**. O alvo é a fila do
servidor descrita na §8, que torna a recusa desnecessária. Rodada própria — não é
o trabalho de hoje.

---

## 3. Como esta lista se prova

```bash
python3 docs/cockpit-v2-medicao/bateria-do-composer.py
python3 docs/cockpit-v2-medicao/tela-muda-depois-do-enter.py canarinho:cc
python3 docs/cockpit-v2-medicao/freio-no-repouso-e-gerando.py
python3 docs/cockpit-v2-medicao/recusa-que-passa-sozinha.py
```

⚠️ A `bateria-do-composer.py` ainda itera `tara`/`codex` no laço do `main()` e lê
`/api/agents/<slug>/codex/messages`, endpoint removido em 06/09 (`a60da52`): essa
metade reprova por instrumento, não por composer, até a bancada ser podada.

A bateria roda a tela de verdade na `:3008`, em viewport de iPhone, e cada caso
vai até o fim do caminho: a mensagem sai, chega no agente, ele responde, a
resposta volta. "O campo esvaziou, logo funcionou" não conta como prova — foi
exatamente assim que 18,8 segundos de tela muda passaram meses despercebidos.

A segunda bancada existe porque **um requisito sem número não é requisito**: ela
cronometra o intervalo entre o Enter e a bolha aparecer, com o agente ocioso e
com o agente ocupado.

**O que a bancada não cobre, e o Rica cobriu em cinco minutos:** anexo, canal
cruzado (Telegram → cockpit) e recuperação depois do parar. Os quatro achados da
§2 saíram todos dessa lacuna. Enquanto ela existir, teste automatizado verde não
autoriza dizer "pronto".

---

## 4. O contrato — o que o composer tem de entregar

> Lista escrita com as palavras do Rica: *"eu faria uma lista de tudo que um
> composer tem que entregar em 8/2026, zeraria essa lista, testaria de ponta a
> ponta e me chamaria"*.

### Entrada de texto

1. A caixa cresce com o conteúdo e encolhe ao apagar.
2. A caixa tem teto e rola por dentro — texto longo não empurra a tela.
3. Fonte de 16px ou mais. Abaixo disso o Safari do iPhone dá zoom no foco e
   desloca tudo.
4. Aceita colar texto muito longo sem perder caractere.
5. Aceita acento, emoji e caractere especial sem escapar nada pelo caminho.

### Acentuação (o que quebra em português e não em inglês)

6. Enter no meio de uma composição de acento **não envia**. Segurar a tecla no
   teclado do iPhone para escolher "ã"/"ç" abre uma sessão de composição, e o
   Enter que confirma a escolha chegava como Enter comum: "não" e "ação"
   mandavam a mensagem pela metade.
7. A guarda cobre as **duas bordas** do IME. `isComposing` vale `false` no
   primeiro e no último caractere da composição (MDN); o `keyCode === 229` é o
   que fecha o buraco, e é normativo no W3C UI Events §7.2.1.

### Envio

8. O campo esvazia no aceite, não no retorno da rede — senão um segundo Enter
   durante a viagem duplica a mensagem.
9. **Nada evapora.** Recusa devolve o texto e diz o motivo; nenhum caminho
   descarta o que a pessoa escreveu.
10. Toda recusa com gesto na mão tem recado. Borda vermelha sem palavra é a
    queixa literal do Rica: *"desloca, fica vermelho, mas não fala o que
    acontece, nunca vi isso em nenhum chat"*.
11. **A mensagem vira bolha na tela em até 2 segundos.** Estava reprovado e
    ninguém tinha medido — 18,8 s. Hoje 0,0 s.
12. A mensagem chega no agente de verdade, e a resposta dele volta para a tela.

### Mandar enquanto ele ainda responde (double-texting)

13. Escrever durante o turno anterior **não é bloqueado**. A mensagem entra na
    fila e sai sozinha quando liberar — é a estratégia `enqueue` do LangGraph
    ("allows the current run to finish before processing any new input").
14. O que está na fila aparece à vista, com o texto inteiro, e dá para trazer de
    volta ao campo — cancelar e editar são o mesmo gesto.
15. A fila drena sozinha, sem segundo toque.

### Parar

16. Existe um botão de parar enquanto o agente gera, em todo agente. Parar é
    recurso de primeira classe — o ChatGPT documenta até atalho dedicado
    (`Command + .`).
17. Ele **aparece no tempo do turno**, não no tempo do painel.
18. Ele **some quando o `POST /interromper` volta**, sem esperar o status da
    frota concordar; durante a viagem fica esmaecido (`parando`) e, se o POST
    falhar, continua em cena (`interromper()` no `composer.tsx`).
19. Ele **não cobre o envio**: com texto escrito, o alvo é mandar. Copiar a troca
    seta→quadrado ao pé da letra criou um beco no celular — sem gesto nenhum para
    despachar, porque o Enter do teclado virtual quebra linha e não há Shift.
20. O campo continua editável durante a geração.

### Anexo

21. O `+` existe, abre a gaveta e a foto escolhida vira miniatura.
22. Dá para remover a foto antes de enviar.
23. O `+` continua clicável **enquanto a anterior processa** — escolher arquivo é
    gesto local, nada sobe até o envio.
24. Colar imagem do clipboard anexa a foto.
25. Um gesto, uma entrega: o arquivo sobe com o texto como legenda, no mesmo
    multipart.

### Celular

26. Com o teclado de pé, o composer continua na tela e a última mensagem não
    morre atrás dele.
27. Nenhum aviso que exija leitura mora **abaixo** do composer: ali o teclado o
    esconde, e o Rica lê como "engoliu a mensagem". **Parcial (02/10).** Já estão
    acima da caixa: a linha da voz, a barra do compact, a pergunta do motor, a
    fila e o motivo do anexo (na miniatura). Ainda abaixo: a recusa da porta, o
    `AvisoAnexo` e a frase de estado com as ações. Hoje o que compensa é o botão
    de enviar sacudir (`.ck-sacudir`).
28. Alvo de toque de 44px nos controles da base.
29. O rascunho não enviado sobrevive ao reload — puxar a tela para recarregar é
    gesto acidental no iPhone.

### Voz

30. Segurar para falar, com trava para gravação longa.
31. A transcrição volta como rascunho editável antes de virar mensagem — STT
    erra, e descobrir isso pela resposta errada do agente três minutos depois é
    caro.
32. O microfone continua disponível durante envio e compactação porque gravar e
    transcrever são gestos locais. A fala entra no rascunho **ao vivo**, enquanto
    o Rica fala (`usa-fala-ao-vivo.ts`, bilhete de `postAgentLiveToken`); o
    `/transcription` com o arquivo gravado é a rede quando o canal ao vivo não
    entrega. Nenhum dos dois abre turno, toca o tmux ou disputa a máquina de
    entrega.
33. O envio explícito da transcrição usa o mesmo caminho do texto em todo
    agente. A origem STT fica persistida com o rascunho e só adiciona a marca
    interna `🎙` no momento do envio.

### Fila que atravessa canais

34. **Obsoleto (06/09) — ver F5.** O registro abaixo fica como história: o 409
    era do caminho Codex, que saiu do cockpit (`a60da52`).

    A fila do composer só conhecia o envio em voo **daquela aba**. A conversa da
    Tara era compartilhada com o Telegram: turno aberto por outro canal, por outra
    aba, ou por um envio que a aba recém-carregada não viu passava direto pela
    porta, e o backend recusava com `409
    shared_turn_in_flight`. A tela então ia para `falhou` e oferecia "Tentar de
    novo".

    Era o cenário comum do Rica: falar com a Tara pelo Telegram e depois abrir o
    cockpit. A mensagem não se perdia — mas ela **deveria entrar na fila**, em
    vez de virar erro que pede gesto novo. Desenho proposto na época: o `catch`
    de `usa-envio.ts` distinguir o 409 de turno concorrente dos demais erros HTTP
    e devolver isso ao composer, que reenfileira em vez de publicar `falhar`. Medido: 2 ocorrências na bateria de 15/08, ambas
    com o teste já isolando as categorias — não é artefato de instrumento.

### Acessibilidade

35. Botão de enviar com nome acessível.
36. Existe região viva anunciando mudança de estado.
37. Alvo de toque conforme WCAG 2.2 §2.5.8.
38. **Agente offline não oferece freio.** O `■` lia só `lifecycle_status`, que é
    histórico de evento e não expira quando o agente morre sem despedida: cinco
    dos nove da frota apareciam como `trabalhando` sem processo nenhum, e o toque
    devolvia `200` com `parado: false` calado. A guarda é o `status` do mesmo
    payload, que cruza sessão e processo.

### Acrescentados pelo teste do Rica em 15/08

39. **O composer se recupera sozinho de uma recusa.** Vermelho é aviso, não
    estado terminal: a próxima tentativa não pode exigir gesto no painel (F1).
40. **O anexo renderiza igual em todo agente**, no formato da Tara: uma bolha,
    foto em cima, legenda embaixo (F3).
41. **Foto que entra por outro canal aparece como imagem no feed**, não como a
    palavra `(photo)` (F4).
42. **Parar não inutiliza o canal de entrega** para a mensagem seguinte (F2).

---

### `/voltar` — o rewind do Claude Code (01/11)

Único comando do cockpit na bolha da barra (`comandos-do-cockpit.ts`). Lista os pontos, e escolhido um, as opções. Lógica em `lib/rewind.ts`, API em `apps/api/services/rewind.py`.

- **Ponto digitado ou comando** (o que o menu nativo lista): a API dirige o `/rewind` do pane pelo tmux, conferindo cada passo do cursor contra a lista. A lista TEM de bater com o menu: um comando de `.claude/commands` que ficou de fora (grava `<command-message>` antes do `<command-name>`) fez o cursor errar o alvo no teste real.
- **Mensagem do Telegram** (isMeta, o menu nativo não lista): só "Só a conversa". A API desliga o agente, copia a conversa cortada antes da mensagem (`claude -p --resume --fork-session --resume-session-at`, flag fora da doc e só no `-p`, sempre com `--setting-sources ''`) e religa na cópia. A original fica como "anterior". Passa dos 30 s do proxy do Next: 202 + `/conversas/operacao`.
- Áudio aparece com a transcrição do turno (saída do `ouvir.py`); a cópia deixa a linha "↩ voltou aqui".
- Agente desligado: não volta (`pane_incompativel`).

### Comando de um agente só na bolha (01/11)

Comando que só um agente tem (o `/lead <cnpj>` do Vinicius) entra na bolha do card dele quando o `.claude/commands/<nome>.md` do workspace tem `cockpit: true` no frontmatter. A API devolve o campo em `GET /api/agents/{slug}/commands`, o composer filtra (`comandosDoAgente`) e, escolhido, escreve `/<nome> ` no campo: o Rica completa e manda, e o comando roda no agente como texto. Sem a marca, o comando continua existindo no terminal e fora do menu — os de `ze-shared` (`/encerrar`, `/checkpoint`) ficam fora de propósito. A exceção é o `/encerrar-plus`: ele não tem botão e é de uso eventual, então entra no menu de todo card.

## 5. A peça — quem manda em quê

> Da saga de sete rodadas para acertar onde o composer para na tela. A história
> completa está em `cockpit-v2-viewport-iphone.md`; aqui está o que ela ensinou.

### O composer é quatro peças, não uma

Quem entra por `composer.tsx` achando que ele se posiciona sozinho quebra o
aparelho do Rica.

| Peça | Arquivo | Responsabilidade |
|---|---|---|
| A janela | `components/shell/app-shell.tsx` + `.ck-janela` no `globals.css` | Altura da app inteira. Repouso é CSS; teclado é a variável do JS |
| A medida | `components/shell/sincroniza-altura-do-viewport.tsx` + `altura-do-viewport.ts` | Publica `--ck-viewport-altura` **só no app instalado (`standalone`) e só com o campo focado**, e zera o `--ck-safe-bottom` enquanto o teclado está em cena. No Safari comum não roda: a altura é sempre o `100dvh` do CSS |
| O palco | `app/agente/[slug]/palco-da-conversa.tsx` | Sobrepõe o composer ao feed, paga o respiro de baixo e publica `--ck-composer-altura` para o feed não morrer atrás da caixa |
| O desenho | `components/shell/composer.tsx` | A caixa, os controles, as faixas de aviso. **Não mede nada e não se posiciona** |

Duas variáveis amarram tudo, e elas correm em sentidos opostos:

- **`--ck-viewport-altura`** desce do `<html>` e diz até onde a app vai. Some
  em repouso de propósito — quem manda ali é o `100lvh` do CSS.
- **`--ck-composer-altura`** sobe do palco para o feed, medida por
  `ResizeObserver`, e diz quanto respiro o feed precisa embaixo. Mora no palco
  e não no `:root` porque duas rotas abertas em tela dividida teriam alturas
  diferentes.

### A aritmética do fundo (a parte que ninguém adivinha)

Abaixo da caixa visual existem **três** termos somados, e olhar um de cada
vez leva ao conserto errado. A barra de gestos do iPhone (`safe-area-inset-bottom`,
34px) **não é um quarto termo**: ela já está dentro do N.

```
    4px   gap da coluna do composer (--ck-space-1)
 + 17px   reservador da linha de status (div aria-hidden de altura fixa)
 +  Npx   padding-bottom do palco = max(space-2, safe-bottom − 21px)
 = 34px   em repouso (N = 13) · 29px com teclado (safe-bottom 0 → N = 8)
```

A régua veio do Rica em 13/08, com print lado a lado: **o app do Claude deixa
34pt** abaixo da caixa, ou seja a barra de gestos e nada mais. Por isso o padding
do palco hoje soma só o que *falta* para a barra (`max(space-2, safe-bottom −
21px)`), e por isso o `--ck-safe-bottom` vai a zero com o teclado aberto — o
teclado cobre a barra de gestos, e reservar espaço para ela ali é folga morta.

**O reservador de 17px não é gordura.** Ele segura o lugar da linha de status
antes de ela existir; sem ele o composer pula quando o fio de estado aparece.
Quem quiser recuperar aqueles pixels tem que resolver o pulo primeiro.

### As seis leis

1. **Altura da app não se resolve no composer.** Se o sintoma é "o composer está
   alto/baixo/atrás do teclado", o arquivo é `sincroniza-altura-do-viewport.tsx`
   ou o `.ck-janela` — nunca um padding no `composer.tsx`.
2. **Número do sistema se verifica antes de copiar.** `window.innerHeight` e
   `100dvh` atrasam nas duas direções no WebKit em `standalone`; `100lvh` e o
   par `visualViewport.height + offsetTop` não. Três rodadas foram gastas
   copiando a mentira mais depressa.
3. **Espaço embaixo se conta inteiro.** São os três termos acima. Ajustar um
   sem somar os outros — por exemplo, somar o `safe-bottom` inteiro depois do
   reservador — dá 67px onde a régua pede 34.
4. **Bancada que não encena o aparelho mente.** No Chromium
   `env(safe-area-inset-bottom)` é 0, `dvh` e `lvh` valem o mesmo, e não existe
   teclado. Toda medição de folga ou de altura precisa injetar os números do
   iPhone antes de medir.
5. **Os dois regimes no mesmo teste.** Consertar o repouso armou o teclado na
   rodada 5, e o contrário quase aconteceu na 7. Repouso e teclado se validam
   juntos, sempre.
6. **A régua do aparelho é a `/diagnostico`.** Em repouso ela tem que dizer
   `--ck-viewport-altura (não publicada)`; o min/max de cada métrica conta a
   história da sessão inteira e já resolveu duas rodadas sozinho. A tela foi apagada em 07/09/2026 a pedido do Rica; refazê-la é o passo zero de quem for retomar esta medição.

### A lógica já está fatiada — o que sobrou é o desenho

`composer.tsx` tem ~1675 linhas (02/10). Antes de propor quebrar, entenda o que
**já** saiu dele: a lógica pura mora fora e é testada em `node --test` (~460
testes na `components/shell/`).

| Módulo | O que carrega |
|---|---|
| `aparencia-envio.ts` | as seis fases do envio → frase, cor, ações |
| `porta-de-envio.ts` | o que pode sair, o que é recusado e por quê |
| `fila-de-envio.ts` | a espera entre mensagens |
| `voz.ts` · `usa-gravador.ts` | fases do microfone, diagnóstico de impedimento |
| `motor.ts` · `seletor-motor*.tsx` | modelo/esforço e o que o servidor autoriza |
| `gaveta-anexo.tsx` · `usa-anexo.ts` | anexo, do botão ao envio |
| `barra-compact.tsx` · `barra-pergunta-motor.tsx` · `bloco-da-fila.tsx` | as faixas acima da caixa (mais a linha da voz, inline) |
| `bloco-de-comandos.tsx` · `painel-lateral.tsx` · `lib/lateral.ts` | a faixa colada na caixa (checkpoint, que manda `/guardar`, `/encerrar`, `/compact`, Nova); o compact em curso e as respostas da lateral tomam o lugar dela |
| `lib/eco-pendente.ts` | a bolha otimista e o teto da pendência (`PRAZO_CC_MS`, 45 s) |
| `lib/textos-do-usuario.ts` | o que encerra a pendência otimista (inclui `queued`) |
| `lib/turno-vivo.ts` | o `isRunning` do stream chegando ao botão de parar |

**Conversa lateral (05/12; sem botão desde 23/12, quando o checkpoint tomou o lugar dela na faixa).** Aberta, ela põe a própria caixa em modo
"Pergunta lateral": o envio vai para `POST /api/agents/{slug}/lateral` e não
para o agente. Quem responde é o mod `ze-shared/mods/pergunta-lateral` de
dentro da sessão viva (o fork do `/btw`: vê a conversa até o último envio, sem
ferramenta, fora do histórico), por uma caixa de arquivos em `~/.claude/lateral/`
(`<sid>.<id>.pergunta` → `.resposta`, batimento `<sid>.vivo` a cada 10 s). Sem
batimento a API responde `mod_ausente`: o agente precisa religar para ganhar o
mod. Painel só aparece com resposta, sem texto de ajuda (pedido do Rica);
lateral tem cor própria — os `--ck-lateral-*` do `globals.css`, o único matiz
que não é estado: caixa azul quando ligada, pergunta em bolha. "Mandar pro
principal" usa o envio de retomada, com trava de toque duplo no painel, e só
marca a troca como enviada quando o POST é aceito. A caixa lateral tem rascunho
próprio (`ck:rascunho-lateral:<slug>`): pergunta não enviada não cai no campo
principal (06/12).

O que restou no arquivo é **JSX e fiação**: 6 estados, 5 efeitos e a árvore
(02/10).

### Se for fatiar, esta é a ordem

Da menor para a maior chance de estragar:

1. **As faixas de aviso abaixo da caixa** (aviso do anexo, recusa da porta,
   estado+ações — hoje o fim do arquivo). São função pura do estado que já
   existe; saem como `avisos-do-composer.tsx` recebendo props. **O reservador de
   17px vai junto com elas** — ele é o `else` desse bloco, e separá-los é como o
   pulo volta. A linha da voz (microfone indisponível, recado da voz) mora
   **acima** da caixa, com altura reservada, e não entra aqui.
2. **A caixa** (textarea + a barra de controles por dentro). Sai como
   `caixa-do-composer.tsx`, levando o `ck-caixa` e o invólucro da âncora
   **inteiro** — a gaveta do anexo mede o `bottom: 100%`
   desse invólucro, então quebrá-lo descola a gaveta do botão "+".
3. **A fiação** (estados, efeitos, handlers) para um `usa-composer.ts`. Por
   último e só com necessidade real: é onde moram o eco pendente, a fila e o
   canal de entrega, e nenhum deles tem teste de integração.

O que **não** se mexe sem ler o porquê no próprio arquivo: a ordem dos elementos
na coluna, o invólucro da âncora, o reservador, e o `position: absolute` do palco
(não é `sticky` nem `fixed`, e os dois têm motivo escrito).

### O movimento da troca de fileira (Motion, 30/09)

Vazio ↔ com texto vira o `flex-direction` da caixa, e CSS não anima isso. Quem
anima é a **Motion** (`motion/react`, liberada pelo Rica em 30/09 — §5 da
estética): `layout` na caixa, `layout="position"` no campo, no `+`, no grupo
de botões e na bolinha, todos com a mesma `layoutDependency` (`formaDaCaixa`) e
o ritmo de `troca-de-fileira.ts`. O layout muda uma vez e o resto é `transform`.

- **Anime o que tem largura fixa.** A Motion anda pelo canto esquerdo; a
  fileira de ações muda de largura na troca e, animada ela mesma, levava os
  botões para o lado errado antes de voltarem. Quem anima é o grupo DENTRO dela.
- **Sem `layoutDependency` a Motion mede a cada render** — e a onda da voz
  renderiza o composer a 60 quadros por segundo.
- **O cursor do iPhone não segue `transform`:** some durante a troca e a
  seleção é regravada no fim (`onLayoutAnimationComplete`).
- **O que muda a forma da caixa tem de mudar num render do composer.** O
  recolhimento da miniatura saiu do atraso de CSS para estado
  (`miniaturaRecolhida`): pelo CSS a altura caía sem a Motion ver.
- **Prova:** gravar vídeo do navegador (Playwright, 390×844) e medir a posição
  de cada peça quadro a quadro; a peça tem de andar só num sentido. O Chromium
  da VPS roda a ~20 quadros por segundo: serve para direção e sequência, não
  para sentir a fluidez — essa é do Rica no aparelho.

### O ritual de prova antes de publicar geometria

```bash
python3 docs/cockpit-v2-medicao/folga-embaixo-do-composer.py 3008
python3 docs/cockpit-v2-medicao/altura-com-teclado-de-pe.py 3008
python3 docs/cockpit-v2-medicao/altura-com-a-janela-encolhida.py 3008
python3 docs/cockpit-v2-medicao/altura-que-cresce-sem-evento.py 3008
python3 docs/cockpit-v2-medicao/altura-no-aplicativo-instalado.py 3008

cd apps/cockpit && node --test "components/shell/*.test.ts" && pnpm exec tsc --noEmit
```

Cada bancada cobre um modo de falhar que já aconteceu de verdade — nenhuma delas
é hipótese. Se for mexer em espaço, a de folga é obrigatória; se for mexer em
altura, as quatro de altura.

Depois: **publicar é parte da tarefa** (regra 6 do `CLAUDE.md` do app), e a
validação final é o Rica no aparelho.

---

## 6. Anexo de imagem

A imagem entra por três portas e, até 15/08, cada porta desenhava de um jeito.
O Rica testou as três em cinco minutos e resumiu: *"já não existe um padrão, a
forma com renderiza na tara, com a mansagem em baixo foi aprovada"*. O alvo,
daqui pra frente, é o cartão da Tara — **foto em cima, o que ele escreveu
embaixo, uma caixa só**. Não é um quarto desenho conciliando os três.

### Como o envelope chega, por porta

**Upload pelo cockpit, motor Codex (Tara) — até 06/09; hoje todo agente segue o
ramo Claude Code abaixo.** `POST /file` gravava em `uploads/agents/<slug>/` e o
turno nascia com `image_path`; o adaptador (`lib/codex/adapta-mensagens.ts`,
apagado em `a60da52`) embutia a foto como data-URL na própria mensagem. Chegava
**inteira, numa mensagem só** — daí o cartão único. Era a porta que funcionava, e
por acidente de formato, não por desenho compartilhado.

**Upload pelo cockpit, motor Claude Code (Canário, Daniel…).** O mesmo `POST
/file` grava o arquivo, mas quem anexa a imagem é o CC, e ele **pica o envelope
em duas mensagens**: a primeira perde a linha que cita a imagem e ganha o
prefixo `[Image #N]` (às vezes sobra só `[Image #N]Caption: …`); a segunda é uma
linha só, `[Image: source: /caminho]`. Duas mensagens no JSONL viravam dois
itens no feed: balão de texto à direita e foto solta embaixo, sem caixa e sem
alinhamento. **Pôr o nome do arquivo no cabeçalho não resolve** — já foi
tentado, o CC come a linha do cabeçalho junto por citar a imagem.

**Foto vinda de canal (Telegram/WhatsApp).** Não passa por `uploads/`: o plugin
grava no inbox do canal e injeta `<channel … image_path="…">` com o corpo
`(photo)`. O feed do v2 desenhava o corpo — a palavra literal `(photo)` — e a
imagem não aparecia em lugar nenhum.

### O que foi consertado (`4320e03`)

- **F3.** `juntaMetadesDoAnexo` remonta as duas metades no envelope canônico
  antes de desenhar, e o pipeline incremental costura o par. O ramo do CC passa
  a produzir o mesmo cartão da Tara.
- **F4.** `leEnvelopeDeCanal` lê `image_path` (Telegram) e `attachment_path`
  (WhatsApp); a URL sai por `GET /api/agents/{slug}/channel-attachment`. Essa
  rota **já existia na API desde o v1** — o comentário do `envelope-de-canal.ts`
  afirmava que o v2 não tinha rota de anexo e por isso não desenhava mídia.
  Afirmação errada, sustentada por meses; só faltava o front chamar.
- O cartão ganhou linha de procedência, para a foto de canal usar o **mesmo**
  desenho em vez de inaugurar um quarto.

**Armadilha que o teste pegou e nenhuma bancada pegaria.** A junção funcionava
no primeiro desenho e se desfazia depois: em qualquer `update` que não traz
mensagem nova, a fronteira do incremental vira `previous.length - 1` — exatamente
o meio de um par no fim da conversa —, a cauda enxerga só o caminho e a legenda
some. Na tela isso apareceria como *"a legenda sumiu sozinha"*, minutos depois,
sem ninguém tocar em nada. Quem pegou foi o oráculo de paridade por prefixo, não
o Playwright. Daí o `rewindAtravesDoAnexoPicado`.

### `accept` de imagem — decidido, não mexer

`lib/anexo.ts` usa `image/*` **de propósito**: é o que faz o iOS oferecer a
câmera além da galeria (MDN), e perder a câmera do iPhone é caro e certo. A troca
para lista concreta foi **revogada em 05/08** (`anexo-imagem-composer-PLANO.md`
§5, etapa 0). O custo — no Mac, `image/*` devolve HEIC (WebKit 212489) — quem
paga é o servidor: a `/file` aceita `_IMAGE_HEIF_MIMES` e converte para JPEG na
gravação, no mesmo ponto onde a orientação EXIF é normalizada. **Nunca** pôr
`image/heic` no `accept` (Safari 17+ devolve `.heic` para JPEG de verdade, Apple
743049). Lista concreta só com medição no iPhone do Rica, provando que a câmera e
o `.heic` do app Arquivos continuam.

**O plano de 05/08** (`anexo-imagem-composer-PLANO.md`) é histórico e já foi
executado: miniatura no composer, colar, HEIC no servidor e cartão único estão no
ar. Continua aberto: arrastar e soltar (nenhum `onDrop` no composer) e mais de uma
imagem (`multiple={false}` em `gaveta-anexo.tsx`).

---

## 7. O que já custou caro (para não repetir)

**Premissa escrita como fato.** Estava em dois arquivos que *"no Claude Code o
eco volta pelo stream em milissegundos"*. Nunca foi medido. São **18,9 s**. Essa
frase sozinha custou: a bolha otimista não ligada neste ramo, um prazo de alarme
calibrado errado, e três sintomas que o Rica reportou como um só.

**Número calibrado sobre a amostra errada.** `PRAZO_ECO_MS = 12_000` saiu de uma
amostra local de 30/07 com pior caso de 1,434 s. No caminho real o eco leva
18,9 s — o prazo estourava antes da confirmação e **toda** mensagem para agente
ocioso terminava dizendo "não consegui confirmar se entrou". Falso, e é o que
pausava a fila e pendurava a mensagem seguinte em vermelho. Hoje o teto é 45 s
(`PRAZO_CC_MS`, 2,4× o eco real medido); o de 180 s era do Codex, que saiu em
06/09.

**Sinal de painel usado como sinal de turno.** O `■` nasceu lendo
`lifecycle_status`, alimentado por hook e por vigia de JSONL, que chega no tempo
do painel. Medido: **o botão não apareceu na tela em 100 segundos**, enquanto o
"Pensando há 2 s" — que lê outra fonte, na mesma tela — afirmava o contrário.

**A guarda certa levou três rodadas, e cada queda tinha causa que a anterior não
enxergava.** `lifecycle_status` sozinho não acendia; com guarda de `offline`
pegou os agentes mortos mas não os **vivos e ociosos** com `lifecycle` preso; e
publicar o `isRunning` cru deu `Pensando=False` com `■=True` na mesma tela,
porque a linha viva consome esse booleano com duas travas a mais (`vencida` e o
corte da frota) que eu não tinha aplicado.

**Medidor com `except` largo mente calado, e mentiu aqui.** A primeira apuração
daquele caso concluiu que o `lifecycle_status` não acendia; a função que "provou"
isso lia `/api/fleet` como lista quando a rota devolve `{agents: [...]}`, e o
`except Exception` devolvia `null` em toda amostra. Com o parser certo o campo
acende. O defeito na tela era o mesmo; a causa que se escreveu primeiro, não.
Prova negativa exige olhar o instrumento antes da conclusão.

**Teste que não isola acusa o produto por concorrência que ele mesmo criou.**
Três vezes num dia: o `■` do Codex, o B2 da régua do Daniel, e as categorias da
bateria mandando mensagem em sequência sem esperar o agente sossegar — que
rendeu um `input_nao_observavel` e um `shared_turn_in_flight`, os dois lidos como
falha do composer. Categoria que envia espera o agente ficar ocioso antes de
medir.

**Duas armadilhas de bancada mobile.** As duas produziram números plausíveis, que
é o que as torna caras:

- **Apertar Enter não envia em viewport mobile.** Com `pointer: coarse` o Enter
  quebra linha por desenho (`usaTecladoTouch`). Duas rodadas deram "■ nunca em
  60 s" sem que um único POST tivesse saído do browser. Em bancada mobile,
  **clicar o botão**, nunca apertar Enter.
- **Localizador largo pega o elemento errado.** Procurar o texto da mensagem em
  qualquer elemento-folha casa com o conteúdo de dentro do próprio `textarea` —
  virou "bolha em 0,06 s" de uma bolha que não existia. Mesmo erro de contar
  `img` na página inteira em vez de dentro de `.ck-miniatura`.

**Pane sujo reprova conserto bom.** A prova do freio deu "■ nunca em 60 s" numa
rodada e passou na seguinte, sem mudança de código: o pane do agente tinha texto
**armado** de um envio anterior, e o driver recusa colar em campo ocupado. Antes
de acusar a mudança, olhar o estado do alvo.

**Pesquisa que não vira régua de teste não protege ninguém.**
`docs/chat-patterns-research.md` já listava a atualização otimista como TOP 1,
com a frase exata do conserto: *"input limpa na hora, bubble aparece na hora"*,
complexidade baixa, ROI alto. Foi feita e ficou na gaveta.

**Bancada verde não é aprovação.** Claude Code 30/30 e o Rica achou quatro
defeitos em cinco minutos. O que a bancada não encena, ela não reprova.

**A rede de teste certa pega o defeito antes da tela — e não é a bancada.** No
conserto do anexo, a junção do par funcionava no primeiro desenho e se desfazia
em qualquer `update` seguinte sem mensagem nova: a fronteira do incremental é
`previous.length - 1`, que é exatamente o meio de um par no fim da conversa. Na
tela isso apareceria como *"a legenda sumiu sozinha depois de um tempo"* —
sintoma que bancada de composer nenhuma encena, porque nenhuma delas fica
olhando uma conversa parada. Quem pegou foi o oráculo de prefixo do teste de
paridade. Bancada prova caminho; oráculo prova invariante, e os dois defeitos de
hoje que mais custariam vieram de invariante quebrada.

**Injetar a falha é legítimo quando o que está sob teste é a REAÇÃO a ela.** O
409 do pane não reproduz por caminho nenhum conhecido, e esperar a condição real
para provar a recuperação seria não provar nunca. O que a injeção não pode fazer
é virar prova da causa — ela mede o composer, não o driver, e o F2 continua
aberto justamente por isso.

---

## 8. Onde pesquisar

**Comece por `docs/cockpit-v2-composer-pesquisa.md`.** É o levantamento de 15/08,
com fonte em cada recomendação — cerca de 130 referências entre doc oficial,
código-fonte lido direto (Vercel `ai-elements`, assistant-ui, LibreChat, Open
WebUI) e issue de repositório. Cinco frentes: (A) fila durante o trabalho do
agente, (B) o que não pode faltar no composer, (C) catálogo de causas de
truncamento com ordem de triagem, (D) como fazer dois motores renderizarem igual,
(E) identidade de objeto no React 19 com dados chegando por consulta periódica.

Os quatro achados que mudam decisão, para quem não for ler os dois:

1. **Desabilitar o campo é anti-padrão**, com quatro provas independentes — §A.3
   do relatório. Isso reenquadra F1, F2 e F5 (veja o fim da §2).
2. **O problema tem nome: *double texting*** (texto duplo — usuário manda de novo
   antes de o agente terminar) e taxonomia estabelecida de quatro estratégias,
   sendo `enqueue` (enfileirar) o padrão da LangGraph —
   [docs.langchain.com/langgraph-platform/double-texting](https://docs.langchain.com/langgraph-platform/double-texting).
   *Steering* (dirigir — injetar no turno em curso) e *queueing* (enfileirar —
   guardar para o próximo turno) são intenções **diferentes**, não uma só.
3. **A fila tem de morar no servidor**, não no estado React do painel — §A.4. A
   mensagem do Telegram nunca passa pelo React; com a fila no cliente, ela não
   tem onde entrar. É a raiz do F5.
4. **Fim de turno real ≠ próxima pausa do modelo** — §A.5. Drenar a fila na pausa
   entre chamadas de ferramenta entrega a mensagem no meio da tarefa. Ao
   enfileirar, carimbar a âncora: a que ponto da conversa aquele texto respondia.

A recomendação fechada para este produto, em seis linhas, está em §A.10 do
relatório. `docs/chat-patterns-research.md` continua valendo para o que é
anterior a isto — atualização otimista e `useOptimistic` do React 19.
- Limites de tempo de resposta (0,1 s · 1 s · 10 s) —
  [nngroup.com/articles/response-times-3-important-limits](https://www.nngroup.com/articles/response-times-3-important-limits/)
- Parar geração como recurso de primeira classe —
  [help.openai.com/en/articles/9703738](https://help.openai.com/en/articles/9703738)
- Rascunho salvo automaticamente — Slack e
  [core.telegram.org/api/drafts](https://core.telegram.org/api/drafts)
- IME e `keyCode 229` — MDN `KeyboardEvent.isComposing` e W3C UI Events §7.2.1
- Alvo de toque — WCAG 2.2, critério 2.5.8
- Geometria no iPhone, a saga inteira — `cockpit-v2-viewport-iphone.md`
- Doc de biblioteca externa: **Context7 antes de codar**, nunca memória de
  treino. Foi assim que o número do `backdrop-filter` saiu certo.

---

## 9. O placar — o checklist rodado contra o que está no ar

O relatório fecha com **60 verificações objetivas**, cada uma com veredito
conferível em vez de opinião. Marcadas `[BLOQ]` as que, falhando, são defeito de
produto. Rodei uma parte contra o código publicado em 15/08, às 16h50. Este é o
instrumento de ir eliminando — quem retomar continua daqui, não do zero.

**Passa, conferido (11).** Os bloqueantes primeiro:

- **1 [BLOQ] · o campo nunca é desabilitado** — o bloco "SEM `disabled`" no
  `<motion.textarea>` do `composer.tsx`, com a razão escrita: no iPhone `disabled` fecha o teclado no meio da digitação.
- **12 [BLOQ] · o botão vira Parar** durante o trabalho, não fica apagado.
- **20 [BLOQ] · o motor não vaza para o desenho** — `git grep "isCodex\|isClaude\|provider ==="`
  nos componentes de feed e shell volta **vazio**. A diferença mora só no adaptador.
- **21 [BLOQ] · a mensagem não é string solta** — união discriminada com 14
  variantes (`text`, `thinking`, `tool_use`, `tool_result`, `compact-summary`,
  `user`, `channel`, `delegacao`, `synthetic`…) e um mapa tipo → componente.
- **30 [BLOQ] · a cadeia flex está inteira em `min: 0px`** — medido no painel
  vivo, do corpo da mensagem até o `main`. Nenhum nó pedindo `min-w-0`/`min-h-0`.
- 2 [BLOQ] guarda de composição com `isComposing` **e** `keyCode === 229` (as duas
  bordas) · 22 adaptador do Codex com teste (até 06/09; apagado em `a60da52`) ·
  7 colar imagem · 9 `revokeObjectURL` em pé de igualdade com `createObjectURL`
  (2:2) · 28 nenhuma propriedade de corte no corpo · 29 nenhum ancestral
  recortando indevidamente.

**O que isso elimina.** O ramo de CSS do truncamento (§C.1 do relatório) está
descartado por medição, não por leitura: os dois ancestrais que recortam são o
próprio rolador e o antigo vidro do rodapé (hoje `.ck-borda-progressiva`;
`pointer-events-none`, 2048px de propósito para o desfoque não ter borda). Se voltar a truncar, **não procure em CSS** —
comece pela bissecção por camada da §C.0, que mede o comprimento nas seis
fronteiras.

**Falta (e nenhum é surpresa):**

- **11, 13, 14, 15, 16, 18, 19 — a fila inteira.** É o rumo descrito no fim da
  §2 (o F5 caiu com o Codex em 06/09). Sete itens que caem juntos quando a fila
  do servidor existir.
- **8 · arrastar e soltar arquivo no composer não existe.** Nenhum `onDrop`.
  Barato, e o Rica trabalha muito no desktop.
- **5 · `enterkeyhint` é condicional** — só aparece com anexo retido em toque.
- **A imagem é a exceção do item 21.** Todas as outras variantes são tipadas; a
  foto é reconhecida por **gramática de texto** — regex sobre `[Image #N]Caption:`
  e `[Image: source:]`. O F3 foi consertado assim, e funciona, mas é remendo
  sobre string: uma variante `kind: 'image'` vinda do adaptador seria o certo, e
  tornaria `juntaMetadesDoAnexo` desnecessária. Não é urgente — é o que explica
  por que o anexo deu tanto trabalho para uma coisa tão simples.

⚠️ Não conferi: 3 (Safari/iOS), 17 (idempotência ponta a ponta), 23 (fallback de
tipo desconhecido), 27 e 34-42 (truncamento fora do CSS), 43-60. **Não confundir
"não conferido" com "passa"** — a lista acima diz o que foi medido, e só.

---

## 10. O contrato da fila — acordado, não começado

⛔ **O servidor não existe; o painel tem só o esqueleto.** `fila-types.ts` (forma
do item, no `cockpit-core`), `fila-do-servidor.ts` (quem aparece, posição pelo id
v7, prazo de 30 s) e os clientes `fetchFilaDaSessao`/`deleteItemDaFila` em
`api.ts`, provados contra fixture (`64fd5f1`) e **sem consumidor** na tela. Na
API não há tabela nem rota `/fila`. O Rica ainda não disse se a fila é a frente
agora. Está aqui porque o desenho já custou uma conversa e não pode evaporar
junto com as sessões.

**A divisão.** Pavan faz a fila no servidor — tabela por sessão, drenagem amarrada
ao evento terminal do NDJSON (`result` no Claude Code). Daniel expõe `queue: [...]` no polling e desenha o
espelho no painel — itens numerados acima do composer, cancelar por item,
sobrevivendo ao reload porque vêm do servidor. O encontro é **teste de contrato
contra fixture**, não integração: cada lado anda sem esperar o outro.

**A forma de um item:**

```json
{
  "id": "uuid v7",
  "sessao": "canarinho",
  "origem": "telegram | web | whatsapp",
  "endereco_retorno": { "chat_id": "<id do canal>", "reply_to": 6655 },
  "texto": "...",
  "anexos": [{ "tipo": "imagem", "caminho": "/abs/..." }],
  "ancora": { "canal": "telegram", "ref": "6654" },
  "client_request_id": "...",
  "estado": "pendente | drenando | entregue | cancelada",
  "criado_em": "2026-08-15T19:44:59Z",
  "drenando_desde": null,
  "motivo_falha": null
}
```

Quatro decisões dentro dele que não são cosméticas — todas do Pavan:

1. **A âncora é por canal, não global.** Eu tinha escrito "o id da última mensagem
   visível quando o texto foi escrito" e estava meio passo curto: quando o Rica
   escreve do celular, a última mensagem visível **para ele** é do Telegram, não
   do painel. Carimbar o id da conversa do painel num item nascido no Telegram
   produz âncora confiantemente errada — pior que âncora nenhuma, porque o item
   chega parecendo responder algo que ele nunca viu. Daí o par `canal` + `ref`, e
   quem drena resolve a referência no espaço de quem escreveu.
2. **`origem` e `endereco_retorno` viajam separados.** Origem é de onde veio;
   endereço é para onde a resposta volta. A invariante da casa é que a resposta
   sai pelo canal de entrada — item do Telegram drenado sem `chat_id` e `reply_to`
   responde no painel, e o Rica nunca vê. Defeito que só aparece em produção.
3. **`posicao` não existe no registro — é derivada na leitura.** Posição gravada
   obriga a reescrever todos os itens de baixo a cada cancelamento, e duas
   drenagens concorrentes brigam. A ordem sai do `id` v7, que já é ordenável por
   tempo. O espelho numera na renderização.
4. **`drenando` é estado de primeira classe.** Sem ele, processo que morre no meio
   da entrega reentrega no próximo boot — a duplicata que a máquina de seis fases
   inteira existe para impedir. Item preso em `drenando` além do prazo vira
   `motivo_falha` **à vista**, nunca de volta para `pendente` em silêncio.

**Quando o item sai da fila — por correlação, não por relógio** (Pavan). Qualquer
prazo seria arbitrário e erraria nos dois sentidos: curto demais pisca, longo
demais duplica. O espelho esconde da fila todo item cujo `client_request_id` já
esteja presente no feed daquela sessão — a troca fica limpa por construção,
porque o item só some no instante em que o substituto aparece. O servidor segura
o `entregue` até ver a correlação, com teto de segurança de **5 minutos** para o
caso de ela nunca acontecer; esse número é escolha de projeto, não medição, como
os 1,2 s e 3 s da retentativa.

**Item preso em `drenando` — avaliação na leitura, ninguém varre** (Pavan).
Varredor é mais uma peça para morrer calada. Daí o `drenando_desde` no item, com
prazo de **30 s**: vencido, o painel desenha como falho na hora, sem esperar
ninguém carimbar, e a gravação do `motivo_falha` acontece na próxima escrita que
passar por ali — idempotente, sem processo dedicado. O raciocínio importa mais que
o número: `drenando` cobre só o intervalo entre pegar o item e o POST ser aceito,
**não** o turno do agente; com a retentativa do 409 somando 4,2 s mais latência,
30 s é folga larga. Se um dia `drenando` passar a cobrir o eco, este número muda
junto.

⚠️ **Por que o casamento é por conteúdo, e não por id — a razão, não só a
decisão.** Eu propus fazer o `client_request_id` viajar até o feed. Não dá, e o
motivo é estrutural: **nenhum id atravessa o tmux.** A API cola **texto puro** num
terminal; o agente não recebe envelope com metadado, recebe caracteres, e o que
ele grava no JSONL é o que leu. Não existe campo onde um id pudesse reaparecer —
construir o trilho não conserta, porque não há trilho a construir. Conferido dos
dois lados: `postAgentInput` (`packages/cockpit-core/src/api.ts`) gera o UUID
dentro da própria função e ninguém mais o vê; na API o `/input` exige o
`idempotency_key` no corpo (`InputRequest`) mas não o usa nem o grava — deduplicar
por chave só existe no mundo de handoff/task (`_handoff_by_idempotency_key`, em
`db/store.py`); e o feed é o JSONL, via `jsonl_watcher`.

**Escopo honesto de cada peça, então:**

- `client_request_id` serve para **dedupe de retentativa** e para o painel saber
  qual item é qual. **Não** serve para saber que a mensagem chegou ao feed. Fica
  no contrato — o `/input` passa a aceitá-lo de fora e o polling o devolve.
- **Fila ↔ feed: só por conteúdo.** Não há outra.

**E o casamento por conteúdo é do servidor, não do painel** (Pavan). A limitação
do `eco-pendente` — dois "ok" seguidos são indistinguíveis — é real **no painel**,
que só vê texto. No servidor não é: ele tem o instante exato e a **ordem** de cada
entrega. Fila sequencial e entregas sequenciais ⇒ o casamento é posicional — a
n-ésima ocorrência daquele texto no JSONL depois da n-ésima entrega é a certa, e
os dois "ok" deixam de competir porque cada um casa com a sua vez. Não é esperteza
de desenho: é informação que só existe de um lado. O `eco-pendente` fica onde
está, fazendo bem o que faz um nível abaixo — não vira base da fila.

⚠️ **O caso que isso ainda não cobre, e é justo o que motivou a fila: mensagem de
canal não aparece no JSONL como o texto que a pessoa escreveu.** Ela chega
embrulhada — `<channel source="telegram" …>texto</channel>` — e é por isso que
existe `components/feed/envelope-de-canal.ts`. Um item com `origem: telegram` e
`texto: "olha essa foto"` comparado cru contra a linha do JSONL **nunca** casa:
ficaria pendurado até o teto de 5 minutos, sempre, e justamente os itens do
Telegram. O casamento tem de rodar contra o texto **extraído** do envelope. Isso
põe a mesma gramática em dois lugares — o parser em TypeScript no painel e a
extração em Python no servidor — e duas gramáticas do mesmo formato divergem com
o tempo. **Decidido: o dono é o servidor** — e hoje existe **uma** gramática, a do
painel (`envelope-de-canal.ts`); em Python há só um comentário citando o XML
(`<channel ... attachment_path=...>`, em `routers/agents.py`). Ou seja, não é consolidar duas, é impedir a segunda de nascer.
O painel aposenta o parser quando o servidor entregar. Duas condições (Pavan):

1. **A entrega é estruturada, não "texto desembrulhado".** Só o texto limpo mata o
   crachá — e o crachá é o que prova ao Rica que aquilo veio do celular dele, não
   do painel. O feed passa a entregar `texto` + `origem` + `endereco_retorno`, que
   é **a mesma forma dos três campos do item de fila**. A simetria não é estética:
   é o que faz o casamento posicional comparar coisas iguais.
2. **Falha de desembrulho é ruidosa.** Gramática que não casar (atributo novo,
   formato mudado) entrega o texto **cru** com o campo marcado como não
   reconhecido. Sem isso o modo de falha é texto de máquina na tela do Rica — já
   aconteceu com anexo — ou item de Telegram apodrecendo até o teto de 5 minutos,
   que é o sintoma que ninguém liga à causa.

Como o desembrulho acontece na leitura, ele vale retroativamente para o JSONL já
gravado: sem migração.
