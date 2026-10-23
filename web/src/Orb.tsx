import { useEffect, useRef } from "react";
import type { Status } from "./api";

interface Props {
  status: Status;
  level: React.MutableRefObject<number>;
  size?: number;
}

const N = 2600;
const N_IDLE = 1300; // half the points at rest: unnoticeable, halves the work
const IDLE_FRAME_MS = 1000 / 24; // 24 fps at rest, 60 fps while listening, thinking or speaking
const POINTS: [number, number, number][] = [];
const GOLDEN = Math.PI * (3 - Math.sqrt(5));
for (let i = 0; i < N; i++) {
  const y = 1 - (i / (N - 1)) * 2;
  const r = Math.sqrt(1 - y * y);
  POINTS.push([Math.cos(GOLDEN * i) * r, y, Math.sin(GOLDEN * i) * r]);
}

const noise = (x: number, y: number, z: number, t: number) =>
  Math.sin(x * 3 + t) * Math.sin(y * 4 - t * 1.3) * Math.sin(z * 2.5 + t * 0.7);

/**
 * The core of the interface: a sphere of light that breathes at rest, ripples while listening,
 * spins while thinking and pulses with the voice — inside rotating instrument rings.
 */
export function Orb({ status, level, size = 520 }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useRef({ status, smooth: 0, rot: 0, sweep: 0, tick: 0 });
  state.current.status = status;

  useEffect(() => {
    const cv = canvas.current!;
    const cx = cv.getContext("2d")!;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width = size * dpr;
    cv.height = size * dpr;
    cx.scale(dpr, dpr);
    const t0 = performance.now();
    let frame = 0;
    let lastDraw = 0;

    const draw = (now: number) => {
      const s = state.current;
      const listening = s.status === "listening" || s.status === "hearing";
      const thinking = s.status === "thinking" || s.status === "answering";
      const speaking = s.status === "speaking";
      const offline = s.status === "offline";
      const active = listening || thinking || speaking;
      if (document.hidden || (!active && now - lastDraw < IDLE_FRAME_MS)) {
        frame = requestAnimationFrame(draw);
        return;
      }
      lastDraw = now;
      const t = (now - t0) / 1000;
      const count = active ? N : N_IDLE;
      const target = speaking ? 0.35 + level.current * 0.9 : listening ? 0.18 + level.current * 0.6 : thinking ? 0.2 : offline ? 0.02 : 0.07;
      s.smooth += (target - s.smooth) * (speaking || listening ? 0.35 : 0.08);
      s.rot += thinking ? 0.05 : speaking ? 0.014 : 0.004;
      s.sweep += listening ? 0.09 : 0.012;
      s.tick += 0.0025;

      cx.clearRect(0, 0, size, size);
      const c = size / 2;
      const R = size * 0.2 + s.smooth * size * 0.05;
      const dimf = offline ? 0.3 : 1;

      const glow = cx.createRadialGradient(c, c, 0, c, c, R * 1.15);
      glow.addColorStop(0, `rgba(94,200,255,${(0.16 + s.smooth * 0.22) * dimf})`);
      glow.addColorStop(0.7, `rgba(40,120,200,${0.05 * dimf})`);
      glow.addColorStop(1, "rgba(0,0,0,0)");
      cx.fillStyle = glow;
      cx.fillRect(0, 0, size, size);

      cx.lineWidth = 1;
      const ringR = size * 0.395;
      cx.strokeStyle = `rgba(94,200,255,${0.14 * dimf})`;
      cx.beginPath();
      cx.arc(c, c, ringR, 0, Math.PI * 2);
      cx.stroke();
      for (let i = 0; i < 90; i++) {
        const a = s.tick + (i / 90) * Math.PI * 2;
        const long = i % 15 === 0;
        const r1 = ringR - (long ? 12 : 6), r2 = ringR - 1;
        cx.strokeStyle = `rgba(94,200,255,${(long ? 0.5 : 0.22) * dimf})`;
        cx.beginPath();
        cx.moveTo(c + Math.cos(a) * r1, c + Math.sin(a) * r1);
        cx.lineTo(c + Math.cos(a) * r2, c + Math.sin(a) * r2);
        cx.stroke();
      }

      for (let k = 0; k < 3; k++) {
        const rr = R + size * 0.07 + k * size * 0.035;
        const dir = k % 2 ? -1 : 1;
        cx.strokeStyle = `rgba(94,200,255,${(0.3 - k * 0.06) * dimf})`;
        cx.lineWidth = k === 1 ? 2 : 1;
        cx.beginPath();
        cx.arc(c, c, rr, s.rot * dir * 0.6 + k, s.rot * dir * 0.6 + k + Math.PI * (1.2 + 0.3 * k));
        cx.stroke();
      }
      cx.lineWidth = 1;

      if (listening) {
        const sweepR = size * 0.36;
        const grad = cx.createConicGradient(s.sweep, c, c);
        grad.addColorStop(0, "rgba(94,200,255,0)");
        grad.addColorStop(0.12, "rgba(94,200,255,0.28)");
        grad.addColorStop(0.125, "rgba(94,200,255,0)");
        cx.fillStyle = grad;
        cx.beginPath();
        cx.arc(c, c, sweepR, 0, Math.PI * 2);
        cx.arc(c, c, R + size * 0.05, 0, Math.PI * 2, true);
        cx.fill();
      }
      if (thinking) {
        cx.setLineDash([3, 9]);
        cx.strokeStyle = "rgba(160,225,255,0.55)";
        cx.beginPath();
        cx.arc(c, c, R + size * 0.03, -s.rot * 2.2, -s.rot * 2.2 + Math.PI * 2);
        cx.stroke();
        cx.setLineDash([]);
      }

      const amp = 0.05 + s.smooth * 0.3;
      const speed = speaking ? 4 : 1.2;
      const cosr = Math.cos(s.rot), sinr = Math.sin(s.rot);
      for (let i = 0; i < count; i++) {
        const p = POINTS[i];
        const x = p[0] * cosr - p[2] * sinr, z = p[0] * sinr + p[2] * cosr, y = p[1];
        const d = 1 + amp * noise(x, y, z, t * speed);
        const Z = z * d;
        const persp = 1 / (1.9 - Z * 0.6);
        const sx = c + x * d * R * persp, sy = c + y * d * R * persp;
        const a = 0.25 + 0.75 * ((Z + 1) / 2);
        const alpha = dimf * (0.18 + a * 0.82 * (0.5 + 0.5 * d));
        cx.fillStyle = `rgba(${120 + Math.round(a * 60)},${190 + Math.round(a * 50)},255,${alpha.toFixed(3)})`;
        const px = (active ? 1.3 + a * 1.4 : 1.7 + a * 1.6) * (size / 520);
        cx.fillRect(sx, sy, px, px);
      }
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [size, level]);

  return <canvas ref={canvas} style={{ width: size, height: size, display: "block" }} aria-label="Globe de Kairos" />;
}
