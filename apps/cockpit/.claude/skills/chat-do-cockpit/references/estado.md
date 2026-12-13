# Estado da varredura de 12/12/2026

Relatórios inteiros: `varredura-feed-sse-2026-12-12.md` (20 itens) e `varredura-voz-composer-2026-12-12.md` (20 itens). Numeração abaixo é a deles.

## Já no ar (VPS e Arsenal)

- **Pacote 1, confiabilidade** (`1a65079b`..`949eedd6`): cartão de ask_user · API reiniciada não pula eventos · envio sem eco não prende a fila · reconexão não mistura conversa · reenviar não duplica a ordem · fila e recusada voltam depois de recarregar · cabeçalho segue troca em outra aba · sem rede sai sozinha quando volta.
- **Pacote 2, voz estilo Telegram** (`143a7b59`..`050ba779`): microfone nunca sem Parar/Descartar · ditado cortado cai na transcrição inteira · provisório não sai nem apaga edição · áudio guardado para ouvir/retranscrever · cronômetro, cancelar e cadeado ao segurar.
- **Pacote 3, velocidade** (`08568187`..`2b7fabb6`): feed 6 (abre pelo fim) · 7 (frota projetada) · 8 (órfãs lineares) · 15 (eco fora do incremental) · 16 (stream único chat+voz) · 17 (troca na mesma conexão) · 10 (rolar além dos 300 até o início real, `d635fd87`, aprovado pelo Rica em 12/12).

## Teste de tela do Canário (12/12, Chrome imitando iPhone)

Abrir pelo fim, rolar além dos 300 até "Início da conversa", seta de voltar ao fim, troca de agente e console: tudo ✅. ⚠️ Uma vez a área do chat ficou vazia ~0,3 s na primeira abertura do Daniel vindo da home; não reproduziu no Pavan. Sem cobertura: Safari real, 4G simulado, mensagem nova chegando.

## Sobra (não feito)

- Feed 18 — botão de novidades conta linhas, não respostas.
- Feed 20 — síntese de voz com I/O síncrono no loop da API (baixa).
- Demais itens dos dois relatórios que não aparecem nos pacotes acima: conferir no relatório e no `git log` antes de pegar.
