import { useEffect, useRef } from "react";
import type { Status } from "../api";
import type { Motion } from "../prefs";
import bust from "./bust.json";

/**
 * The assistant's face: a wireframe bust drawn on a 2D canvas, no 3D library.
 * The mesh (bust.json) is a reduced ICT FaceKit head; its jaw follows the real voice level and its pose the real
 * state. It draws at most 24 pictures a second, nothing while the tab is hidden, and one still picture on
 * standby, when stopped, in « image fixe » mode or when the system asks for reduced motion.
 */

interface Face { v: number[]; k: number; tag: number; fade: number }
interface Shape { id: Uint16Array; off: Float32Array }
interface Mesh { V: Float32Array; F: Face[]; n: number; jaw: Shape; blinkL: Shape; blinkR: Shape }

function bytes(b64: string): Uint8Array {
  const raw = atob(b64), out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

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
  cache = { V, F, n, jaw: shape(bust.jaw), blinkL: shape(bust.blinkL), blinkR: shape(bust.blinkR) };
  return cache;
}

// kinds of faces, and the regions that can light up
const TEETH = 1, TONGUE = 2, EYEBALL = 3, IRIS = 4, SHOULDERS = 5, MOUTH = 6, SOCKET = 7;
const LIPS = 1, CROWN = 2, EARS = 3;
const SHOULDER_FADE = [0.85, 0.6, 0.38, 0.18];

/** Where the head goes for each state: turned, bowed, eyes shut, dimmed, and what lights up. */
interface Pose { yaw: number; pitch: number; roll: number; blink: number; gain: number; grey: number; jaw: number; hot: number; moving: boolean }
const ASLEEP: Pose = { yaw: 0, pitch: 0.15, roll: 0, blink: 1, gain: 0.5, grey: 1, jaw: 0, hot: 0, moving: false };
const POSES: Record<Status, Pose> = {
  offline: { ...ASLEEP, gain: 0.34 },
  idle: ASLEEP,
  listening: { yaw: 0.18, pitch: -0.02, roll: 0.05, blink: 0, gain: 1, grey: 0, jaw: 0, hot: EARS, moving: true },
  hearing: { yaw: 0.18, pitch: -0.02, roll: 0.05, blink: 0, gain: 1, grey: 0, jaw: 0, hot: EARS, moving: true },
  thinking: { yaw: -0.34, pitch: -0.13, roll: 0, blink: 0, gain: 1, grey: 0, jaw: 0, hot: CROWN, moving: true },
  answering: { yaw: -0.34, pitch: -0.13, roll: 0, blink: 0, gain: 1, grey: 0, jaw: 0, hot: CROWN, moving: true },
  speaking: { yaw: 0, pitch: -0.02, roll: 0, blink: 0, gain: 1, grey: 0, jaw: 0.08, hot: LIPS, moving: true },
};
/** Something keeps him from working: awake but grey, the ears in the alert colour when it is the microphone. */
const TROUBLED: Pose = { yaw: 0, pitch: 0.03, roll: 0, blink: 0, gain: 0.6, grey: 1, jaw: 0, hot: 0, moving: false };

const FPS: Record<Motion, number> = { anime: 24, econome: 8, fixe: 0 };

interface Props {
  status: Status;
  level: React.MutableRefObject<number>;
  motion: Motion;
  /** What is wrong, if anything: « ears » marks the ears, « all » only greys the head. */
  trouble?: "ears" | "all" | null;
  label: string;
}

