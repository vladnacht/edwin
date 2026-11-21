import { useEffect, useRef, useState } from "react";
import { api, type Resources, type Snapshot, type Status } from "./api";
import { Head } from "./head/Head";
import { useMotion } from "./prefs";
import type { SectionId } from "./Settings";
import type { VoiceTrack } from "./voice";

const STATE: Record<Status, string> = {
  offline: "À l'arrêt", idle: "En veille", listening: "Il vous écoute", hearing: "Il vous écoute",
  thinking: "Il réfléchit", answering: "Il réfléchit", speaking: "Il vous parle",
};
const FEED: Record<Status, string> = {
  offline: "à l'arrêt", idle: "en veille", listening: "à l'écoute", hearing: "à l'écoute",
  thinking: "réflexion", answering: "réflexion", speaking: "parole",
};
const MODES = { stopped: "Arrêté", standby: "En veille", awake: "Éveillé" };
/** The page's colour and rings follow the state too (styles.css, [data-state]). */
const FEED_STATE: Record<Status, string> = {
  offline: "offline", idle: "idle", listening: "listening", hearing: "listening", thinking: "thinking", answering: "thinking", speaking: "speaking",
};
const SHADES = ["var(--accent)", "var(--text)", "var(--accent-2)", "var(--accent-3)", "var(--dim)"];
export const mb = (value: number) => (value >= 1024 ? `${(value / 1024).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Go` : `${Math.round(value)} Mo`);

interface Props {
  snap: Snapshot;
  level: React.MutableRefObject<number>;
  voice: React.MutableRefObject<VoiceTrack>;
  onOpen: (section: SectionId) => void;
  refresh: () => void;
}

function useClock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 30000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

/** What he uses against what he may use, measured by the server and refreshed while the page is visible. */
export function useResources(every = 5000) {
  const [usage, setUsage] = useState<Resources | null>(null);
  useEffect(() => {
    const read = () => { if (!document.hidden) api.resources().then(setUsage).catch(() => undefined); };
    read();
    const timer = window.setInterval(read, every);
    return () => window.clearInterval(timer);
  }, [every]);
  return usage;
}

/** What keeps him from working, in his own words, with the way to the setting that fixes it. */
export function trouble(snap: Snapshot): { text: string; action: string; section: SectionId; ears: boolean } | null {
  if (!snap.configured) {
    return { text: "Je ne suis pas encore réglé : il me faut un cerveau, une voix et des oreilles avant de pouvoir vous répondre.",
             action: "Ouvrir les réglages", section: "cerveau", ears: false };
  }
  if (snap.worker === "crashed") {
    return { text: "Je n'ai pas réussi à démarrer. Un de mes réglages ne fonctionne probablement plus.",
             action: "Vérifier les réglages", section: "verification", ears: false };
  }
  if ((snap.permissions ?? []).some((p) => p.id === "microphone" && !p.ok)) {
    return { text: "Je ne vous entends pas : l'accès au micro ne m'est pas accordé.", action: "Accorder le micro", section: "permissions", ears: true };
  }
  return null;
}

/** His reply, word by word: each word lights up as it arrives, then settles. */
function Words({ text }: { text: string }) {
  const words = text.trim().split(/\s+/).filter(Boolean);
  const from = Math.max(0, words.length - 44);  // a long reply keeps its last lines only
  return (
    <p className="words">
      {from > 0 && "… "}
      {words.slice(from).map((w, i) => <span key={from + i} className="w">{w} </span>)}
    </p>
  );
}

