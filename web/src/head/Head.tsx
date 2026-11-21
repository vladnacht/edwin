import { useEffect, useRef } from "react";
import type { Status } from "../api";
import type { Motion } from "../prefs";
import type { Mouth, VoiceTrack } from "../voice";
import bust from "./bust.json";

/**
 * The assistant's face: a wireframe bust drawn on a 2D canvas, no 3D library.
 * The mesh (bust.json) is a reduced ICT FaceKit head. Awake, he lives: he breathes, blinks, moves his eyes and his
 * head, looks at the pointer and answers a click; each state of the assistant has its own bearing; his lips follow
 * the cues of the voice played on the Mac (voice.ts), or the voice level when there are none. Asleep, stopped, in
 * « image fixe » mode or when the system asks for reduced motion, he is one still picture. Nothing is drawn while
 * the tab is hidden, and the picture rate has a ceiling per moment (see FPS).
 */

interface Face { v: number[]; k: number; tag: number; fade: number }
interface Shape { id: Uint16Array; off: Float32Array }
interface Eye { ids: Uint16Array; px: number; py: number; pz: number }
interface Mesh {
  V: Float32Array; F: Face[]; n: number; jaw: Shape; blinkL: Shape; blinkR: Shape;
  head: Float32Array;  // how much each vertex turns with the head: 1 on the head, 0 down on the shoulders
  chest: Float32Array;  // how much each vertex rises with a breath
  eyes: Eye[];
  lips: { ids: Uint16Array; w: Float32Array; dx: Float32Array; dy: Float32Array; low: Float32Array };
}

function bytes(b64: string): Uint8Array {
  const raw = atob(b64), out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

// kinds of faces, and the regions that can light up
const TEETH = 1, TONGUE = 2, EYEBALL = 3, IRIS = 4, SHOULDERS = 5, MOUTH = 6, SOCKET = 7;
const LIPS = 1, CROWN = 2, EARS = 3;
const SHOULDER_FADE = [0.85, 0.6, 0.38, 0.18];
const clamp = (x: number, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, x));
const smooth = (a: number, b: number, x: number) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };

