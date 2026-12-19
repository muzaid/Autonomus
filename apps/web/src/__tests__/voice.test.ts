import { describe, expect, it, vi } from "vitest";
import { SentenceChunker, clean } from "@/lib/voice/chunker";
import { next } from "@/lib/voice/machine";
import { SpeechQueue, type SpeechOutput } from "@/lib/voice/speech";
import { rms } from "@/lib/voice/vad";

describe("sentence chunker (streaming TTS)", () => {
  it("emits whole sentences as they complete and keeps the remainder", () => {
    const c = new SentenceChunker(10);
    expect(c.push("Hello there, this is ")).toEqual([]);
    expect(c.push("the first sentence. And here is")).toEqual(["Hello there, this is the first sentence."]);
    expect(c.push(" the second one! Tail")).toEqual(["And here is the second one!"]);
    expect(c.flush()).toEqual(["Tail"]);
  });

  it("does not split decimals or merge-too-short fragments early", () => {
    const c = new SentenceChunker(20);
    expect(c.push("It costs 3.")).toEqual([]);
    // "3." at the end of a chunk could be a decimal, so nothing is spoken until more text arrives.
    expect(c.push("5 dollars. OK. That is all for today.")).toEqual(["It costs 3.5 dollars."]);
    // "OK." alone is too short, so it is merged with the next sentence; the final one waits for flush.
    expect(c.flush()).toEqual(["OK. That is all for today."]);
  });

  it("strips markdown that sounds wrong aloud", () => {
    expect(clean("## Plan\n- **Buy** [milk](http://x)\n```js\ncode()\n```")).toBe("Plan Buy milk (code omitted)");
  });
});

describe("voice state machine", () => {
  it("allows the spec transitions and ignores invalid ones", () => {
    expect(next("idle", "listening")).toBe("listening");
    expect(next("listening", "thinking")).toBe("thinking");
    expect(next("thinking", "speaking")).toBe("speaking");
    expect(next("speaking", "listening")).toBe("listening"); // barge-in
    expect(next("muted", "speaking")).toBe("muted"); // muted never jumps to speaking
    expect(next("ended", "listening")).toBe("ended");
    expect(next("error", "thinking")).toBe("thinking"); // a typed turn recovers from a mic error
  });
});

describe("speech queue", () => {
  function fakeOut() {
    const spoken: string[] = [];
    let release: (() => void) | null = null;
    const out: SpeechOutput = {
      name: "browser",
      speak: (t) => new Promise<void>((r) => { spoken.push(t); release = r; }),
      cancel: vi.fn(() => release?.()),
      voices: async () => [],
      setVoice: () => undefined,
    };
    return { out, spoken, finish: () => release?.() };
  }

  it("speaks in order and reports idle when done", async () => {
    const f = fakeOut();
    const hooks = { onStart: vi.fn(), onIdle: vi.fn(), onError: vi.fn() };
    const q = new SpeechQueue(f.out, hooks);
    q.enqueue(["One.", "Two."]);
    await Promise.resolve();
    expect(f.spoken).toEqual(["One."]);
    f.finish();
    await new Promise((r) => setTimeout(r, 0));
    expect(f.spoken).toEqual(["One.", "Two."]);
    f.finish();
    await new Promise((r) => setTimeout(r, 0));
    expect(hooks.onIdle).toHaveBeenCalledTimes(1);
    expect(q.busy).toBe(false);
  });

  it("cancel (barge-in) stops speech and drops the queue without reporting idle", async () => {
    const f = fakeOut();
    const hooks = { onStart: vi.fn(), onIdle: vi.fn(), onError: vi.fn() };
    const q = new SpeechQueue(f.out, hooks);
    q.enqueue(["One.", "Two.", "Three."]);
    await Promise.resolve();
    q.cancel();
    await new Promise((r) => setTimeout(r, 0));
    expect(f.out.cancel).toHaveBeenCalled();
    expect(f.spoken).toEqual(["One."]);
    expect(hooks.onIdle).not.toHaveBeenCalled();
  });
});

describe("voice activity detection", () => {
  it("measures signal energy", () => {
    expect(rms(new Float32Array(256))).toBe(0);
    expect(rms(new Float32Array(256).fill(0.5))).toBeCloseTo(0.5);
  });
});
