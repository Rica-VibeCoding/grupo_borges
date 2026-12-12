import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  diagnosticaMicrofone, diagnosticaTranscricao, impedimentoDeContexto,
  mesclaTranscricao, origemDepoisDaEdicao,
} from './voz.ts';

describe('transcrição vira rascunho', () => {
  it('preenche o campo vazio sem marcador visível', () => {
    assert.equal(mesclaTranscricao('', 'texto para revisar'), 'texto para revisar');
  });

  it('não apaga o que foi digitado enquanto o servidor transcrevia', () => {
    assert.equal(
      mesclaTranscricao('começo já escrito', 'continuação falada'),
      'começo já escrito\ncontinuação falada',
    );
  });

  it('mantém origem de voz durante revisão parcial', () => {
    assert.equal(origemDepoisDaEdicao('stt', 'texto revisado', false), 'stt');
  });

  it('substituir o campo inteiro transforma o novo texto em digitado', () => {
    assert.equal(origemDepoisDaEdicao('stt', '/clear', true), 'text');
    assert.equal(origemDepoisDaEdicao('stt', '', false), 'text');
  });
});

describe('microfone indisponível — nunca um botão que não responde', () => {
  it('toda saída é acionável, nunca só o diagnóstico', () => {
    for (const nome of ['NotAllowedError', 'NotFoundError', 'NotReadableError', 'AbortError', '?']) {
      const d = diagnosticaMicrofone({ name: nome });
      assert.ok(d.resumo.length > 0, nome);
      assert.ok(d.saida.length > 0, nome);
    }
  });

  it('permissão negada ensina ONDE mexer no iPhone', () => {
    const d = diagnosticaMicrofone({ name: 'NotAllowedError' });
    assert.match(d.saida, /Ajustes|Site/);
    assert.equal(d.definitivo, true, 'insistir no mesmo lugar não resolve');
  });

  it('máquina sem microfone marca `semAparelho` — a tela retira o botão, não escreve aviso', () => {
    assert.equal(diagnosticaMicrofone({ name: 'NotFoundError' }).semAparelho, true);
  });

  it('exigência impossível NÃO é aparelho ausente — a nossa é `{ audio: true }`', () => {
    // Agrupado com `NotFoundError` até 21/08. Com o novo significado do flag,
    // o agrupamento faria um microfone PRESENTE sumir da tela.
    const d = diagnosticaMicrofone({ name: 'OverconstrainedError' });
    assert.notEqual(d.semAparelho, true);
    assert.ok(d.saida.length > 0);
  });

  it('microfone ocupado é temporário: vale tentar de novo', () => {
    assert.equal(diagnosticaMicrofone({ name: 'NotReadableError' }).definitivo, false);
  });

  it('contexto inseguro nomeia a causa REAL — abrir pelo IP em vez do .ts.net', () => {
    const d = impedimentoDeContexto();
    assert.match(d.saida, /ts\.net/);
    assert.match(d.saida, /IP|100\.x/);
  });

  it('STT que falha no servidor também sai com o que fazer, nunca só o problema', () => {
    for (const detalhe of ['stt_empty', 'stt_timeout', 'stt_failed', 'stt_script_not_found', '422', 'ruído']) {
      const d = diagnosticaTranscricao(new Error(`postAgentTranscription 502: {"detail":"${detalhe}"}`));
      assert.ok(d.resumo.length > 0, detalhe);
      assert.ok(d.saida.length > 0, detalhe);
    }
  });

  it('áudio mudo ensina o gesto certo — o começo da fala é o que se perde', () => {
    const d = diagnosticaTranscricao(new Error('postAgentTranscription 502: {"detail":"stt_empty"}'));
    assert.match(d.saida, /segure|espere/i);
    assert.equal(d.definitivo, false, 'falar de novo resolve');
  });

  it('script de STT ausente é infra: não manda o Rica tentar de novo em vão', () => {
    const d = diagnosticaTranscricao(new Error('stt_script_not_found: /x/stt.sh'));
    assert.equal(d.definitivo, true);
    assert.match(d.saida, /texto/);
  });

  it('falha de rede na transcrição não sugere conferir o chat', () => {
    const d = diagnosticaTranscricao(new Error('Failed to fetch'));
    assert.match(d.resumo, /transcrição/i);
    assert.match(d.saida, /áudio.*guardado.*nada foi enviado ao agente/i);
    assert.doesNotMatch(d.saida, /chat|duplicar/i);
  });

  it('erro sem `name` não quebra o diagnóstico', () => {
    assert.ok(diagnosticaMicrofone(undefined).saida.length > 0);
    assert.ok(diagnosticaMicrofone('deu ruim').saida.length > 0);
  });
});
