import { useEffect, useState } from "react";
import { api, type Autostart as AutostartData, type IMessageStatus, type PermissionsData, type Provider, type Result, type SetupData } from "./api";

export interface Notice {
  kind: "ok" | "bad";
  text: string;
}

const ABOUT: Record<string, { what: string; where: string; steps: string[] }> = {
  google: {
    what: "Gmail et Agenda : lire et trier vos mails, préparer des réponses, annoncer vos rendez-vous, repérer paiements échoués et abonnements.",
    where: "https://console.cloud.google.com/apis/credentials",
    steps: [
      "Créez un projet, activez les API « Gmail API » et « Google Calendar API ».",
      "Écran de consentement OAuth : type Externe, statut Test, ajoutez votre adresse Gmail comme utilisateur test.",
      "Identifiants → Créer → ID client OAuth → Application Web, avec l'URI de redirection ci-dessous.",
    ],
  },
  github: {
    what: "Déploiements et tickets : suivre vos workflows, être prévenu quand un déploiement échoue, lire les issues.",
    where: "https://github.com/settings/developers",
    steps: [
      "OAuth Apps → New OAuth App.",
      "Homepage URL : http://127.0.0.1:8787 ; Authorization callback URL : l'URI de redirection ci-dessous.",
      "Generate a new client secret.",
    ],
  },
  notion: {
    what: "Vos pages et bases Notion : chercher, lire, ajouter des notes et des tâches.",
    where: "https://www.notion.so/my-integrations",
    steps: [
      "New integration → type Public.",
      "Redirect URI : l'URI de redirection ci-dessous. Les autres champs (site, politique) peuvent pointer vers http://127.0.0.1:8787.",
      "Copiez l'OAuth client ID et l'OAuth client secret.",
    ],
  },
};