export function Home({ snap, level, voice, onOpen, refresh }: Props) {
  const now = useClock();
  const usage = useResources();
  const [motion] = useMotion();
  const [feed, setFeed] = useState<{ time: string; label: string }[]>([]);
  const lastLabel = useRef("");
  useEffect(() => {
    const label = FEED[snap.status];
    if (label === lastLabel.current) return;
    lastLabel.current = label;
    const time = new Date().toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    setFeed((f) => [{ time, label }, ...f].slice(0, 4));
  }, [snap.status]);

  const issue = trouble(snap);
  const running = snap.worker === "running";
  const name = snap.assistant || "Edwin";
  const title = snap.owner_title;
  const sys = snap.system;
  const status = snap.status;
  const quiet = status === "offline" || status === "idle";
  const asked = [...snap.transcript].reverse().find((t) => t.role === "user")?.text;
  const recent = snap.transcript.slice(-4);
  const stateLabel = issue ? (issue.ears ? "Il ne vous entend pas" : "Quelque chose manque") : STATE[status].replace(/^Il /, `${name} `);

  return (
    <div className={`home ${quiet ? "quiet" : ""} ${issue ? "troubled" : ""} ${motion !== "anime" ? "still" : ""}`} data-state={issue ? "troubled" : FEED_STATE[status]}>
      <header className="home-top">
        <div className="left">
          <div className="wordmark">{name.toUpperCase()}</div>
          <div className={`chip ${issue ? "bad" : ""}`}>
            <span className={`dot ${issue ? "bad" : quiet ? "off" : "live"}`} aria-hidden="true" />
            <span>{stateLabel}</span>
          </div>
          {snap.tagline && <span className="tagline">{snap.tagline}</span>}
        </div>
        <div className="right">
          <span className="figure">
            {now.toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" })} · {now.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}
          </span>
          {snap.configured && (running
            ? <button className="btn" onClick={() => api.workerStop().then(refresh)}>Arrêter</button>
            : <button className="btn" onClick={() => api.workerStart().then(refresh)}>Démarrer</button>)}
          <button className="btn" onClick={() => onOpen("overview")}>Réglages</button>
        </div>
      </header>

      <div className="home-body">
        <aside className="home-side">
          {recent.length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>Derniers échanges</h2></div>
              <div className="exchange">
                {recent.map((t, i) => (
                  <p key={i} className={t.role === "assistant" ? "him" : ""}>
                    <span className="who">{t.role === "assistant" ? name.toUpperCase() : "VOUS"}</span>{t.text}
                  </p>
                ))}
              </div>
            </section>
          )}
          <section className="panel">
            <div className="panel-head"><h2>Ses systèmes</h2></div>
            <Line label="Cerveau" value={sys?.brain} on={running} />
            <Line label="Ingénieur" value={sys?.engineer} on={running} />
            <Line label="Stratège" value={sys?.strategist} on={running} />
            <Line label="Mains" value={sys?.navigator} on={running} />
            <Line label="Navigateur web" value={sys?.browser} on={running && sys?.browser !== "non installé"} />
            <Line label="Oreilles" value={sys?.hearing} on={running} />
            <Line label="Voix" value={sys?.voice} on={running} />
          </section>
          {feed.length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>Activité</h2></div>
              {feed.map((f, i) => (
                <div key={f.time + i} className="feed" style={{ opacity: 1 - i * 0.18 }}>
                  <span className="figure">{f.time}</span><span>{f.label}</span>
                </div>
              ))}
            </section>
          )}
        </aside>

        <main className="stage">
          <div className="bust">
            <div className="rings" aria-hidden="true">
              <i className="r1" /><i className="r2" />
              <svg width="760" height="760" viewBox="0 0 760 760"><circle cx="380" cy="380" r="374" fill="none" stroke="var(--line-strong)" strokeWidth="7" strokeDasharray="1 12.05" /></svg>
              <i className="r3" /><i className="r4" /><i className="r5" />
            </div>
            <Head status={status} level={level} voice={voice} motion={motion} trouble={issue ? (issue.ears ? "ears" : "all") : null}
                  label={`Le visage de ${name} : ${stateLabel.toLowerCase()}`} interactive />
          </div>
          <div className="said" aria-live="polite">
            {issue ? (<>
              <div className="mono label-bad">{name} vous l'écrit</div>
              <p className="words">{issue.text}</p>
              <div className="buttons">
                <button className="btn primary" onClick={() => onOpen(issue.section)}>{issue.action}</button>
                <button className="btn" onClick={refresh}>Revérifier</button>
              </div>
            </>) : status === "hearing" || status === "thinking" ? (
              snap.text ? <p className="words dim"><span className="mono">Vous</span><br />« {snap.text} »</p> : null
            ) : status === "answering" || status === "speaking" ? (<>
              {asked && <p className="heard"><span className="mono">Vous</span>« {asked} »</p>}
              {snap.text && <Words text={snap.text} />}
            </>) : status === "listening" ? (
              <p className="words dim">Parlez, il vous écoute.</p>
            ) : status === "idle" ? (
              <p className="words dim">Dites « {name} », ou frappez deux fois dans vos mains.</p>
            ) : (<>
              <p className="words dim">Je suis à l'arrêt{title ? `, ${title}` : ""}.</p>
              <div className="buttons"><button className="btn primary" onClick={() => api.workerStart().then(refresh)}>Démarrer {name}</button></div>
            </>)}
          </div>
        </main>

        <aside className="home-side">
          <section className="panel">
            <div className="panel-head">
              <h2>Ce qu'il consomme</h2>
              <span className="figure" style={{ color: usage && usage.total_mb > usage.budget_mb ? "var(--alert)" : usage?.mode === "awake" ? "var(--accent)" : "var(--text-2)" }}>{usage ? MODES[usage.mode] : "…"}</span>
            </div>
            {usage ? (<>
              <div className="usage-total"><b>{mb(usage.total_mb)}</b><span>sur {mb(usage.budget_mb)} de budget</span></div>
              <div className="bar" aria-hidden="true">
                {usage.parts.map((p, i) => <span key={p.id} style={{ width: `${Math.min(100, (p.mb / usage.budget_mb) * 100)}%`, background: SHADES[i % SHADES.length] }} />)}
                <span className="rest" />
              </div>
              {usage.parts.map((p, i) => (
                <div key={p.id} className="line-row">
                  <span className="swatch" style={{ background: SHADES[i % SHADES.length] }} aria-hidden="true" />
                  <span className="name">{p.label}</span>
                  <span className="figure" style={p.state === "over" ? { color: "var(--alert)" } : undefined}>{p.budget_mb ? `${mb(p.mb)} sur ${mb(p.budget_mb)}` : mb(p.mb)}</span>
                </div>
              ))}
              {usage.local_model_mb != null && (
                <div className="line-row"><span className="name" style={{ color: "var(--text-2)" }}>Modèle local, hors budget</span><span className="figure">{mb(usage.local_model_mb)}</span></div>
              )}
              <div className="line-row"><span className="name" style={{ color: "var(--text-2)" }}>Processeur</span><span className="figure">{usage.cpu.toLocaleString("fr-FR")} %</span></div>
            </>) : <div className="hint">Mesure en cours…</div>}
          </section>
          {(snap.integrations ?? []).length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>Connexions</h2></div>
              {(snap.integrations ?? []).map((c) => (
                <div key={c.id} className="line-row">
                  <span className={`dot ${c.connected ? "" : "off"}`} aria-hidden="true" />
                  <span className="name">{c.label}</span>
                  {c.connected ? <span className="value">{c.account || "connecté"}</span>
                    : c.configured && c.id !== "imessage" && c.id !== "discord" ? <a className="btn" href={`/oauth/${c.id}/start`}>Connecter</a>
                    : <button className="btn" onClick={() => onOpen("connexions")}>Configurer</button>}
                </div>
              ))}
            </section>
          )}
          {(snap.permissions ?? []).length > 0 && (
            <section className="panel">
              <div className="panel-head"><h2>Permissions du système</h2></div>
              {(snap.permissions ?? []).map((p) => (
                <div key={p.id} className="line-row">
                  <span className={`dot ${p.ok ? "" : "bad"}`} aria-hidden="true" />
                  <span className="name">{p.label}</span>
                  {p.ok ? <span className="value">accordée</span> : <button className="btn" onClick={() => onOpen("permissions")}>Accorder</button>}
                </div>
              ))}
            </section>
          )}
        </aside>
      </div>

      <footer className="home-bottom">
        <div>{title ? `À votre service, ${title}.` : ""}</div>
        <div>{running && !issue ? `On lui parle, on ne lui écrit pas : dites « ${name} ».` : ""}</div>
      </footer>
    </div>
  );
}

function Line({ label, value, on }: { label: string; value?: string; on: boolean }) {
  return (
    <div className="line-row">
      <span className={`dot ${on ? "" : "off"}`} aria-hidden="true" />
      <span className="name">{label}</span>
      <span className="value" title={value}>{value ?? "—"}</span>
    </div>
  );
}
