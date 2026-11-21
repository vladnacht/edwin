/**
 * The lip cues of the voice played on the Mac's speakers (sent by jarvis/voice/lips.py), placed on this page's
 * clock. For every 20 ms of voice: how loud and how hissing it is; for the sentences ElevenLabs aligned, which
 * letters are said when, turned here into mouth shapes. Times come as the server's clock plus the server's « now »:
 * only their difference is used, so this page's own clock never matters.
 */

export const CUE_FPS = 50;
const FRAME_MS = 1000 / CUE_FPS;
const LEAD_MS = 30;  // lips take their shape a little before the sound comes out
const HANG_MS = 350;  // a short silence between two sentences is still the same speech

/** How the mouth is held: jaw opening, lips rounded, lips spread, lips pressed together, lower lip under the teeth. */
export interface Mouth { open: number; round: number; wide: number; press: number; tuck: number }

const M = (open: number, round = 0, wide = 0, press = 0, tuck = 0): Mouth => ({ open, round, wide, press, tuck });
const SHAPES = {
  A: M(0.9, 0, 0.15), E: M(0.55, 0, 0.45), I: M(0.3, 0, 0.85), O: M(0.6, 0.65), U: M(0.25, 1), EU: M(0.4, 0.7),
  SCHWA: M(0.35, 0.35), MBP: M(0, 0, 0, 1), FV: M(0.12, 0, 0, 0, 1), CH: M(0.25, 0.6, 0.1), S: M(0.15, 0, 0.45),
  TD: M(0.3, 0, 0.2), KG: M(0.45, 0, 0.1), R: M(0.4), REST: M(0),
};
type Shape = keyof typeof SHAPES;

