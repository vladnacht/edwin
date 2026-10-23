import { useEffect, useRef } from "react";
import type { Status } from "./api";

interface Props {
  status: Status;
  level: React.MutableRefObject<number>;
  width?: number;
  height?: number;
}

/** A scrolling bar waveform of the audio level: the voice when speaking, the microphone when listening. */
export function Wave({ status, level, width = 440, height = 44 }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useRef({ status, history: new Array<number>(72).fill(0) });
  state.current.status = status;

  useEffect(() => {
    const cv = canvas.current!;
    const cx = cv.getContext("2d")!;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width = width * dpr;
    cv.height = height * dpr;
    cx.scale(dpr, dpr);
    let frame = 0;
    let last = 0;

    const draw = (now: number) => {
      const s = state.current;
      if (document.hidden) {
        frame = requestAnimationFrame(draw);
        return;
      }
      if (now - last > 40) {
        last = now;
        const active = s.status === "speaking" || s.status === "listening" || s.status === "hearing";
        s.history.push(active ? Math.min(1, level.current) : 0);
        s.history.shift();
      }
      cx.clearRect(0, 0, width, height);
      const n = s.history.length, bw = width / n, mid = height / 2;
      for (let i = 0; i < n; i++) {
        const v = s.history[i];
        const h = Math.max(1.5, v * (height - 4));
        cx.fillStyle = `rgba(94,200,255,${0.18 + v * 0.75})`;
        cx.fillRect(i * bw + 1, mid - h / 2, Math.max(1, bw - 2), h);
      }
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [width, height, level]);

  return <canvas ref={canvas} style={{ width, height, display: "block" }} aria-hidden="true" />;
}
