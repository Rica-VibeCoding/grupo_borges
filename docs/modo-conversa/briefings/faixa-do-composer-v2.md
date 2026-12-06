# Faixa do composer v2 — PRÉVIA para o Rica aprovar (cadeira `tela`)

Antes de tudo: carregue a skill `frontend-design` e leia `docs/cockpit-v2-estetica.md`. A pasta é sshfs da VPS: só edite,
sem git, build, npm nem dev server.

## Hoje
A faixa acima da caixa do composer (`apps/cockpit/components/shell/bloco-de-comandos.tsx` + `faixa-do-composer.module.css`,
montada em `composer.tsx:571`): três pílulas cinza iguais — `/compact`, `/encerrar`, `Conversa lateral`
(rótulos em `comandos-do-painel.ts`). A Nova conversa mora na gaveta (`components/gaveta/porta-e-nova.tsx`,
`PilulaDaNova` + `usaTrocaDireta`).

## Pedido do Rica (áudio, 06/12)
1. Tirar a barra: os rótulos perdem o "/" (`compact`, `encerrar` viram palavras).
2. Uma corzinha em cada componente (tinta discreta por função, dentro da paleta `--ck-*`; a Conversa lateral já tem o
   azul `--ck-lateral-*` quando ligada — mantenha coerente).
3. A Nova conversa desce da gaveta para esta faixa, em cima do composer.
4. Sem rolagem horizontal: as 4 pílulas cabem numa linha em iPhone (390 px de largura útil ~358). Comprima o texto se
   precisar (ex.: "Lateral", "Nova"), mantendo alvo de toque 44 px.

## Entrega desta rodada: SÓ A PRÉVIA, sem tocar nos componentes reais
- `docs/modo-conversa/previas/faixa-v2.html` autocontido (tokens copiados de `apps/cockpit/app/globals.css` ou de onde
  morarem), fundo e caixa do composer como na foto atual, a 390 px. Duas variações lado a lado (A e B), cada uma em
  estado normal e com a Lateral ligada.
- Abaixo de cada variação, uma linha dizendo a escolha (cor, rótulo).
- Nada de código de produção nesta rodada.

## Fecha quando
O HTML existe e abre sem rede. Relato curto em `docs/modo-conversa/relatos/faixa-v2.md` e a última linha sozinha:
`FIM-DA-PREVIA`.

---
# Rodada 2 — o Rica escolheu a **A** (06/12). Agora no código de produção.
- Implementar a A como está na prévia: tokens `--fx-*` entram em `apps/cockpit/app/globals.css` (§A) e a nota de cor
  na estética (§2/§8); pílulas tingidas, rótulo minúsculo, 4 colunas iguais, ordem lateral · compact · encerrar · + nova.
- A Nova sai da gaveta (`porta-e-nova.tsx`: a porta "Conversas" fica sozinha na fileira) e entra na faixa
  (`bloco-de-comandos.tsx`) com o MESMO comportamento: `usaTrocaDireta`, enchimento, aviso de falha, só aparece com o
  agente de pé e sem motor aplicando (hoje `comNova={v.dePe && !v.aplicandoMotor}`). Ocupado: rótulo "interromper",
  nome acessível com a frase inteira. Ao aceitar, nada de gaveta para fechar.
- Sem rolagem horizontal: tirar `overflow-x: auto` se não for mais preciso.
- Ajuste os testes que citam a Nova na gaveta (`troca-rodada7.test.ts`, `acoes-de-conversa.test.ts` etc.) e crie um
  teste para a faixa com 4 itens e sem "/" no rótulo.
- Passe o diff pelo subagente `ui:revisor-ui` antes de fechar.
- Continua: só editar (sshfs). Eu rodo tsc, testes, build e publicação na VPS.
Fecha quando: relato nova seção em `relatos/faixa-v2.md` com lista de arquivos tocados, e a última linha sozinha:
`FIM-DA-FAIXA`.
