import { useEffect, useRef, useState } from "react";
import { api, type Resources, type Snapshot, type Status } from "./api";
import { Orb } from "./Orb";
import { Wave } from "./Wave";

const LABELS: Record<Status, string> = {
  offline: "hors ligne",
  idle: "en veille",
  listening: "à l'écoute",
  hearing: "à l'écoute",
  thinking: "réflexion",
  answering: "réflexion",
  speaking: "parole",
};

interface Props {
  snap: Snapshot;
  level: React.MutableRefObject<number>;
  onSettings: () => void;
  onIntegrations: () => void;
  refresh: () => void;
}

function useClock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

export function Hud({ snap, level, onSettings, onIntegrations, refresh }: Props) {
  const now = useClock();
  const [shown, setShown] = useState<{ text: string; kind: "heard" | "said" } | null>(null);
  const [feed, setFeed] = useState<{ time: string; label: string }[]>([]);
  const issue = trouble(snap, onSettings, onIntegrations);
  const [usage, setUsage] = useState<Resources | null>(null);
  useEffect(() => {  // what he uses against what he may use, refreshed while the page is visible
    const read = () => { if (!document.hidden) api.resources().then(setUsage).catch(() => {}); };
    read();
    const timer = setInterval(read, 5000);
    return () => clearInterval(timer);
  }, []);
  const lastLabel = useRef("");
  const fade = useRef<number | undefined>(undefined);

  // What is on the line under the globe: what he hears (dim) or what he says (bright), then it fades away.
  useEffect(() => {
    window.clearTimeout(fade.current);
    if (snap.status === "hearing" && snap.text) setShown({ text: snap.text, kind: "heard" });
    else if ((snap.status === "answering" || snap.status === "speaking") && snap.text) setShown({ text: snap.text, kind: "said" });
    else if (snap.status === "idle" || snap.status === "offline") fade.current = window.setTimeout(() => setShown(null), 4000);
  }, [snap.status, snap.text]);

  useEffect(() => {
    const label = LABELS[snap.status];
    if (label === lastLabel.current) return;
    lastLabel.current = label;
    const time = new Date().toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    setFeed((f) => [{ time, label }, ...f].slice(0, 4));
  }, [snap.status]);

  const running = snap.worker === "running";
  const size = Math.min(520, window.innerWidth - 48, window.innerHeight * 0.58);
  const sys = snap.system;
  const wordmark = `${snap.assistant.toUpperCase().split("").join(".")}.`;

  return (
    <div className={`hud status-${snap.status}`}>
      <div className="frame" aria-hidden="true" />
      <div className="scanline" aria-hidden="true" />

      <header className="hud-top">
        <div className="wordmark">
          <div className="name">{wordmark}</div>
          <div className="tagline">{snap.tagline || "Assistant personnel"}</div>
        </div>
        <div className="clock">
          <div className="time">{now.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</div>
          <div className="date">{now.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" })}</div>
        </div>
      </header>

      <aside className="panel left">
        <div className="panel-title">Systèmes</div>
        <Readout label="Cerveau" value={sys?.brain ?? "—"} on={running} />
        <Readout label="Ingénieur" value={sys?.engineer ?? "—"} on={running} />
        <Readout label="Stratège" value={sys?.strategist ?? "—"} on={running} />
        <Readout label="Navigateur · Mains" value={sys?.navigator ?? "—"} on={running} />
        <Readout label="Navigateur web" value={sys?.browser ?? "—"} on={running && sys?.browser !== "non installé"} />
        <Readout label="Oreilles" value={sys?.hearing ?? "—"} on={running} />
        <Readout label="Voix" value={sys?.voice ?? "—"} on={running} />
        <div className="panel-title" style={{ marginTop: 18 }}>Ressources</div>
        <Readout label={`Mémoire · ${MODES[usage?.mode ?? "stopped"]}`} on={!!usage && usage.total_mb < usage.budget_mb}
                 value={usage ? `${mb(usage.total_mb)} sur ${mb(usage.budget_mb)} · processeur ${usage.cpu.toLocaleString("fr-FR")} %` : "—"} />
        {(usage?.parts ?? []).filter((p) => p.id !== "serveur").map((p) => (
          <Readout key={p.id} label={p.label} on={p.state === "ok"}
                   value={p.budget_mb ? `${mb(p.mb)} sur ${mb(p.budget_mb)}` : mb(p.mb)} />
        ))}
      </aside>

      <aside className="panel right">
        <div className="panel-title">Connexions</div>
        {(snap.integrations ?? []).map((i) => (
          <Readout
            key={i.id}
            label={i.label}
            value={i.connected ? i.account || "connecté" : i.configured ? "prêt à connecter" : "à configurer"}
            on={i.connected}
            action={
              i.connected ? null
              : i.id === "imessage" || i.id === "discord" ? <button className="mini" onClick={onIntegrations}>Configurer</button>
              : i.configured ? <a className="mini" href={`/oauth/${i.id}/start`}>Connecter</a>
              : <button className="mini" onClick={onIntegrations}>Configurer</button>
            }
          />
        ))}
        <div className="panel-title" style={{ marginTop: 18 }}>Permissions macOS</div>
        {(snap.permissions ?? []).map((p) => (
          <Readout key={p.id} label={p.label} value={p.ok ? "accordée" : "manquante"} on={p.ok}
                   action={p.ok ? null : <button className="mini" onClick={onIntegrations}>Accorder</button>} />
        ))}
        <div className="panel-title" style={{ marginTop: 18 }}>Activité</div>
        {feed.map((f, i) => (
          <div key={f.time + i} className="feed-row" style={{ opacity: 1 - i * 0.16 }}>
            <span className="feed-time">{f.time}</span>
            <span className="feed-label">{f.label}</span>
          </div>
        ))}
      </aside>

      <main className="center">
        <Orb status={snap.status} level={level} size={size} />
        <div className="state">{LABELS[snap.status]}</div>
        <Wave status={snap.status} level={level} width={Math.min(440, size)} />
        <div className={`line ${shown?.kind ?? ""} ${shown || issue ? "visible" : ""}`}>
          {shown?.text ?? issue?.text ?? (snap.status === "idle" ? `Dites « ${snap.assistant} », ou frappez deux fois dans vos mains.` : "")}
        </div>
        {issue && !shown && <button className="ctl primary" style={{ marginTop: 14 }} onClick={issue.open}>{issue.action}</button>}
      </main>

      <footer className="hud-bottom">
        <div className="owner">{snap.owner_title ? `À votre service, ${snap.owner_title}.` : ""}</div>
        <div className="controls">
          {running
            ? <button className="ctl" onClick={() => api.workerStop().then(refresh)}>■ Arrêter</button>
            : <button className="ctl primary" onClick={() => api.workerStart().then(refresh)}>▶ Démarrer</button>}
          <button className="ctl" onClick={onIntegrations}>⚡ Connexions</button>
          <button className="ctl" onClick={onSettings}>⚙ Réglages</button>
        </div>
      </footer>
      {snap.worker === "crashed" && <div className="alert">{snap.assistant} s'est arrêté de façon inattendue — voir data/logs/jarvis.log</div>}
    </div>
  );
}

/** What keeps him from working, in his own words, with the way to the setting that fixes it. */
function trouble(snap: Snapshot, onSettings: () => void, onIntegrations: () => void): { text: string; action: string; open: () => void } | null {
  if (!snap.configured) {
    return { text: "Je ne suis pas encore réglé : il me faut un cerveau, une voix et des oreilles avant de pouvoir vous répondre.",
             action: "Ouvrir les réglages", open: onSettings };
  }
  if (snap.worker === "crashed") {
    return { text: "Je n'ai pas réussi à démarrer. Un de mes réglages ne fonctionne probablement plus.", action: "Vérifier les réglages", open: onSettings };
  }
  const microphone = (snap.permissions ?? []).find((p) => p.id === "microphone" && !p.ok);
  if (microphone) {
    return { text: "Je ne vous entends pas : l'accès au micro ne m'est pas accordé.", action: "Accorder le micro", open: onIntegrations };
  }
  return null;
}

const MODES = { stopped: "arrêté", standby: "en veille", awake: "éveillé" };
const mb = (value: number) => (value >= 1024 ? `${(value / 1024).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Go` : `${Math.round(value)} Mo`);

function Readout({ label, value, on, action }: { label: string; value: string; on: boolean; action?: React.ReactNode }) {
  return (
    <div className="readout">
      <span className={`led ${on ? "on" : ""}`} style={{ marginTop: 7 }} aria-hidden="true" />
      <div className="readout-text">
        <div className="readout-label">{label}</div>
        <div className="readout-value" title={value}>{value}</div>
      </div>
      {action}
    </div>
  );
}
