// O `/encerrar` chega ao agente expandido pela API (`apps/api/services/encerrar.py`)
// e volta no feed como fala do Rica: o ritual inteiro. Este é o teste que o reconhece.
const ABERTURA_DO_RITUAL = 'Execute o ritual de encerramento de ';

export function ehRitualDeEncerrar(texto: string): boolean {
  return texto.trimStart().startsWith(ABERTURA_DO_RITUAL);
}
