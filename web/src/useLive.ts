import { useEffect, useRef, useState } from "react";
import { api, type Snapshot, type Status } from "./api";
import { VoiceTrack } from "./voice";

const EMPTY: Snapshot = {
  configured: false, worker: "stopped", assistant: "", owner_title: "",
  status: "offline", text: "", level: 0, transcript: [],
};

/**
 * Live state of the assistant over a WebSocket. The audio level is kept in a ref (read at every frame) and so
 * are the lip cues of his voice. The status shown is « speaking » exactly while his voice is heard: the server's
 * own status says « answering » again whenever more of the reply's text arrives, even mid-sentence.
 */
export function useLive() {
  const [snap, setSnap] = useState<Snapshot>(EMPTY);
  const [ready, setReady] = useState(false);  // false until the server has said what the real state is
  const [talking, setTalking] = useState(false);
  const level = useRef(0);
  const voice = useRef(new VoiceTrack());
  const quiet = useRef<Status>("offline");  // the server's last status other than « speaking »
  const answered = useRef(false);  // the live link has given a first state

  useEffect(() => {
    let socket: WebSocket | undefined;
    let closed = false;
    let retry: number | undefined;
    let turn: number | undefined;

    /** Talking on while the voice is heard, off after it, with one timer for the next change. */
    const follow = () => {
      window.clearTimeout(turn);
      const now = performance.now(), v = voice.current, on = v.speaking(now);
      setTalking(on);
      const next = on ? v.end() + 400 - now : v.start() - 30 - now;
      if (Number.isFinite(next) && next > 0) turn = window.setTimeout(follow, next);
    };

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      socket = new WebSocket(`${proto}://${location.host}/ws`);
      socket.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.kind === "voice") {
          voice.current.add(msg);
          follow();
          return;
        }
        if (msg.kind === "snapshot") {
          level.current = msg.level ?? 0;
          if (msg.status && msg.status !== "speaking") quiet.current = msg.status;
          setSnap((s) => ({ ...s, ...msg }));  // the basics come first, the slower checks complete them
          setReady(true);
          answered.current = true;
          return;
        }
        if (msg.kind === "level") {
          level.current = msg.value ?? 0;
          return;
        }
        const status = msg.status as Status | undefined;
        if (status && status !== "speaking" && status !== "answering") {
          voice.current.stop();  // a new turn, his voice cut by the owner, or back to listening: the mouth closes
          follow();
        }
        if (status && status !== "speaking") quiet.current = status;
        setSnap((s) => {
          const next: Snapshot = { ...s, status: status ?? s.status };
          if (msg.text != null) next.text = msg.text;
          if (msg.kind === "thinking" && msg.text) next.transcript = [...s.transcript, { role: "user" as const, text: String(msg.text) }].slice(-40);
          if (msg.kind === "idle") {
            next.text = "";
            level.current = 0;
            if (msg.reply) next.transcript = [...s.transcript, { role: "assistant" as const, text: String(msg.reply) }].slice(-40);
          }
          return next;
        });
      };
      socket.onclose = () => {
        if (!closed) retry = window.setTimeout(connect, 1500);
      };
    };
    connect();
    // The live link answers at once with the basics. Asking for the full state as well, right now, would only
    // slow that first answer down (after a start the full state takes seconds); it is the fallback if the
    // live link has said nothing after two seconds.
    const fallback = window.setTimeout(() => {
      if (!answered.current) api.state().then((state) => { setSnap(state); setReady(true); }).catch(() => undefined);
    }, 2000);
    return () => {
      closed = true;
      window.clearTimeout(fallback);
      window.clearTimeout(retry);
      window.clearTimeout(turn);
      socket?.close();
    };
  }, []);

  // Without cues (a worker that does not send them), the server's « speaking » is all there is.
  const status: Status = talking ? "speaking" : snap.status === "speaking" && voice.current.used ? quiet.current : snap.status;
  return { snap: status === snap.status ? snap : { ...snap, status }, setSnap, level, voice, ready };
}