let cache: Mesh | null = null;
function mesh(): Mesh {
  if (cache) return cache;
  const vb = bytes(bust.verts), fb = bytes(bust.faces), dv = new DataView(vb.buffer), n = vb.length / 6;
  const V = new Float32Array(n * 3), F: Face[] = [];
  for (let i = 0; i < n * 3; i++) V[i] = dv.getInt16(i * 2, true) / 100;
  for (let o = 0; o < fb.length; o += 7) {
    const a = fb[o] | ((fb[o + 1] & 15) << 8), b = (fb[o + 1] >> 4) | (fb[o + 2] << 4);
    const c = fb[o + 3] | ((fb[o + 4] & 15) << 8), d = (fb[o + 4] >> 4) | (fb[o + 5] << 4), m = fb[o + 6];
    F.push({ v: d === 4095 ? [a, b, c] : [a, b, c, d], k: m & 7, tag: (m >> 3) & 3, fade: (m >> 5) & 3 });
  }
  const shape = (b64: string): Shape => {
    const u = bytes(b64), d = new DataView(u.buffer), k = u.length / 5, id = new Uint16Array(k), off = new Float32Array(k * 3);
    for (let j = 0; j < k; j++) {
      id[j] = d.getUint16(j * 5, true);
      for (let c = 0; c < 3; c++) off[j * 3 + c] = d.getInt8(j * 5 + 2 + c) / 30;
    }
    return { id, off };
  };
  const jaw = shape(bust.jaw);

  // what each vertex belongs to
  const kind = new Uint8Array(n), lip = new Uint8Array(n);
  for (const f of F) for (const v of f.v) { kind[v] |= 1 << f.k; if (f.tag === LIPS) lip[v] = 1; }
  const head = new Float32Array(n), chest = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const y = V[i * 3 + 1];
    head[i] = smooth(-15, -7.5, y);
    chest[i] = 1 - smooth(-14, -9, y);
  }
  const eyes: Eye[] = [1, -1].map((side) => {
    const ids: number[] = [];
    for (let i = 0; i < n; i++) if (kind[i] & ((1 << EYEBALL) | (1 << IRIS)) && V[i * 3] * side > 0) ids.push(i);
    let px = 0, py = 0, pz = -Infinity;
    for (const i of ids) { px += V[i * 3]; py += V[i * 3 + 1]; pz = Math.max(pz, V[i * 3 + 2]); }
    return { ids: Uint16Array.from(ids), px: px / ids.length, py: py / ids.length, pz: pz - 1.45 };  // an eyeball is about 1.45 deep
  });

  // the skin around the mouth, for the lip shapes the mesh does not carry (rounded, spread, pressed, tucked)
  const jawDy = new Float32Array(n);
  for (let j = 0; j < jaw.id.length; j++) jawDy[jaw.id[j]] = jaw.off[j * 3 + 1];
  let cx = 0, cy = 0, cz = -Infinity, count = 0, drop = 0;
  for (let i = 0; i < n; i++) if (lip[i]) { cx += V[i * 3]; cy += V[i * 3 + 1]; cz = Math.max(cz, V[i * 3 + 2]); count++; drop = Math.max(drop, -jawDy[i]); }
  cx /= count; cy /= count;
  const ids: number[] = [], w: number[] = [], dx: number[] = [], dy: number[] = [], low: number[] = [];
  const rigid = (1 << TEETH) | (1 << TONGUE) | (1 << EYEBALL) | (1 << IRIS) | (1 << SOCKET);
  for (let i = 0; i < n; i++) {
    if (kind[i] & rigid) continue;
    const x = V[i * 3] - cx, y = V[i * 3 + 1] - cy, z = V[i * 3 + 2] - cz;
    const d2 = (x / 4.8) ** 2 + (y / 3.9) ** 2 + (z / 5) ** 2;
    if (d2 >= 1) continue;
    ids.push(i); w.push((1 - d2) ** 2); dx.push(x); dy.push(y); low.push(clamp(-jawDy[i] / (drop || 1)));
  }
  cache = {
    V, F, n, jaw, blinkL: shape(bust.blinkL), blinkR: shape(bust.blinkR), head, chest, eyes,
    lips: { ids: Uint16Array.from(ids), w: Float32Array.from(w), dx: Float32Array.from(dx), dy: Float32Array.from(dy), low: Float32Array.from(low) },
  };
  return cache;
}

/** His bearing in each state: turned, bowed, eyelids, brightness, what lights up, and how his eyes behave. */
type Gaze = "none" | "wander" | "you" | "away" | "talk";
interface Pose { yaw: number; pitch: number; roll: number; lids: number; gain: number; grey: number; hot: number; gaze: Gaze; breath: number; blinks: [number, number] }
const ASLEEP: Pose = { yaw: 0, pitch: 0.17, roll: 0, lids: 1, gain: 0.34, grey: 1, hot: 0, gaze: "none", breath: 6, blinks: [99, 99] };
const LISTENING: Pose = { yaw: 0.1, pitch: -0.05, roll: 0.07, lids: -0.12, gain: 1, grey: 0, hot: EARS, gaze: "you", breath: 3.8, blinks: [3, 7] };
const THINKING: Pose = { yaw: -0.2, pitch: -0.04, roll: -0.035, lids: 0.24, gain: 0.95, grey: 0, hot: CROWN, gaze: "away", breath: 4.2, blinks: [1.6, 3.6] };
const POSES: Record<Status, Pose> = {
  offline: ASLEEP,
  idle: { yaw: 0, pitch: 0.035, roll: 0, lids: 0.16, gain: 0.7, grey: 0, hot: 0, gaze: "wander", breath: 4.8, blinks: [2.2, 5.5] },
  listening: LISTENING,
  hearing: LISTENING,
  thinking: THINKING,
  answering: THINKING,
  speaking: { yaw: 0, pitch: -0.015, roll: 0, lids: 0, gain: 1, grey: 0, hot: LIPS, gaze: "talk", breath: 3.4, blinks: [2, 4.8] },
};
/** Something keeps him from working: awake but grey and still, the ears in the alert colour when it is the microphone. */
const TROUBLED: Pose = { yaw: 0, pitch: 0.06, roll: 0, lids: 0.3, gain: 0.6, grey: 1, hot: 0, gaze: "none", breath: 6, blinks: [99, 99] };