/** Everything that links the assistant to the outside world, shown inside the settings page. */
export function ConnectionsPanel({ notice }: { notice?: Notice | null }) {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [setup, setSetup] = useState<SetupData | null>(null);
  const [creds, setCreds] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState<string | null>(null);

  const load = () => Promise.all([api.integrations(), api.setup()]).then(([i, s]) => { setProviders(i.providers); setSetup(s); });
  useEffect(() => { load(); }, []);

  const saveCreds = async (id: string) => {
    const P = id.toUpperCase();
    const values: Record<string, string> = {};
    if (creds[`${P}_CLIENT_ID`]) values[`${P}_CLIENT_ID`] = creds[`${P}_CLIENT_ID`];
    if (creds[`${P}_CLIENT_SECRET`]) values[`${P}_CLIENT_SECRET`] = creds[`${P}_CLIENT_SECRET`];
    setSaving(id);
    try { await api.save(values); await load(); } finally { setSaving(null); }
  };

  const disconnect = async (id: string) => {
    await api.disconnect(id);
    await load();
  };

  return (
    <>
      {notice && <div className={`result ${notice.kind}`} style={{ marginBottom: 14 }}>{notice.kind === "ok" ? "✓" : "✗"} {notice.text}</div>}
      <Permissions />
      <Autostart name={setup?.values.ASSISTANT_NAME || "Edwin"} />
      {!providers && <div className="card" style={{ marginBottom: 16 }}>Chargement…</div>}
      {providers?.map((p) => {
        const about = ABOUT[p.id];
        const P = p.id.toUpperCase();
        const secret = setup?.secrets[`${P}_CLIENT_SECRET`];
        const idValue = creds[`${P}_CLIENT_ID`] ?? setup?.values[`${P}_CLIENT_ID`] ?? "";
        return (
          <div className="card" key={p.id} style={{ marginBottom: 16 }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h1 style={{ margin: 0 }}>{p.label}</h1>
              <span className={`result ${p.connected ? "ok" : ""}`} style={{ margin: 0 }}>
                {p.connected ? `✓ Connecté — ${p.account}` : p.configured ? "Prêt à connecter" : "Application non enregistrée"}
              </span>
            </div>
            <p className="lead" style={{ marginTop: 10 }}>{about.what}</p>
            <div className="row">
              {p.configured && !p.connected && <a className="btn primary" href={`/oauth/${p.id}/start`}>Connecter {p.label}</a>}
              {p.connected && <a className="btn" href={`/oauth/${p.id}/start`}>Reconnecter</a>}
              {p.connected && <button className="btn ghost" onClick={() => disconnect(p.id)}>Déconnecter</button>}
            </div>
            <details open={!p.configured}>
              <summary>Identifiants de l'application — à faire une fois, par l'éditeur</summary>
              <div className="hint" style={{ marginTop: 8 }}>
                Sur <a href={about.where} target="_blank" rel="noreferrer" style={{ color: "var(--cyan)" }}>{about.where.replace("https://", "")}</a> :
                <ol style={{ margin: "6px 0 0 18px", padding: 0 }}>{about.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
              </div>
              <label>URI de redirection à déclarer</label>
              <input type="text" readOnly value={p.redirect_uri} onFocus={(e) => e.currentTarget.select()} />
              <label>Client ID</label>
              <input type="text" value={idValue} onChange={(e) => setCreds((c) => ({ ...c, [`${P}_CLIENT_ID`]: e.target.value }))} autoComplete="off" />
              <label>Client secret</label>
              <input type="password" value={creds[`${P}_CLIENT_SECRET`] ?? ""} autoComplete="off"
                     placeholder={secret?.set ? `Enregistré (${secret.hint}) — laisser vide pour garder` : ""}
                     onChange={(e) => setCreds((c) => ({ ...c, [`${P}_CLIENT_SECRET`]: e.target.value }))} />
              <div className="row" style={{ marginTop: 12 }}>
                <button className="btn" disabled={saving === p.id} onClick={() => saveCreds(p.id)}>Enregistrer les identifiants</button>
              </div>
            </details>
          </div>
        );
      })}
      {setup && <IMessage setup={setup} />}
    </>
  );
}

const ALERTS = [
  { key: "ALERTS_DEPLOYS", label: "Déploiements", detail: "Une exécution GitHub Actions (déploiement, CI) qui vient d'échouer, avec le lien." },
  { key: "ALERTS_MAIL", label: "Mails importants", detail: "Un nouveau mail non lu marqué important dans la boîte principale (expéditeur et objet)." },
  { key: "ALERTS_MEETINGS", label: "Réunions", detail: "Dix minutes avant un événement de l'agenda, avec le lien Meet. Seule alerte envoyée entre 23 h et 7 h." },
] as const;

function IMessage({ setup }: { setup: SetupData }) {
  const [handles, setHandles] = useState(setup.values.OWNER_HANDLES || "");
  const [briefing, setBriefing] = useState(setup.values.BRIEFING_TIME ?? "08:00");
  const [alerts, setAlerts] = useState<Record<string, boolean>>(
    Object.fromEntries(ALERTS.map((a) => [a.key, (setup.values[a.key] ?? "true") !== "false"])),
  );
  const toggleAlert = async (key: string) => {
    const on = !alerts[key];
    setAlerts((a) => ({ ...a, [key]: on }));
    await api.save({ [key]: on ? "true" : "false" });
  };
  const [status, setStatus] = useState<IMessageStatus | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const refresh = (fresh = true) => api.imessageStatus(fresh).then(setStatus);
  useEffect(() => { refresh(false); }, []);
  useEffect(() => {
    if (!status?.installing) return;
    const id = window.setInterval(() => refresh(), 5000);
    return () => window.clearInterval(id);
  }, [status?.installing]);

  const run = async (name: string, fn: () => Promise<Result>, save = false) => {
    setBusy(name); setResult(null);
    try {
      if (save) await api.save({ OWNER_HANDLES: handles, BRIEFING_TIME: briefing });
      const r = await fn();
      setResult(r);
      await refresh();
    } finally { setBusy(null); }
  };

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h1 style={{ margin: 0 }}>iMessage</h1>
        <span className={`result ${status?.connected ? "ok" : ""}`} style={{ margin: 0 }}>
          {status ? (status.connected ? `✓ Connecté — ${status.account}` : status.detail) : "Vérification…"}
        </span>
      </div>
      <p className="lead" style={{ marginTop: 10 }}>
        Parler avec l'assistant depuis votre iPhone, dans votre fil « à moi-même » de Messages (texte et mémos vocaux), recevoir le point du matin et les alertes. Il utilise votre compte déjà connecté sur ce Mac et ne lit que ce fil. macOS uniquement.
      </p>
      <div className="checks">
        {status?.steps?.map((s) => (
          <div key={s.id} className="check" style={{ alignItems: "center" }}>
            <span>{s.label}</span>
            <span className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
              <small style={{ color: s.ok ? "var(--ok)" : "var(--bad)" }}>{s.ok ? "✓" : "✗"} {s.detail}</small>
              {!s.ok && s.id === "tool" && <button className="btn small" disabled={!!busy || status.installing} onClick={() => run("install", api.imessageInstall)}>{status.installing ? "Installation…" : "Installer"}</button>}
              {!s.ok && s.id === "disk" && <button className="btn small" onClick={() => api.openPermission("fulldisk")}>Accorder</button>}
            </span>
          </div>
        ))}
      </div>
      <label>Votre numéro ou votre adresse Apple ID (tel qu'il apparaît dans Messages ; plusieurs, séparés par des virgules)</label>
      <input type="text" value={handles} onChange={(e) => setHandles(e.target.value)} placeholder="+33612345678, vous@icloud.com" />
      <label>Point du matin par iMessage, jours ouvrables (vide = désactivé)</label>
      <input type="text" value={briefing} onChange={(e) => setBriefing(e.target.value)} placeholder="08:00" style={{ width: 120 }} />
      <label>Alertes de sa propre initiative (vérifiées toutes les trois minutes)</label>
      <div className="checks">
        {ALERTS.map((a) => (
          <div key={a.key} className="check" style={{ alignItems: "center" }}>
            <span>
              {a.label}
              <div className="hint" style={{ marginTop: 2 }}>{a.detail}</div>
            </span>
            <button type="button" role="switch" aria-checked={alerts[a.key]} aria-label={a.label}
                    className={`switch ${alerts[a.key] ? "on" : ""}`} onClick={() => toggleAlert(a.key)}>
              <span className="knob" />
            </button>
          </div>
        ))}
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <button className="btn primary" disabled={!!busy} onClick={() => run("detect", api.imessageDetect, true)}>{busy === "detect" ? "Recherche…" : "Enregistrer et détecter le fil"}</button>
        <button className="btn" disabled={!!busy || !status?.steps?.every((s) => s.ok)} onClick={() => run("test", api.imessageTest)}>{busy === "test" ? "Envoi…" : "Envoyer un message test"}</button>
      </div>
      <ResultLineLocal r={result} />
      <div className="hint" style={{ marginTop: 10 }}>Après avoir accordé l'accès au disque, redémarrez l'assistant (■ puis ▶ sur la page principale) pour qu'il voie vos messages.</div>
    </div>
  );
}

function ResultLineLocal({ r }: { r: Result | null }) {
  if (!r) return null;
  return <div className={`result ${r.ok ? "ok" : "bad"}`}>{r.ok ? "✓" : "✗"} {r.detail}</div>;
}

const OS_LABEL: Record<string, string> = { Darwin: "macOS", Windows: "Windows", Linux: "Linux" };

function Permissions() {
  const [data, setData] = useState<PermissionsData | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.permissions().then(setData); }, []);
  const request = async () => {
    setBusy(true);
    try { setData(await api.requestPermissions()); } finally { setBusy(false); }
  };
  const allOk = data?.permissions.every((p) => p.ok);
  const os = data ? OS_LABEL[data.os] ?? data.os : "…";
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h1 style={{ margin: 0 }}>Permissions {os}</h1>
        <span className={`result ${allOk ? "ok" : ""}`} style={{ margin: 0 }}>
          {!data ? "Vérification…" : allOk ? "✓ Tout est accordé" : "Des permissions manquent"}
        </span>
      </div>
      <p className="lead" style={{ marginTop: 10 }}>
        Pour voir l'écran, cliquer et taper dans les applications, et écouter. {data?.os === "Darwin" ? <>macOS les attribue à l'application qui lance l'assistant : ici <b>{data.app}</b>.</> : <>Détecté : {os}.</>}
      </p>
      {data?.launchd && (
        <div className="hint" style={{ margin: "-8px 0 14px" }}>
          Lancé par launchd (démarrage automatique), l'assistant n'a aucune application au-dessus de lui : macOS attribue les permissions au binaire Python <code className="path">{data.binary}</code>, et ce qui a été accordé au Terminal ou à Claude ne compte pas pour lui. « Demander les permissions manquantes » déclenche les invites (écran, accessibilité, micro) ; pour l'accès complet au disque, qui n'en a pas, ajoutez ce fichier avec « + » dans le réglage (⌘⇧G pour coller son chemin), puis redémarrez l'assistant.
          <div className="row" style={{ marginTop: 6 }}>
            <button className="btn small" onClick={() => api.revealBinary()}>Révéler le binaire dans le Finder</button>
          </div>
        </div>
      )}
      <div className="checks">
        {data?.permissions.map((p) => (
          <div key={p.id} className="check" style={{ alignItems: "center" }}>
            <span>
              {p.label}
              {!p.ok && p.how && <div className="hint" style={{ marginTop: 2 }}>{p.how}</div>}
            </span>
            <span className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
              <small style={{ color: p.ok ? "var(--ok)" : "var(--bad)" }}>{p.ok ? "✓" : "✗"} {p.detail}</small>
              {!p.ok && p.pane && <button className="btn small" onClick={() => api.openPermission(p.id)}>Ouvrir le réglage</button>}
            </span>
          </div>
        ))}
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        {data?.os === "Darwin" && !allOk && (
          <button className="btn primary" disabled={busy} onClick={request}>{busy ? "Demande en cours…" : "Demander les permissions manquantes"}</button>
        )}
        <button className="btn" disabled={busy} onClick={() => api.permissions().then(setData)}>Revérifier</button>
      </div>
    </div>
  );
}