export function Head({ status, level, motion, trouble = null, label }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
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
    const colour = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
    const BG = colour("--bg", "#0A0C0B"), ACCENT = colour("--accent", "#C8F53C"), GREY = colour("--text-2", "#9BA49C");
    const WHITE = colour("--white", "#FFFFFF"), ALERT = colour("--alert", "#FF6B57");
    const still = window.matchMedia("(prefers-reduced-motion: reduce)");

    const now: Pose = { ...POSES[wanted.current.status] };  // the pose being drawn, which eases towards the wanted one
    let voice = 0, frame = 0, last = 0, settled = false;

    const blend = (s: Shape, w: number) => {
      if (w <= 0.001) return;
      for (let j = 0; j < s.id.length; j++) {
        const o = s.id[j] * 3;
        B[o] += w * s.off[j * 3]; B[o + 1] += w * s.off[j * 3 + 1]; B[o + 2] += w * s.off[j * 3 + 2];
      }
    };

    const draw = (t: number, lively: boolean) => {
      const K = cv.width / 640;
      const sway = lively && now.moving ? 1 : 0;
      const yaw = now.yaw + sway * 0.1 * Math.sin(t * 0.4), pitch = now.pitch + sway * 0.02 * Math.sin(t * 0.27);
      const phase = t % 4.3, wink = sway && phase < 0.22 ? Math.sin(Math.PI * phase / 0.22) : 0;  // a blink every few seconds
      const jaw = Math.min(1, now.jaw + voice * 0.62), open = Math.min(1, jaw * 2.2);
      const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch), cr = Math.cos(now.roll), sr = Math.sin(now.roll);
      B.set(m.V);
      blend(m.jaw, jaw); blend(m.blinkL, Math.max(now.blink, wink)); blend(m.blinkR, Math.max(now.blink, wink));
      for (let i = 0; i < n; i++) {  // the expressions are mixed in, then the head turns about the neck
        const zc = B[i * 3 + 2] - 1, x = B[i * 3] * cy + zc * sy, zz = -B[i * 3] * sy + zc * cy, y = B[i * 3 + 1];
        const yy = y * cp - zz * sp, z2 = y * sp + zz * cp, yp = yy + 7, x2 = x * cr - yp * sr, y2 = x * sr + yp * cr - 7;
        const k = 15.6 * (1 + z2 * 0.012);
        X[i] = x2; Y[i] = y2; Z[i] = z2; PX[i] = (320 + x2 * k) * K; PY[i] = (262 - y2 * k) * K;
      }
      order.length = 0;
      const hot = wanted.current.trouble === "ears" ? EARS : now.hot;
      const lit = hot !== LIPS || voice > 0.12;  // the lips light up with the voice only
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
        let zs = 0;
        for (let j = 0; j < f.v.length; j++) zs += Z[f.v[j]];
        zs /= f.v.length;
        const lam = Math.max(0, (nx * 0.2 + ny * 0.35 + nz * 0.92) / 1.004);
        let al = (0.2 + 0.8 * Math.pow(lam, 1.6)) * (0.7 + 0.3 * Math.max(0, Math.min(1, (zs + 9) / 20))) * now.gain;
        let col = f.k === IRIS && now.grey < 0.5 ? 1 : 0;  // 0 line colour, 1 white, 2 alert
        if (f.k === TEETH) { al *= open; col = 1; }
        else if (f.k === TONGUE) al *= open * 0.7;
        else if (f.k === MOUTH) al *= 0.45 * open;
        else if (f.k === SOCKET) al = 0;
        else if (f.k === SHOULDERS) al *= SHOULDER_FADE[f.fade];
        if (hot && f.tag === hot && lit) { al = Math.min(1, al * 1.5 + 0.25); col = wanted.current.trouble === "ears" ? 2 : 1; }
        alpha[i] = Math.min(1, al); tone[i] = col;
        depth[i] = zs - (f.k === EYEBALL || f.k === IRIS ? 0.25 : f.k === MOUTH || f.k === SOCKET ? 5 : f.k === TEETH || f.k === TONGUE ? 0.8 : 0);
        order.push(i);
      }
      order.sort((p, q) => depth[p] - depth[q]);  // far faces first: near ones paint over them
      const line = now.grey > 0.5 ? GREY : ACCENT;
      ctx.clearRect(0, 0, cv.width, cv.height);
      ctx.lineWidth = Math.max(0.9 * K, 0.75); ctx.lineJoin = "round"; ctx.fillStyle = BG;
      for (let j = 0; j < order.length; j++) {
        const i = order[j], f = F[i];
        ctx.beginPath(); ctx.moveTo(PX[f.v[0]], PY[f.v[0]]);
        for (let q = 1; q < f.v.length; q++) ctx.lineTo(PX[f.v[q]], PY[f.v[q]]);
        ctx.closePath(); ctx.globalAlpha = 1; ctx.fill();
        if (alpha[i] > 0.015) {
          ctx.globalAlpha = alpha[i]; ctx.strokeStyle = tone[i] === 1 ? WHITE : tone[i] === 2 ? ALERT : line; ctx.stroke();
        }
      }
    };

    /** One step towards the wanted pose; true once there is nothing left to move. */
    const ease = (rate: number): boolean => {
      const w = wanted.current, goal = w.trouble ? TROUBLED : POSES[w.status];
      let far = 0;
      for (const key of ["yaw", "pitch", "roll", "blink", "gain", "jaw"] as const) {
        const gap = goal[key] - now[key];
        now[key] = rate >= 1 || Math.abs(gap) < 0.004 ? goal[key] : now[key] + gap * rate;
        far = Math.max(far, Math.abs(goal[key] - now[key]));
      }
      now.grey = goal.grey; now.hot = goal.hot; now.moving = goal.moving;
      const talking = w.status === "speaking" && !w.trouble, heard = talking ? Math.min(1, level.current) : 0;
      voice = rate >= 1 ? (talking ? 0.35 : 0) : voice + (heard - voice) * 0.45;  // a still picture shows him mid-word
      return far < 0.004 && voice < 0.01 && !goal.moving;
    };

    const tick = (time: number) => {
      frame = 0;
      const fps = still.matches ? 0 : FPS[wanted.current.motion];
      if (fps === 0) { ease(1); draw(0, false); settled = true; return; }  // one still picture for the state
      if (!document.hidden && time - last >= 1000 / fps - 2) {
        last = time;
        settled = ease(fps >= 20 ? 0.22 : 0.5);
        draw(time / 1000, fps >= 20);
      }
      if (!settled && !document.hidden) frame = requestAnimationFrame(tick);  // at rest, on standby or hidden: nothing runs
    };
    const start = () => { settled = false; if (!frame) frame = requestAnimationFrame(tick); };
    wake.current = start;

    const fit = () => {  // the picture keeps the sharpness of the screen, up to twice the CSS size
      const ratio = Math.min(window.devicePixelRatio || 1, 2), width = Math.max(1, Math.round(cv.clientWidth * ratio));
      if (cv.width !== width) { cv.width = width; cv.height = Math.round(width * 720 / 640); }
      start();
    };
    const sizes = new ResizeObserver(fit);
    sizes.observe(cv);
    document.addEventListener("visibilitychange", start);
    still.addEventListener("change", start);
    fit();
    return () => {
      cancelAnimationFrame(frame);
      sizes.disconnect();
      document.removeEventListener("visibilitychange", start);
      still.removeEventListener("change", start);
      wake.current = () => undefined;
    };
  }, [level]);

  return <canvas ref={canvas} className="head" role="img" aria-label={label} />;
}