/** Ceilings, in pictures a second: at rest, awake in a conversation, and while his voice is heard. */
const FPS: Record<Motion, { rest: number; awake: number; voice: number }> = {
  anime: { rest: 15, awake: 24, voice: 30 },
  econome: { rest: 8, awake: 8, voice: 8 },
  fixe: { rest: 0, awake: 0, voice: 0 },
};

interface Props {
  status: Status;
  level: React.MutableRefObject<number>;
  motion: Motion;
  /** What is wrong, if anything: « ears » marks the ears, « all » only greys the head. */
  trouble?: "ears" | "all" | null;
  label: string;
  /** The lip cues of his voice; without them the jaw follows the voice level. */
  voice?: React.MutableRefObject<VoiceTrack>;
  /** He follows the pointer and answers a click (the home page). */
  interactive?: boolean;
}

export function Head({ status, level, motion, trouble = null, label, voice, interactive = false }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const ripples = useRef<HTMLSpanElement>(null);
  const wanted = useRef({ status, motion, trouble });
  wanted.current = { status, motion, trouble };
  const wake = useRef<() => void>(() => undefined);

  useEffect(() => { wake.current(); }, [status, motion, trouble]);

  useEffect(() => {
    const cv = canvas.current!;
    const ctx = cv.getContext("2d")!;
    const m = mesh(), { F, n } = m;
    const B = new Float32Array(n * 3), X = new Float32Array(n), Y = new Float32Array(n), Z = new Float32Array(n);
    const PX = new Float32Array(n), PY = new Float32Array(n);
    const alpha = new Float32Array(F.length), depth = new Float32Array(F.length), tone = new Uint8Array(F.length);
    const order: number[] = [];
    const css = getComputedStyle(cv);
    const colour = (name: string) => css.getPropertyValue(name).trim();
    const FILL = colour("--holo-fill"), LINE = colour("--holo-line"), HOT = colour("--holo-hot"), WHITE = colour("--holo-white");
    const OFF = colour("--holo-off"), ALERT = colour("--alert");
    const TONES = [LINE, WHITE, ALERT, HOT];
    const still = window.matchMedia("(prefers-reduced-motion: reduce)");

    // the bearing being drawn, which eases towards the wanted one
    const pose = { ...POSES[wanted.current.status] };
    const mouth: Mouth & { hiss: number } = { open: 0, round: 0, wide: 0, press: 0, tuck: 0, hiss: 0 };
    const look = { x: 0, y: 0, goalX: 0, goalY: 0, next: 0, headX: 0, headY: 0 };
    const life = {
      blinkAt: 2, blinkStart: -1, double: false, nod: 0, nodV: 0, envSlow: 0, ear: 0, glitch: 0,
      poked: -10, pokes: [] as number[], amused: -10, glance: { x: 0, y: 0, until: -1 },
    };
    const pointer = { x: 0, y: 0, at: -10, over: false };
    let frame = 0, last = 0, lastT = 0, settled = false, voiced = 0, shown = wanted.current.status;

    const blend = (s: Shape, w: number) => {
      if (Math.abs(w) <= 0.001) return;
      for (let j = 0; j < s.id.length; j++) {
        const o = s.id[j] * 3;
        B[o] += w * s.off[j * 3]; B[o + 1] += w * s.off[j * 3 + 1]; B[o + 2] += w * s.off[j * 3 + 2];
      }
    };

    /** The lip shapes the mesh lacks, as moves of the skin around the mouth. */
    const shapeLips = () => {
      const L = m.lips, { round, wide, press, tuck } = mouth;
      if (round + wide + press + tuck < 0.01) return;
      for (let j = 0; j < L.ids.length; j++) {
        const o = L.ids[j] * 3, w = L.w[j], dx = L.dx[j], dy = L.dy[j], low = L.low[j];
        B[o] += w * dx * (-0.42 * round + 0.15 * wide);
        B[o + 1] += w * (0.24 * wide * (dx * dx) / 7 - 0.16 * round * dy + press * (0.38 * low - 0.18 * (1 - low)) + 0.55 * tuck * low);
        B[o + 2] += w * (1.0 * round - 0.22 * wide - 0.1 * press - 0.5 * tuck * low);
      }
    };

    /** The eyes turn in their sockets: x to his left, y up, in radians. */
    const turnEyes = (gx: number, gy: number) => {
      const cx = Math.cos(gx), sx = Math.sin(gx), cy = Math.cos(gy), sy = Math.sin(gy);
      for (const e of m.eyes) {
        for (let j = 0; j < e.ids.length; j++) {
          const o = e.ids[j] * 3, x = B[o] - e.px, y = B[o + 1] - e.py, z = B[o + 2] - e.pz;
          const x1 = x * cx + z * sx, z1 = -x * sx + z * cx;
          B[o] = e.px + x1; B[o + 1] = e.py + y * cy + z1 * sy; B[o + 2] = e.pz - y * sy + z1 * cy;
        }
      }
    };

    const draw = (t: number, lively: boolean, voice: number, mic: number) => {
      const K = cv.width / 640, w = wanted.current;
      const breath = lively ? Math.sin((2 * Math.PI * t) / pose.breath) : 0;
      const drift = lively ? 1 : 0;
      const yawHead = pose.yaw + look.headX + drift * (0.022 * Math.sin(t * 0.31) + 0.012 * Math.sin(t * 0.83 + 1.3));
      const pitchHead = pose.pitch - look.headY + life.nod + drift * (0.011 * Math.sin(t * 0.47 + 0.4) - 0.006 * breath);
      const roll = pose.roll + drift * 0.009 * Math.sin(t * 0.61 + 2.1) + (t - life.amused < 1.4 ? 0.13 * Math.sin(Math.PI * clamp((t - life.amused) / 1.4)) : 0);

      // eyelids: the state's, a blink, and following the eyes up or down
      let wink = 0;
      if (life.blinkStart >= 0) {
        const p = (t - life.blinkStart) / 0.17;
        wink = p < 0.4 ? Math.sin((Math.PI / 2) * (p / 0.4)) : p < 1 ? Math.cos((Math.PI / 2) * ((p - 0.4) / 0.6)) : 0;
      }
      const startled = clamp(1 - (t - life.poked) / 0.7);
      const squint = t - life.amused < 1.4 ? 0.35 : 0;
      const lids = clamp(Math.max(pose.lids - 0.28 * startled + squint, wink) - look.y * 0.55, -0.25, 1);

      B.set(m.V);
      blend(m.jaw, mouth.open * (1 - mouth.press));
      blend(m.blinkL, lids); blend(m.blinkR, lids);
      shapeLips();
      turnEyes(look.x, look.y);

      const cyH = Math.cos(yawHead), syH = Math.sin(yawHead), cpH = Math.cos(pitchHead), spH = Math.sin(pitchHead);
      const yawB = yawHead * 0.22, cyB = Math.cos(yawB), syB = Math.sin(yawB);
      const cr = Math.cos(roll), sr = Math.sin(roll);
      const rise = 0.13 * breath;
      for (let i = 0; i < n; i++) {  // the expressions are mixed in, the head turns about the neck, the shoulders less
        const h = m.head[i], c = m.chest[i];
        const bx = B[i * 3] * (1 + 0.006 * breath * c), by = B[i * 3 + 1] + rise * (0.6 + 0.8 * c), zc = B[i * 3 + 2] - 1;
        const xh = bx * cyH + zc * syH, zh = -bx * syH + zc * cyH;
        const yh = by * cpH - zh * spH, zh2 = by * spH + zh * cpH;
        const xb = bx * cyB + zc * syB, zb = -bx * syB + zc * cyB;
        const x = xb + (xh - xb) * h, y = by + (yh - by) * h, z = zb + (zh2 - zb) * h;
        const yp = y + 7, x2 = x + (x * cr - yp * sr - x) * h, y2 = yp + (x * sr + yp * cr - yp) * h - 7;
        const k = 15.6 * (1 + z * 0.012);
        X[i] = x2; Y[i] = y2; Z[i] = z; PX[i] = (320 + x2 * k) * K; PY[i] = (262 - y2 * k) * K;
      }

      order.length = 0;
      const hot = w.trouble === "ears" ? EARS : pose.hot;
      const glitch = life.glitch > t ? (life.glitch - t) / 0.24 : 0;
      for (let i = 0; i < F.length; i++) {
        const f = F[i], a = f.v[0], b = f.v[1], c = f.v[2], d = f.v[f.v.length - 1];
        let nx: number, ny: number, nz: number;
        if (f.v.length === 3) {
          nx = (Y[b] - Y[a]) * (Z[c] - Z[a]) - (Z[b] - Z[a]) * (Y[c] - Y[a]);
          ny = (Z[b] - Z[a]) * (X[c] - X[a]) - (X[b] - X[a]) * (Z[c] - Z[a]);
          nz = (X[b] - X[a]) * (Y[c] - Y[a]) - (Y[b] - Y[a]) * (X[c] - X[a]);
        } else {  // from the two diagonals: steadier than three corners on a bent quad
          const ux = X[c] - X[a], uy = Y[c] - Y[a], uz = Z[c] - Z[a], vx = X[d] - X[b], vy = Y[d] - Y[b], vz = Z[d] - Z[b];
          nx = uy * vz - uz * vy; ny = uz * vx - ux * vz; nz = ux * vy - uy * vx;
        }
        const l = Math.hypot(nx, ny, nz);
        if (l < 1e-9) continue;
        nx /= l; ny /= l; nz /= l;
        if (nz <= 0.02) continue;  // faces turned away are not drawn
        let zs = 0, ys = 0;
        for (let j = 0; j < f.v.length; j++) { zs += Z[f.v[j]]; ys += Y[f.v[j]]; }
        zs /= f.v.length; ys /= f.v.length;
        const lam = Math.max(0, (nx * 0.2 + ny * 0.35 + nz * 0.92) / 1.004);
        let al = (0.2 + 0.8 * Math.pow(lam, 1.6)) * (0.7 + 0.3 * clamp((zs + 9) / 20)) * pose.gain;
        const open = clamp(mouth.open * 2.2);
        let col = f.k === IRIS && pose.grey < 0.5 ? 1 : 0;  // 0 line colour, 1 white, 2 alert, 3 lit (fluorescent)
        if (f.k === TEETH) { al *= Math.max(open, mouth.hiss * 0.8); col = 1; }
        else if (f.k === TONGUE) al *= open * 0.7;
        else if (f.k === MOUTH) al *= 0.45 * open;
        else if (f.k === SOCKET) al = 0;
        else if (f.k === SHOULDERS) al *= SHOULDER_FADE[f.fade];
        if (hot && f.tag === hot) {
          if (hot === LIPS) { if (voice > 0.08) { al = Math.min(1, al * (1.2 + voice) + 0.18 * voice); col = 3; } }
          else if (hot === CROWN && w.trouble !== "ears") {  // thinking: a band of light sweeps over the crown
            const band = 0.5 + 0.5 * Math.sin(t * 3.4 - ys * 0.9);
            al = Math.min(1, al * (0.8 + 1.4 * band * band * band) + 0.12); col = band > 0.8 ? 1 : band > 0.45 ? 3 : 0;
          } else { al = Math.min(1, al * (1.35 + 1.2 * mic) + 0.2 + 0.35 * mic); col = w.trouble === "ears" ? 2 : 3; }
        }
        if (pointer.over && interactive) al = Math.min(1, al * 1.12);
        alpha[i] = Math.min(1, al); tone[i] = col;
        depth[i] = zs - (f.k === EYEBALL || f.k === IRIS ? 0.25 : f.k === MOUTH || f.k === SOCKET ? 5 : f.k === TEETH || f.k === TONGUE ? 0.8 : 0);
        order.push(i);
      }
      order.sort((p, q) => depth[p] - depth[q]);  // far faces first: near ones paint over them
      const line = pose.grey > 0.5 ? OFF : LINE;
      ctx.clearRect(0, 0, cv.width, cv.height);
      ctx.lineWidth = Math.max(0.9 * K, 0.75); ctx.lineJoin = "round"; ctx.fillStyle = FILL;
      const band = glitch ? Math.floor(Math.random() * 9) : -1;  // a state change: the hologram tears for a moment
      for (let j = 0; j < order.length; j++) {
        const i = order[j], f = F[i];
        const shift = glitch && Math.floor((PY[f.v[0]] / cv.height) * 9) === band ? (Math.random() - 0.5) * 14 * K * glitch : 0;
        ctx.beginPath(); ctx.moveTo(PX[f.v[0]] + shift, PY[f.v[0]]);
        for (let q = 1; q < f.v.length; q++) ctx.lineTo(PX[f.v[q]] + shift, PY[f.v[q]]);
        ctx.closePath(); ctx.globalAlpha = 1; ctx.fill();
        if (alpha[i] > 0.015) {
          ctx.globalAlpha = alpha[i] * (glitch && shift ? 0.6 : 1);
          ctx.strokeStyle = tone[i] ? TONES[tone[i]] : line; ctx.stroke();
        }
      }
      ctx.globalAlpha = 1;
    };

    /** Where his eyes go next, in his current state. */
    const nextLook = (t: number, gaze: Gaze) => {
      const r = Math.random, follow = interactive && t - pointer.at < 2.5 && gaze !== "away" && gaze !== "none";
      if (t < life.glance.until) { look.goalX = life.glance.x; look.goalY = life.glance.y; return; }
      if (follow) {  // the pointer: he looks at it, with the small jumps eyes make
        look.goalX = clamp(pointer.x * 0.5, -0.42, 0.42) + (r() - 0.5) * 0.03;
        look.goalY = clamp(pointer.y * 0.4, -0.3, 0.3) + (r() - 0.5) * 0.03;
        look.next = t + 0.15 + r() * 0.35;
        return;
      }
      if (gaze === "wander") {
        const far = r() < 0.35;
        look.goalX = (r() - 0.5) * (far ? 0.7 : 0.25); look.goalY = (r() - 0.5) * (far ? 0.35 : 0.12) - 0.03;
        look.next = t + 0.8 + r() * 2.6;
      } else if (gaze === "away") {
        const side = r() < 0.75 ? 1 : -1;
        look.goalX = side * (0.24 + r() * 0.12); look.goalY = 0.2 + r() * 0.1;
        look.next = t + 1.4 + r() * 2.4;
      } else if (gaze === "talk") {
        const away = r() < 0.22;
        look.goalX = away ? (r() - 0.5) * 0.5 : (r() - 0.5) * 0.06; look.goalY = away ? (r() - 0.6) * 0.18 : (r() - 0.5) * 0.04;
        look.next = t + (away ? 0.5 + r() * 0.5 : 1.5 + r() * 3);
      } else {
        look.goalX = (r() - 0.5) * 0.05; look.goalY = (r() - 0.5) * 0.04;
        look.next = t + (gaze === "you" ? 0.6 + r() * 1.6 : 99);
      }
    };

    /** One step of life: the bearing eases to the state's, the eyes, eyelids, mouth and head move. */
    const step = (t: number, dt: number, animate: boolean): boolean => {
      const w = wanted.current, v = voice?.current, now = performance.now();
      const speaking = !w.trouble && (w.status === "speaking" || (!!v?.used && v.speaking(now)));
      const goal = w.trouble ? TROUBLED : POSES[speaking ? "speaking" : w.status];
      const k = animate ? 1 - Math.exp(-dt / 0.28) : 1;
      let far = 0;
      for (const key of ["yaw", "pitch", "roll", "lids", "gain"] as const) {
        const gap = goal[key] - pose[key];
        pose[key] = Math.abs(gap) < 0.004 ? goal[key] : pose[key] + gap * k;
        far = Math.max(far, Math.abs(goal[key] - pose[key]));
      }
      pose.grey = goal.grey; pose.hot = goal.hot; pose.gaze = goal.gaze; pose.breath = goal.breath; pose.blinks = goal.blinks;
      const awake = goal.gaze !== "none";

      // eyes and head
      if (animate && awake) {
        if (t >= look.next || (interactive && t - pointer.at < 0.05)) {
          const before = look.goalX;
          nextLook(t, goal.gaze);
          if (Math.abs(look.goalX - before) > 0.35 && Math.random() < 0.4) life.blinkAt = t;  // a big glance often comes with a blink
        }
        const ks = 1 - Math.exp(-dt / 0.045), kh = 1 - Math.exp(-dt / 0.35);
        look.x += (look.goalX - look.x) * ks; look.y += (look.goalY - look.y) * ks;
        look.headX += (look.goalX * 0.45 - look.headX) * kh; look.headY += (look.goalY * 0.25 - look.headY) * kh;
        if (t >= life.blinkAt && life.blinkStart < 0) { life.blinkStart = t; life.double = Math.random() < 0.15; }
        if (life.blinkStart >= 0 && t - life.blinkStart > 0.17) {
          life.blinkStart = life.double ? t + 0.06 : -1;
          life.double = false;
          const [lo, hi] = goal.blinks;
          life.blinkAt = t + lo + Math.random() * (hi - lo);
        }
      } else if (!awake) {
        const kr = animate ? 1 - Math.exp(-dt / 0.3) : 1;
        look.x -= look.x * kr; look.y -= look.y * kr; look.headX -= look.headX * kr; look.headY -= look.headY * kr;
        life.blinkStart = -1;
      }

      // the mouth: the voice's cues, else its level
      const s = speaking && v?.used ? v.sample(now) : null;
      let open = 0, round = 0, wide = 0, press = 0, tuck = 0, hiss = 0, energy = 0;
      if (s) {
        energy = s.env; hiss = s.hiss;
        if (s.mouth) {  // aligned letters: their shape, opened by the loudness
          ({ round, wide, press, tuck } = s.mouth);
          open = s.mouth.open * (0.35 + 0.75 * s.env) * clamp(s.env * 14);
        } else {  // the audio alone: loudness opens, hiss shows the teeth and spreads the lips
          open = Math.pow(s.env, 1.15) * 0.95;
          wide = hiss * 0.55;
          press = s.env < 0.05 ? 0.25 : 0;
        }
        open *= 1 - 0.55 * hiss;
      } else if (speaking && !v?.used) {
        energy = Math.min(1, level.current);
        open = animate ? energy * 0.62 : 0.35;
      } else if (speaking && !animate) {
        open = 0.35;  // a still picture shows him mid-word
      }
      const attack = animate ? 1 - Math.exp(-dt / 0.03) : 1, release = animate ? 1 - Math.exp(-dt / 0.07) : 1;
      const ease = (key: keyof typeof mouth, to: number) => { mouth[key] += (to - mouth[key]) * (to > mouth[key] ? attack : release); };
      ease("open", open); ease("round", round); ease("wide", wide); ease("press", press); ease("tuck", tuck); ease("hiss", hiss);
      voiced += (energy - voiced) * attack;

      // a small nod on the stressed syllables, his own or yours while he listens; and a start when poked
      const mic = w.status === "listening" || w.status === "hearing" ? Math.min(1, level.current * 1.4) : 0;
      life.ear += (mic - life.ear) * (animate ? 1 - Math.exp(-dt / 0.08) : 1);
      const beat = Math.max(energy, mic * 0.6), onset = beat - life.envSlow;
      life.envSlow += (beat - life.envSlow) * (animate ? 1 - Math.exp(-dt / 0.25) : 1);
      if (animate) {
        if (onset > 0.22) life.nodV += onset * 0.3 * dt * 15;
        life.nodV += (-81 * life.nod - 13.5 * life.nodV) * dt;  // a damped spring, 9 rad/s
        life.nod += life.nodV * dt;
      } else { life.nod = 0; life.nodV = 0; }

      const resting = far < 0.004 && mouth.open < 0.005 && Math.abs(look.x) < 0.002 && Math.abs(look.headX) < 0.002;
      return !awake && resting;
    };

    const tick = (time: number) => {
      frame = 0;
      const w = wanted.current, rates = FPS[w.motion], t = time / 1000;
      const v = voice?.current, talking = !!v?.used && v.speaking(performance.now());
      const quietState = w.status === "idle" && t - pointer.at > 2.5;
      const fps = still.matches ? 0 : talking || w.status === "speaking" ? rates.voice : quietState ? rates.rest : rates.awake;
      if (fps === 0) { step(t, 0, false); draw(0, false, 0, 0); settled = true; return; }  // one still picture for the state
      if (!document.hidden && time - last >= 1000 / fps - 2) {
        const dt = lastT ? Math.min(0.1, t - lastT) : 1 / fps;
        if (w.status !== shown) { shown = w.status; if (lastT) life.glitch = t + 0.24; }  // a new state: the hologram tears for a moment
        last = time; lastT = t;
        settled = step(t, dt, true);
        draw(t, true, voiced, life.ear);
      }
      if (!settled && !document.hidden) frame = requestAnimationFrame(tick);  // asleep, stopped or hidden: nothing runs
      else lastT = 0;
    };
    const start = () => {
      settled = false;
      if (!frame) frame = requestAnimationFrame(tick);
    };
    wake.current = start;

    const fit = () => {  // the picture keeps the sharpness of the screen, up to twice the CSS size
      const ratio = Math.min(window.devicePixelRatio || 1, 2), width = Math.max(1, Math.round(cv.clientWidth * ratio));
      if (cv.width !== width) { cv.width = width; cv.height = Math.round(width * 720 / 640); }
      start();
    };

    // the pointer: where it is relative to his eyes, whether it is over his head, and a click
    const where = (ev: PointerEvent) => {
      const r = cv.getBoundingClientRect();
      const x = (ev.clientX - (r.left + r.width * 0.5)) / (r.width * 0.5), y = (ev.clientY - (r.top + r.height * 0.3)) / (r.height * 0.5);
      return { x, y, over: (x / 0.48) ** 2 + ((y - 0.05) / 0.62) ** 2 < 1 };
    };
    const move = (ev: PointerEvent) => {
      if (ev.pointerType === "touch") return;
      const p = where(ev);
      pointer.x = clamp(p.x, -1.6, 1.6); pointer.y = clamp(-p.y, -1.2, 1.2); pointer.over = p.over; pointer.at = performance.now() / 1000;
      if (settled) start();
    };
    const leave = (ev: PointerEvent) => { if (!ev.relatedTarget) { pointer.at = -10; pointer.over = false; } };
    const poke = (ev: PointerEvent) => {
      const p = where(ev), t = performance.now() / 1000;
      pointer.x = clamp(p.x, -1.6, 1.6); pointer.y = clamp(-p.y, -1.2, 1.2); pointer.at = t;
      if (p.over) {  // touched: he blinks, pulls back a little and looks at you; three times and he is amused
        life.poked = t; life.blinkAt = t; life.double = true; life.nodV -= 0.6;
        life.pokes = [...life.pokes.filter((s) => t - s < 2), t];
        if (life.pokes.length >= 3) { life.amused = t; life.pokes = []; }
      } else {  // elsewhere: a glance there
        life.glance = { x: clamp(p.x * 0.5, -0.42, 0.42), y: clamp(-p.y * 0.4, -0.3, 0.3), until: t + 0.9 };
        look.next = t;
      }
      const host = ripples.current, r = cv.getBoundingClientRect();
      if (host && !still.matches && wanted.current.motion !== "fixe") {
        const dot = document.createElement("i");
        dot.style.left = `${ev.clientX - r.left}px`; dot.style.top = `${ev.clientY - r.top}px`;
        host.appendChild(dot);
        dot.animate([{ transform: "translate(-50%, -50%) scale(0.2)", opacity: 0.9 }, { transform: "translate(-50%, -50%) scale(1)", opacity: 0 }],
                    { duration: 650, easing: "cubic-bezier(0.16, 1, 0.3, 1)" }).finished.then(() => dot.remove(), () => dot.remove());
      }
      start();
    };

    const sizes = new ResizeObserver(fit);
    sizes.observe(cv);
    document.addEventListener("visibilitychange", start);
    still.addEventListener("change", start);
    if (interactive) {
      window.addEventListener("pointermove", move, { passive: true });
      document.addEventListener("pointerout", leave);
      cv.addEventListener("pointerdown", poke);
    }
    fit();
    return () => {
      cancelAnimationFrame(frame);
      sizes.disconnect();
      document.removeEventListener("visibilitychange", start);
      still.removeEventListener("change", start);
      window.removeEventListener("pointermove", move);
      document.removeEventListener("pointerout", leave);
      cv.removeEventListener("pointerdown", poke);
      wake.current = () => undefined;
    };
  }, [level, voice, interactive]);

  return (
    <>
      <canvas ref={canvas} className={`head ${interactive ? "touchable" : ""}`} role="img" aria-label={label} />
      {interactive && <span ref={ripples} className="ripples" aria-hidden="true" />}
    </>
  );
}
