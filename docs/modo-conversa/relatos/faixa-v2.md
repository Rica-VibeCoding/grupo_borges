# Faixa do composer v2 — relato da prévia

Prévia: `docs/modo-conversa/previas/faixa-v2.html`. É um arquivo só, abre sem rede, e o celular está a 390 px.
Não mexi em nenhum código de produção.

## O que tem nela
- Quatro pílulas numa linha (358 px úteis), sem rolagem, com alvo de toque de 44 px: lateral · compact · encerrar · + nova.
- **A**: pílula tingida, ou seja, fundo e fio no matiz da função, com texto branco. Colunas iguais de 84 px e rótulo minúsculo.
- **B**: a pílula cinza de hoje, com só a palavra colorida. A Nova é a única pílula clara, como era na gaveta. Rótulo com inicial maiúscula.
- Nas duas, a Lateral ligada usa o mesmo azul que a caixa já veste, mais o ponto.

## Decisões
- Matiz por função: Lateral azul (265, o que ela já tem), compact argila (60, o da conta Claude), encerrar violeta (305) e Nova verde (150).
  Âmbar e coral ficaram de fora, porque já significam "espera você" e "falhou".
- Ordem: a Lateral fica na ponta esquerda, por ser de outra natureza. Os comandos seguem a escada de custo, e a Nova, que faz `/clear`, fica na ponta direita.
- Contraste medido com o script da §3:
  - texto ≥ 8:1 em todas as pílulas;
  - fio da pílula em A ≥ 3,1:1 sobre o canvas;
  - texto escuro sobre a Nova clara em B: 17,6:1.
- Fonte: pilha Geist → system-ui. Não embuti a Geist, então o print pode variar uns pixels.

## Pendências
- A cor nova (`--fx-*`) é proposta. Se for aprovada, entra na §A do `globals.css` e na §2/§8 da estética, que hoje dizem "acromático onde não há significado".
- Na A, "lateral" desligada e ligada são os dois azuis. Quem separa os estados é o ponto e a luz.
- O estado "Interromper e abrir" da Nova não cabe em 84 px. Na faixa, ele viraria "Interromper", com a frase inteira no nome acessível.


---

# Rodada 2 — a A no código (06/12)

Não rodei tsc, testes, build nem publicação. Isso fica com quem pediu, na VPS.

## Arquivos tocados
- `apps/cockpit/app/globals.css`: os tokens `--ck-fx-<função>-fundo` e `-fio` na §A. O nome ganhou o prefixo `ck` por causa da regra "componente só usa `var(--ck-*)`".
- `apps/cockpit/components/shell/faixa-do-composer.module.css`
- `apps/cockpit/components/shell/bloco-de-comandos.tsx`
- `apps/cockpit/components/shell/nova-da-faixa.tsx` (novo)
- `apps/cockpit/components/shell/comandos-do-painel.ts`
- `apps/cockpit/components/shell/composer.tsx` (só comentário)
- `apps/cockpit/components/gaveta/porta-e-nova.tsx`: agora exporta `PortaDasConversas`.
- `apps/cockpit/components/gaveta/gaveta-nova.tsx`
- Só comentário, em `apps/cockpit/components/`:
  - `gaveta/cartao-em-uso.tsx`
  - `gaveta/conversas.ts`
  - `gaveta/usa-troca-direta.ts`
  - `shell/superficie-otimista.tsx`
- Testes, em `apps/cockpit/components/`:
  - `shell/comandos-do-painel.test.ts`: rótulos sem barra e em minúsculo.
  - `shell/faixa-do-composer.test.ts` (novo): quatro itens na ordem, nenhum com "/", e a Nova com nome acessível que contém o rótulo.
  - `gaveta/troca-rodada7.test.ts`: só o título.
- `docs/cockpit-v2-estetica.md`: nota nas §1, §2 e §8.
- `docs/modo-conversa/previas/faixa-v2.html`: o matiz da Nova.

## O que mudou
- A faixa tem quatro colunas iguais, nesta ordem: lateral · compact · encerrar · + nova. Saiu o `overflow-x`.
- O comando literal continua indo ao terminal, mas o rótulo agora não tem a barra, e as fases também ficaram em minúsculo.
- A Nova aparece quando o motor não está sendo aplicado. Com o agente fora do ar, o composer já esconde a faixa inteira.
- Quando a Nova é tocada, ela enche por dentro. Com o agente ocupado, o rótulo vira "interromper" e o nome acessível traz a frase inteira. A falha aparece no mesmo aviso dos comandos, com um × para dispensar.
- Na gaveta, a porta Conversas ficou sozinha na fileira.

## O que o `ui:revisor-ui` achou, já corrigido
- 🔴 **Foco invisível sobre a pílula tingida**: a borda branca a 28% dava 1,0:1. Agora a borda vai para `--ck-text-secondary`, e isso vale também com a lateral ligada.
- 🔴 **"interromper" era cortado**: o recuo da pílula caiu para 4 px e o texto agora tem ~73 px, contra os ~72 px da palavra. Abaixo de 360 px de largura, a faixa vira 2×2.
- 🟡 **A Nova usava o verde de "concluído"** (matiz 150). Passou para verde-água, matiz 175: o fio fica em 3,3:1 e o texto em 12,4:1.

## Pendências
- "interromper" cabe com folga de ~1 px a 390 px. Vale conferir no iPhone depois de publicar.
- A Nova agora decide pelo status da frota. A gaveta decidia pelo `painel.vida.processo`, que não existe no composer.

FIM-DA-FAIXA
