import { useEffect, useRef, useState } from "react";
import { api, type Snapshot, type Status } from "./api";

const EMPTY: Snapshot = {
  configured: false, worker: "stopped", assistant: "Kairos", owner_title: "",
  status: "offline", text: "", level: 0, transcript: [],
};

/** Live state of the assistant over a WebSocket, with the audio level kept in a ref (60 fps reads). */
export function useLive() {
  const [snap, setSnap] = useState<Snapshot>(EMPTY);
  const level = useRef(0);

  useEffect(() => {
    let socket: WebSocket | undefined;
    let closed = false;
    let retry: number | undefined;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      socket = new WebSocket(`${proto}://${location.host}/ws`);
      socket.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.kind === "snapshot") {
          level.current = msg.level ?? 0;
          setSnap(msg);
          return;
        }
        if (msg.kind === "level") {
          level.current = msg.value ?? 0;
          return;
        }
        setSnap((s) => {
          const next: Snapshot = { ...s, status: (msg.status as Status) ?? s.status };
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
    api.state().then(setSnap).catch(() => undefined);
    return () => {
      closed = true;
      window.clearTimeout(retry);
      socket?.close();
    };
  }, []);

  return { snap, setSnap, level };
}
