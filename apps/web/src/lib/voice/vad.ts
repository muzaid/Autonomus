// Minimal energy-based voice activity detection for the server speech path.

export function rms(samples: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / (samples.length || 1));
}

export type VadOptions = { threshold?: number; silenceMs?: number; onSpeechStart?: () => void; onSpeechEnd?: () => void; onLevel?: (level: number) => void };

/** Tracks speech/silence from a mic stream; calls onSpeechEnd after `silenceMs` of quiet following speech. */
export function startVad(stream: MediaStream, opts: VadOptions = {}): () => void {
  const { threshold = 0.02, silenceMs = 900 } = opts;
  const ctx = new AudioContext();
  const src = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  src.connect(analyser);
  const buf = new Float32Array(analyser.fftSize);
  let speaking = false;
  let quietSince = 0;
  let raf = 0;
  const tick = (t: number) => {
    analyser.getFloatTimeDomainData(buf);
    const level = rms(buf);
    opts.onLevel?.(level);
    if (level > threshold) {
      quietSince = 0;
      if (!speaking) {
        speaking = true;
        opts.onSpeechStart?.();
      }
    } else if (speaking) {
      quietSince ||= t;
      if (t - quietSince > silenceMs) {
        speaking = false;
        opts.onSpeechEnd?.();
      }
    }
    raf = requestAnimationFrame(tick);
  };
  raf = requestAnimationFrame(tick);
  return () => {
    cancelAnimationFrame(raf);
    src.disconnect();
    void ctx.close();
  };
}
