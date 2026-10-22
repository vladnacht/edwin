import { useEffect, useState } from "react";
import { api, type Permission, type Provider, type SetupData } from "./api";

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

function IMessage({ setup }: { setup: SetupData }) {
  const [target, setTarget] = useState(setup.values.IMESSAGE_SSH_TARGET || "jarvis@localhost");
  const [handles, setHandles] = useState(setup.values.OWNER_HANDLES || "");
  const [status, setStatus] = useState<{ configured: boolean; connected: boolean; detail: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.imessageStatus().then(setStatus); }, []);

  const test = async () => {
    setBusy(true);
    try {
      await api.save({ IMESSAGE_SSH_TARGET: target, OWNER_HANDLES: handles, IMESSAGE_ENABLED: "true" });
      setStatus(await api.imessageStatus(true));
    } finally { setBusy(false); }
  };

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h1 style={{ margin: 0 }}>iMessage</h1>
        <span className={`result ${status?.connected ? "ok" : ""}`} style={{ margin: 0 }}>
          {status ? (status.connected ? "✓ Connecté" : status.detail) : "Vérification…"}
        </span>
      </div>
      <p className="lead" style={{ marginTop: 10 }}>
        Parler avec l'assistant depuis votre iPhone (texte et mémos vocaux), recevoir le point du matin et les alertes. L'assistant a son propre identifiant Apple, dans un second compte macOS, que cette page pilote. macOS uniquement.
      </p>
      <details open={!status?.connected}>
        <summary>Mise en place — une fois, sur ce Mac</summary>
        <ol className="hint" style={{ margin: "8px 0 0 18px", padding: 0 }}>
          <li>Créez un identifiant Apple pour l'assistant (une adresse e-mail libre suffit).</li>
          <li>Réglages Système → Utilisateurs et groupes : ajoutez un utilisateur standard <b>jarvis</b>. Ouvrez une session avec lui, connectez Messages à cet identifiant Apple, et envoyez-vous un message test.</li>
          <li>Dans la session <b>jarvis</b>, installez l'outil de messagerie : <code>brew install steipete/tap/imsg</code>.</li>
          <li>Réglages Système → Général → Partage → Connexion à distance : activée pour <b>jarvis</b>, avec « Autoriser l'accès complet au disque ».</li>
          <li>De retour sur votre session, dans le Terminal : <code>ssh-copy-id {target}</code> (mot de passe de jarvis demandé une fois).</li>
          <li>Renseignez ci-dessous votre numéro et votre adresse Apple ID, puis « Tester ».</li>
        </ol>
      </details>
      <label>Compte de l'assistant (SSH)</label>
      <input type="text" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="jarvis@localhost" />
      <label>Vos identifiants iMessage — seuls ceux-ci peuvent lui parler (numéro, e-mail ; séparés par des virgules)</label>
      <input type="text" value={handles} onChange={(e) => setHandles(e.target.value)} placeholder="+33612345678, vous@icloud.com" />
      <div className="row" style={{ marginTop: 12 }}>
        <button className="btn primary" disabled={busy} onClick={test}>{busy ? "Test en cours…" : "Enregistrer et tester"}</button>
      </div>
    </div>
  );
}

const OS_LABEL: Record<string, string> = { Darwin: "macOS", Windows: "Windows", Linux: "Linux" };

function Permissions() {
  const [data, setData] = useState<{ os: string; app: string; permissions: Permission[] } | null>(null);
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
