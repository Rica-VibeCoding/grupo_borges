import { respostaTemFronteira, type OrigemEnvio, type RespostaComFronteira } from './leitura-do-envio.ts';

export async function postarTexto(
  slug: string,
  texto: string,
  origem: OrigemEnvio,
  idempotencyKey: string,
): Promise<RespostaComFronteira> {
  const { postAgentInput } = await import('./acoes-no-agente.ts');
  const resposta = await postAgentInput(slug, texto, { origin: origem, idempotencyKey });
  if (!respostaTemFronteira(resposta)) {
    throw new Error('Resposta de envio sem event_boundary_id válido');
  }
  return resposta;
}
