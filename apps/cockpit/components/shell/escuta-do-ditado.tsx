'use client';

import { useEffect, useRef, useState } from 'react';
import type { usaVozDoComposer } from './usa-voz-do-composer';

type Props = Pick<ReturnType<typeof usaVozDoComposer>, 'descartarAudio' | 'transcreverDeNovo'> & {
  audio: Blob;
};

const acao = 'ck-veil min-h-[var(--ck-touch-min)] min-w-[var(--ck-touch-min)] rounded-md px-1 text-sm';

export function EscutaDoDitado({ audio, transcreverDeNovo, descartarAudio }: Props) {
  const ref = useRef<HTMLAudioElement>(null);
  const [tocando, setTocando] = useState(false);
  const [falhou, setFalhou] = useState(false);
  useEffect(() => {
    const player = ref.current;
    if (!player) return;
    const url = URL.createObjectURL(audio);
    player.src = url;
    setTocando(false);
    setFalhou(false);
    return () => {
      player.pause();
      player.removeAttribute('src');
      player.load();
      URL.revokeObjectURL(url);
    };
  }, [audio]);

  function ouvir() {
    const player = ref.current;
    if (!player) return;
    if (!player.paused) return player.pause();
    setFalhou(false);
    const src = player.src;
    void player.play().catch(() => {
      if (player.src === src) setFalhou(true);
    });
  }

  return (
    <div className="flex flex-wrap items-center gap-x-2" style={{ color: 'var(--ck-text-secondary)' }}>
      <audio ref={ref} preload="none" onPlaying={() => setTocando(true)} onPause={() => setTocando(false)}
        onEnded={() => setTocando(false)} />
      <button className={acao} type="button" onClick={ouvir}>{tocando ? 'Pausar' : 'Ouvir'}</button>
      {transcreverDeNovo ? (
        <button className={acao} type="button" onClick={transcreverDeNovo}>Transcrever de novo</button>
      ) : null}
      <button className={acao} type="button" onClick={descartarAudio}>Descartar áudio</button>
      {falhou ? <span role="status" className="text-xs">Não consegui reproduzir o áudio.</span> : null}
    </div>
  );
}