const VOWEL = /[aàâeéèêëiîïoôuùûüyœ]/;
const END = /[\s.,;:!?…»«"'’)-]/;

/** French spelling to mouth shapes: [first char, char count, shape(s)]. Silent letters give no shape. */
function shapes(text: string): [number, number, Shape[]][] {
  const s = text.toLowerCase(), out: [number, number, Shape[]][] = [];
  const at = (i: number) => s[i] ?? " ";
  const nasal = (i: number) => (at(i) === "n" || at(i) === "m") && !VOWEL.test(at(i + 1)) && at(i + 1) !== at(i);
  for (let i = 0; i < s.length;) {
    const c = s[i], two = s.slice(i, i + 2), three = s.slice(i, i + 3);
    const take = (n: number, ...sh: Shape[]) => { out.push([i, n, sh]); i += n; };
    if (three === "eau") take(3, "O");
    else if (three === "oin" && nasal(i + 2)) take(3, "U", "E");
    else if ((three === "ain" || three === "ein") && nasal(i + 2)) take(3, "E");
    else if (three === "oeu") take(3, "EU");
    else if (two === "œu") take(2, "EU");
    else if (two === "au") take(2, "O");
    else if (two === "ou" || two === "où" || two === "oû") take(2, "U");
    else if (two === "oi" || two === "oy") take(2, "U", "A");
    else if (two === "ai" || two === "ei" || two === "ay") take(2, "E");
    else if (two === "eu") take(2, "EU");
    else if ((c === "o") && nasal(i + 1)) take(2, "O");
    else if ((c === "a" || c === "e") && nasal(i + 1)) take(2, "A");
    else if ((c === "i" || c === "u" || c === "y") && nasal(i + 1)) take(2, "E");
    else if (two === "ch") take(2, "CH");
    else if (two === "ph") take(2, "FV");
    else if (two === "qu") take(2, "KG");
    else if (two === "gn" || two === "th") take(2, "TD");
    else if ("aàâ".includes(c)) take(1, "A");
    else if ("éèêë".includes(c)) take(1, "E");
    else if (c === "e") take(1, ...(END.test(at(i + 1)) || (at(i + 1) === "s" && END.test(at(i + 2))) ? [] : ["SCHWA" as Shape]));
    else if ("iîïy".includes(c)) take(1, "I");
    else if ("oô".includes(c)) take(1, "O");
    else if ("uùûü".includes(c)) take(1, "U");
    else if ("mbp".includes(c)) take(1, ...(c === "p" && END.test(at(i + 1)) ? [] : ["MBP" as Shape]));
    else if (c === "f" || c === "v") take(1, "FV");
    else if ("szxç".includes(c)) take(1, ...(c !== "ç" && END.test(at(i + 1)) ? [] : ["S" as Shape]));
    else if (c === "c") take(1, "eiyéèê".includes(at(i + 1)) ? "S" : "KG");
    else if (c === "g") take(1, "eiyéèê".includes(at(i + 1)) ? "CH" : "KG");
    else if (c === "j") take(1, "CH");
    else if (c === "t" || c === "d") take(1, ...(END.test(at(i + 1)) ? [] : ["TD" as Shape]));
    else if (c === "n" || c === "l") take(1, "TD");
    else if (c === "k" || c === "q") take(1, "KG");
    else if (c === "r") take(1, "R");
    else if (c === "w") take(1, "U");
    else if (/[.,;:!?…]/.test(c)) take(1, "REST");
    else take(1);  // h, spaces, quotes, digits: no shape of their own
  }
  return out;
}

interface Mark { a: number; b: number; m: Mouth }  // from frame a to frame b

/** The mouth shapes of aligned letters: `times` holds a start and an end frame per character. */
export function visemes(text: string, times: number[]): Mark[] {
  const marks: Mark[] = [];
  for (const [i, n, sh] of shapes(text)) {
    const a = times[2 * i], b = times[2 * (i + n - 1) + 1];
    if (a == null || b == null || !sh.length) continue;
    const step = (b - a) / sh.length;
    sh.forEach((name, k) => marks.push({ a: a + k * step, b: a + (k + 1) * step, m: SHAPES[name] }));
  }
  return marks;
}

export interface Cue {
  stream: number; now: number;
  f0?: number; at?: number; env?: number[]; hiss?: number[]; marks?: [string, number[]][]; stop?: number;
}

/** What the voice looks like at one instant. */
export interface Sample { env: number; hiss: number; mouth: Mouth | null }

/** The cues of the voice being played, newest stream only. */
export class VoiceTrack {
  stream = -1;
  used = false;  // cues have come at least once: the worker sends them, the level is only a fallback
  private env: number[] = [];
  private hiss: number[] = [];
  private anchors: { f: number; t: number }[] = [];  // frame f is heard at page time t (ms)
  private marks: Mark[] = [];
  private cut = Infinity;

  add(cue: Cue, received = performance.now()): void {
    const page = (epoch: number) => received + (epoch - cue.now) * 1000;
    // a new voice; or one numbered like the last, its frames starting over (the worker was restarted)
    if (cue.stream !== this.stream || (cue.f0 === 0 && cue.env && this.env.length)) this.reset(cue.stream);
    this.used = true;
    if (cue.stop != null) { this.stop(page(cue.stop)); return; }
    if (cue.f0 == null || cue.at == null) return;
    const f0 = cue.f0;
    this.anchors = this.anchors.filter((a) => a.f < f0);  // a later anchor replaces what was foreseen after it
    this.anchors.push({ f: f0, t: page(cue.at) });
    cue.env?.forEach((v, k) => { this.env[f0 + k] = v / 99; });
    cue.hiss?.forEach((v, k) => { this.hiss[f0 + k] = v / 99; });
    for (const [text, times] of cue.marks ?? []) this.marks.push(...visemes(text, times));
    if (cue.marks) this.marks.sort((p, q) => p.a - q.a);
  }

  /** The voice was cut at page time t. */
  stop(t = performance.now()): void { this.cut = Math.min(this.cut, t); }

  private reset(stream: number): void {
    this.stream = stream;
    this.env = []; this.hiss = []; this.anchors = []; this.marks = []; this.cut = Infinity;
  }

  private time(f: number): number {
    let best = this.anchors[0];
    for (const a of this.anchors) if (a.f <= f) best = a;
    return best ? best.t + (f - best.f) * FRAME_MS : NaN;
  }

  private frame(t: number): number {
    let best: { f: number; t: number } | undefined;
    for (const a of this.anchors) if (a.t <= t) best = a;
    return best ? best.f + (t - best.t) / FRAME_MS : -1;
  }

  /** Page time of the first and after the last frame (NaN without cues). */
  start(): number { return this.time(0); }
  end(): number { return Math.min(this.cut, this.time(this.env.length)); }

  /** Whether he is speaking at page time t (a short pause between sentences included). */
  speaking(t = performance.now()): boolean {
    return this.env.length > 0 && t >= this.start() - LEAD_MS && t < this.end() + HANG_MS;
  }

  /** The voice at page time t, or null when nothing is heard. */
  sample(t: number): Sample | null {
    if (t >= this.cut) return null;
    const f = this.frame(t + LEAD_MS);
    if (f < 0 || f >= this.env.length) return null;
    const k = Math.floor(f), w = f - k;
    const at = (list: number[], i: number) => list[i] ?? 0;
    const env = at(this.env, k) * (1 - w) + at(this.env, k + 1) * w;
    const hiss = at(this.hiss, k) * (1 - w) + at(this.hiss, k + 1) * w;
    return { env, hiss, mouth: this.mouth(f) };
  }

  /** The shape of the letter being said, eased into the next one over its last 40 ms. */
  private mouth(f: number): Mouth | null {
    const marks = this.marks;
    if (!marks.length) return null;
    let lo = 0, hi = marks.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (marks[mid].a <= f) lo = mid; else hi = mid - 1; }
    const cur = marks[lo];
    if (cur.a > f || f > cur.b + 3) return null;  // no letter here (this sentence came without its letters)
    const next = marks[lo + 1];
    if (!next || next.a - f > 2) return cur.m;
    const w = Math.max(0, Math.min(1, 1 - (next.a - f) / 2));
    const mix = (key: keyof Mouth) => cur.m[key] * (1 - w) + next.m[key] * w;
    return { open: mix("open"), round: mix("round"), wide: mix("wide"), press: mix("press"), tuck: mix("tuck") };
  }
}
