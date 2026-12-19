// Splits a streaming reply into speakable sentences so speech can start before the reply finishes.

const BOUNDARY = /([.!?…]+["')\]]?)(\s+|$)|\n{2,}/g;

export class SentenceChunker {
  private buf = "";
  constructor(private readonly minChars = 24) {}

  /** Add streamed text; returns any complete sentences ready to speak. */
  push(delta: string): string[] {
    this.buf += delta;
    const out: string[] = [];
    let last = 0;
    BOUNDARY.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = BOUNDARY.exec(this.buf))) {
      const end = m.index + m[0].length;
      if (m[2] === "" && end === this.buf.length) break; // boundary at buffer end may be mid-number ("3.") — wait
      const piece = this.buf.slice(last, end).trim();
      if (piece.length >= this.minChars || /\n{2,}/.test(m[0])) {
        out.push(piece);
        last = end;
      }
    }
    this.buf = this.buf.slice(last);
    return out.map(clean).filter(Boolean);
  }

  /** Return whatever is left (call when the stream ends). */
  flush(): string[] {
    const rest = clean(this.buf);
    this.buf = "";
    return rest ? [rest] : [];
  }
}

/** Remove Markdown syntax that sounds wrong when read aloud. */
export function clean(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, " (code omitted) ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/[*_~]{1,3}([^*_~]+)[*_~]{1,3}/g, "$1")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}
