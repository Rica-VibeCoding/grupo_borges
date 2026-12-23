# Armadilhas do chat — medidas nos pacotes de 12/12/2026

- **`anchorTo: 'end'` do virtual-core não age só na inserção no topo.** Ligado direto, ele ativa o `wasAtEnd` do `resizeItem`: com o feed colado no fim, toda mudança de altura escreve `scrollTop` na hora, e a mola de `use-seguir-o-fim.ts` vê distância zero e não faz nada (o texto sobe aos saltos). O `paddingBottom` do composer não entra na conta, então "colado" é verdade o tempo todo.
- **Sem `anchorTo`, a inserção no topo pisca.** O ajuste antecipado do `setOptions` é o que põe a âncora na janela no próprio render; sem ele, com `useFlushSync: false`, o navegador pinta um quadro em branco. Solução no ar: `'end'` só no render em que entra histórico no topo, volta a `'start'` no layout effect (`chave.ts`/`feed.tsx`).
- **Bolha provisória no array de mensagens mata o incremental.** O `samePrefix` compara a última referência; objeto recriado ou mudando de posição dá `boundary = 0` e a conversa inteira é reclassificada a cada lote. As prévias ficam FORA do classificador.
- **`limit` na chave do cache = duas conexões.** Chat e voz pediam limites diferentes e abriam dois SSE do mesmo agente. A profundidade extra vem por `before_id`, nunca por outro stream.
- **`replay-start` sem `rewind_id` zera o chat na reconexão.** Depois de `conversa-trocada` a API tem que mandar `rewind_id` igual à abertura; senão o controller guarda 0 e a primeira reconexão por `since_id` parece rebobinar perdido.
- **A API do cockpit na VPS é a 8002, não a 8000** (a 8000 é do Coolify e responde `/health` com 404 em JSON, o que engana um `curl -sf`). Conferir a porta pelo `ExecStart` da unit.
- **`publicar-cockpit.sh` não reinicia a API.** E o `ars-build.sh` do Arsenal também não.
- **Classificador da frota existe em dois lugares** (Python na API, TS no cliente para o formato completo). Mexeu num, roda a fixture de paridade.
- **Teste de custo por contagem, não por cronômetro**: espionar `Set`/contar itens reprocessados dá vermelho determinístico (órfãs: 12,5 milhões → 0; eco: 5.225 → 10).

## Velocidade de navegação (23/12/2026, medido em iPhone emulado, 4G simulado)

- **`loading.tsx` atrasa rede boa.** Com o esqueleto na tela, o React segura o conteúdo por 300 ms (`FALLBACK_THROTTLE`): Abertos foi de 90 para 358 ms. Retorno de toque é o `RetornoDoToque` dentro do `<Link>`.
- **Agentes e "← Início" usam `prefetch` completo** (vale 5 min; publicação nova descarta). Dado que envelhece se corrige no cliente: hora pelo `health.server_now`, números pela frota viva. Voltar a um agente: 263 → 65 ms; Início: 220 → 28 ms. `router.refresh()` joga tudo fora: não pôr no caminho do toque.
- **Link que só muda `?painel=`/`?nav=` leva `prefetch={false}`:** eram ~10 pedidos RSC inúteis por troca de agente.
- **Medir pré-carga exige a aba desenhando.** Aba em segundo plano não dispara `IntersectionObserver` e nada pré-carrega. Usar `Page.bringToFront` + `Emulation.setFocusEmulationEnabled` e conferir `requestAnimationFrame`. Comparar versões pelo mesmo caminho (HTTP/1.1 por túnel perde do HTTP/2), alternando quem começa, porque a API tem caches de 15 s.
- **Ícone `apple-touch-icon` vai embutido em cada página:** manter abaixo de 8 KB.
- **Testar recarga de MCP, Nova e Retomar de verdade:** API isolada em outra porta com `GB_AGENTS_YAML` só com o Canário da VPS, `GB_DB_PATH` temporário, `GB_DEV_BYPASS_AUTH=true` e os sweepers desligados. `/mcp reconnect all` só mexe em servidor fora do ar; o saudável não gera linha no log.