/** Start at login: a macOS LaunchAgent runs the web app (and so the assistant) without any terminal. */
function Autostart({ name }: { name: string }) {
  const [data, setData] = useState<AutostartData | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  useEffect(() => { api.autostart().then(setData); }, []);
  if (data && !data.available) return null;
  const toggle = async () => {
    if (!data) return;
    setBusy(true); setNotice(null);
    try {
      const r = data.installed ? await api.autostartDisable() : await api.autostartEnable();
      setNotice({ kind: r.ok ? "ok" : "bad", text: r.detail });
      setData(await api.autostart());
    } finally { setBusy(false); }
  };
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h1 style={{ margin: 0 }}>Démarrage</h1>
        <label className="switch">
          <input type="checkbox" checked={!!data?.installed} disabled={busy || !data} onChange={toggle} />
          <span className="track" aria-hidden="true" />
          <span>Lancer {name} à l'ouverture de session</span>
        </label>
      </div>
      <p className="lead" style={{ marginTop: 10 }}>
        launchd démarre l'interface et l'assistant dès que vous ouvrez votre session, sans fenêtre de terminal, et les relance s'ils s'arrêtent sur une erreur. En ligne de commande : <code>uv run edwin install</code> / <code>uninstall</code>.
      </p>
      {data?.installed && (
        <div className="hint">
          {data.launchd ? "Cette instance a été lancée par launchd." : "Un serveur lancé à la main tourne en ce moment : launchd prend le relais dès qu'il s'arrête."}
          {" "}Dans ce mode, macOS attribue les permissions au binaire Python (voir la carte Permissions). Journaux : data/logs/launchd.err.log.
        </div>
      )}
      {notice && <div className={`result ${notice.kind}`}>{notice.kind === "ok" ? "✓" : "✗"} {notice.text}</div>}
    </div>
  );
}
