import { useEffect, useState } from "react";
import { api, playClips, type Result, type SetupData, type Voice } from "./api";
import { ConnectionsPanel, type Notice } from "./Integrations";

const STEPS = ["Cerveau", "Voix", "Oreilles", "Vous", "Connexions", "Vérification"];
export const CONNECTIONS_STEP = 4;
const MODELS = [
  ["claude-haiku-5-5", "Haiku 5.5 — le plus rapide"],
  ["claude-sonnet-5-5", "Sonnet 5.5 — équilibré"],
  ["claude-opus-5-5", "Opus 5.5 — très puissant"],
  ["claude-fable-5-1", "Fable 5.1 — le plus puissant, pour les tâches denses"],
];

interface Props {
  onDone: () => void;
  onCancel?: () => void;
  initialStep?: number;
  notice?: Notice | null;
}

function ResultLine({ r }: { r?: Result | null }) {
  if (!r) return null;
  return <div className={`result ${r.ok ? "ok" : "bad"}`}>{r.ok ? "✓" : "✗"} {r.detail}</div>;
}

function Secret({ name, label, data, values, onChange, hint }: {
  name: string; label: string; data: SetupData; values: Record<string, string>;
  onChange: (k: string, v: string) => void; hint?: string;
}) {
  const saved = data.secrets[name];
  return (
    <>
      <label>{label}</label>
      <input type="password" value={values[name] ?? ""} placeholder={saved?.set ? `Enregistrée (${saved.hint}) — laisser vide pour garder` : ""}
             onChange={(e) => onChange(name, e.target.value)} autoComplete="off" />
      {hint && <div className="hint">{hint}</div>}
    </>
  );
}

function ModelSelect({ name, values, set, fallback }: { name: string; values: Record<string, string>; set: (k: string, v: string) => void; fallback: string }) {
  return (
    <select value={values[name] || fallback} onChange={(e) => set(name, e.target.value)}>
      {MODELS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
  );
}

export function Setup({ onDone, onCancel, initialStep = 0, notice }: Props) {
  const [data, setData] = useState<SetupData | null>(null);
  const [step, setStep] = useState(initialStep);
  useEffect(() => { setStep(initialStep); }, [initialStep]);  // the HUD can ask for a given tab after mount
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [query, setQuery] = useState("");
  const [checks, setChecks] = useState<Record<string, Result | "…">>({});

  const reload = () => api.setup().then((d) => { setData(d); setValues((v) => ({ ...d.values, ...v })); });
  useEffect(() => { reload(); }, []);

  if (!data) return <div className="setup"><div className="card">Chargement…</div></div>;

  const set = (k: string, v: string) => setValues((s) => ({ ...s, [k]: v }));
  const changed = (keys: string[]) => Object.fromEntries(keys.filter((k) => values[k] !== undefined && values[k] !== "").map((k) => [k, values[k]]));

  const save = async (keys: string[]) => {
    setBusy(true);
    try {
      const r = await api.save(changed(keys));
      if (!r.ok) setResult({ ok: false, detail: r.detail ?? "Échec de l'enregistrement" });
      await reload();
      return r.ok;
    } finally { setBusy(false); }
  };

  const run = async (fn: () => Promise<Result>) => {
    setBusy(true); setResult(null);
    try { const r = await fn(); setResult(r); return r; } finally { setBusy(false); }
  };

  const loadVoices = async (q = "") => {
    const r = await api.voices(q);
    if (r.ok && r.voices) setVoices(r.voices); else setResult(r);
  };

  const next = async (keys: string[]) => {
    if (await save(keys)) { setResult(null); setStep(step + 1); }
  };

  const runAllChecks = async () => {
    for (const name of ["claude_key", "claude_subscription", "elevenlabs", "whisper", "huggingface"]) {
      setChecks((c) => ({ ...c, [name]: "…" }));
      const r = await api.test(name);
      if (name === "elevenlabs") await playClips(r);
      setChecks((c) => ({ ...c, [name]: r }));
    }
  };

  const claudeKeys = ["CLAUDE_API_KEY", "CLAUDE_AUTH", "JARVIS_MODEL", "JARVIS_MODEL_ENGINEER", "JARVIS_MODEL_STRATEGIST", "JARVIS_MODEL_NAVIGATOR", "JARVIS_EFFORT", "OPENAI_API_KEY", "GEMINI_API_KEY"];
  const voiceKeys = ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_VOICE_ID_FR", "ELEVENLABS_VOICE_ID_EN", "ELEVENLABS_MODEL", "VOICE_ENERGY"];
  const earKeys = ["HEARING", "WHISPER_MODEL", "FASTER_WHISPER_MODEL"];
  const youKeys = ["ASSISTANT_NAME", "OWNER_NAME", "OWNER_TITLE", "TIMEZONE", "CLAP_THRESHOLD", "HF_TOKEN"];
  const name = values.ASSISTANT_NAME || "Kairos";
  const voiceName = (id: string) => voices.find((v) => v.voice_id === id)?.name ?? (id ? `${id.slice(0, 8)}…` : "—");

  return (
    <div className="setup">
      <div className="setup-brand">{name.toUpperCase().split("").join(".")}.</div>
      <div className="steps">{STEPS.map((s, i) => <span key={s} className={i < step ? "done" : i === step ? "current" : ""} title={s} />)}</div>
      <div className="tabs">{STEPS.map((s, i) => <button key={s} className={`tab ${i === step ? "on" : ""}`} onClick={() => setStep(i)}>{s}</button>)}</div>
      {step === CONNECTIONS_STEP && (<>
        <ConnectionsPanel notice={notice} />
        <div className="actions">
          <button className="btn ghost" onClick={() => setStep(3)}>Retour</button>
          <button className="btn primary" onClick={() => setStep(5)}>Continuer</button>
        </div>
      </>)}
      {step !== CONNECTIONS_STEP && <div className="card">
        {step === 0 && (<>
          <h1>Le cerveau</h1>
          <p className="lead">Claude réfléchit pour {name}. Une clé API Claude, ou votre abonnement Claude : l'un des deux suffit, les deux donnent une sauvegarde automatique.</p>
          <Secret name="CLAUDE_API_KEY" label="Clé API Claude (Console)" data={data} values={values} onChange={set}
                  hint="platform.claude.com → API keys. Avec un abonnement Max, des crédits API mensuels sont inclus." />
          <label>Abonnement Claude (Pro / Max)</label>
          <div className="row">
            <span className={`result ${data.claude.loggedIn ? "ok" : ""}`} style={{ margin: 0 }}>
              {data.claude.loggedIn ? "✓ Connecté via Claude Code" : "Non connecté"}
            </span>
            <button className="btn" disabled={busy} onClick={() => run(api.claudeLogin).then(reload)}>
              {data.claude.loggedIn ? "Se reconnecter" : "Se connecter avec mon abonnement"}
            </button>
          </div>
          <div className="hint">Ouvre le navigateur pour vous identifier ; rien à copier. Usage personnel uniquement.</div>
          <label>Ordre d'utilisation</label>
          <select value={values.CLAUDE_AUTH || "key_then_subscription"} onChange={(e) => set("CLAUDE_AUTH", e.target.value)}>
            <option value="key_then_subscription">Clé API d'abord, abonnement en secours</option>
            <option value="key">Clé API uniquement</option>
            <option value="subscription">Abonnement uniquement</option>
          </select>
          <label>Conversation — répond en direct, doit être rapide</label>
          <ModelSelect name="JARVIS_MODEL" values={values} set={set} fallback="claude-haiku-5-5" />
          <label>Ingénieur — développement, analyses techniques, rédaction longue</label>
          <ModelSelect name="JARVIS_MODEL_ENGINEER" values={values} set={set} fallback="claude-opus-5-5" />
          <label>Stratège — tâches denses demandant une longue réflexion</label>
          <ModelSelect name="JARVIS_MODEL_STRATEGIST" values={values} set={set} fallback="claude-fable-5-1" />
          <label>Navigateur et mains — agit dans les sites web et les applications du Mac (vision)</label>
          <ModelSelect name="JARVIS_MODEL_NAVIGATOR" values={values} set={set} fallback="claude-sonnet-5-5" />
          <div className="hint">{name} juge la complexité de chaque demande et délègue aux spécialistes quand il le faut.</div>
          <details>
            <summary>Modèles d'appoint (optionnel) : OpenAI, Gemini</summary>
            <Secret name="OPENAI_API_KEY" label="Clé API OpenAI" data={data} values={values} onChange={set} />
            <Secret name="GEMINI_API_KEY" label="Clé API Gemini" data={data} values={values} onChange={set} />
            <div className="hint">Réservés à des tâches précises ; le cerveau reste Claude.</div>
          </details>
          <ResultLine r={result} />
          <div className="actions">
            {onCancel ? <button className="btn ghost" onClick={onCancel}>Annuler</button> : <span />}
            <button className="btn primary" disabled={busy} onClick={() => next(claudeKeys)}>Enregistrer et continuer</button>
          </div>
        </>)}

        {step === 1 && (<>
          <h1>La voix</h1>
          <p className="lead">Une voix native par langue : {name} passe de l'une à l'autre selon la langue que vous parlez, sans que cela s'entende.</p>
          <Secret name="ELEVENLABS_API_KEY" label="Clé API ElevenLabs" data={data} values={values} onChange={set}
                  hint="elevenlabs.io → Profil → API keys. Le plan Starter est nécessaire pour les voix de la bibliothèque." />
          <div className="chosen">
            <span>Français : <b>{voiceName(values.ELEVENLABS_VOICE_ID_FR || values.ELEVENLABS_VOICE_ID || "")}</b></span>
            <span>Anglais : <b>{voiceName(values.ELEVENLABS_VOICE_ID_EN || values.ELEVENLABS_VOICE_ID || "")}</b></span>
          </div>
          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn" disabled={busy} onClick={async () => { if (await save(["ELEVENLABS_API_KEY"])) loadVoices(); }}>Mes voix</button>
            <input type="text" placeholder="Rechercher dans la bibliothèque : butler, English gentleman, voix française calme…" value={query}
                   onChange={(e) => setQuery(e.target.value)} onKeyDown={async (e) => { if (e.key === "Enter") { if (await save(["ELEVENLABS_API_KEY"])) loadVoices(query); } }}
                   style={{ flex: 1 }} />
          </div>
          {voices.length > 0 && (
            <div className="voices">
              {voices.map((v) => {
                const isFr = values.ELEVENLABS_VOICE_ID_FR === v.voice_id, isEn = values.ELEVENLABS_VOICE_ID_EN === v.voice_id;
                return (
                  <div key={v.voice_id} className={`voice ${isFr ? "fr" : ""} ${isEn ? "en" : ""}`}>
                    {v.preview_url && <button className="play" aria-label="Écouter" onClick={() => new Audio(v.preview_url!).play()}>▶</button>}
                    <b>{v.name}</b><small>{v.meta}</small>
                    <div className="assign">
                      <button className={`btn small ${isFr ? "on" : ""}`} onClick={() => set("ELEVENLABS_VOICE_ID_FR", v.voice_id)}>Français</button>
                      <button className={`btn small ${isEn ? "on" : ""}`} onClick={() => set("ELEVENLABS_VOICE_ID_EN", v.voice_id)}>Anglais</button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          <label>Identifiant de la voix française</label>
          <input type="text" value={values.ELEVENLABS_VOICE_ID_FR || ""} onChange={(e) => set("ELEVENLABS_VOICE_ID_FR", e.target.value)} placeholder="Collez un identifiant, ou choisissez ci-dessus" />
          <label>Identifiant de la voix anglaise</label>
          <input type="text" value={values.ELEVENLABS_VOICE_ID_EN || ""} onChange={(e) => set("ELEVENLABS_VOICE_ID_EN", e.target.value)} placeholder="Vide : la voix française est utilisée aussi en anglais" />
          <label>Caractère de la voix</label>
          <select value={values.VOICE_ENERGY || "lively"} onChange={(e) => set("VOICE_ENERGY", e.target.value)}>
            <option value="lively">Dynamique — assuré, énergique, conseiller droit (recommandé)</option>
            <option value="balanced">Équilibré</option>
            <option value="calm">Posé — narrateur calme</option>
          </select>
          <label>Modèle vocal</label>
          <select value={values.ELEVENLABS_MODEL || "eleven_flash_v2_5"} onChange={(e) => set("ELEVENLABS_MODEL", e.target.value)}>
            <option value="eleven_flash_v2_5">Flash v2.5 — le plus rapide (recommandé)</option>
            <option value="eleven_turbo_v2_5">Turbo v2.5 — un peu plus naturel</option>
            <option value="eleven_multilingual_v2">Multilingual v2 — le plus naturel, plus lent</option>
          </select>
          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn" disabled={busy} onClick={async () => { if (await save(voiceKeys)) { const r = await run(() => api.test("elevenlabs")); await playClips(r); } }}>Écouter un essai dans les deux langues</button>
          </div>
          <ResultLine r={result} />
          <div className="actions">
            <button className="btn ghost" onClick={() => setStep(0)}>Retour</button>
            <button className="btn primary" disabled={busy} onClick={() => next(voiceKeys)}>Enregistrer et continuer</button>
          </div>
        </>)}

        {step === 2 && <Ears data={data} values={values} set={set} busy={busy} result={result} reload={reload}
                             onBack={() => setStep(1)} onNext={() => next(earKeys)} />}

        {step === 3 && (<>
          <h1>Vous</h1>
          <p className="lead">Comment l'assistant s'appelle, et comment il s'adresse à vous.</p>
          <label>Prénom de l'assistant (c'est aussi le mot qui le réveille)</label>
          <input type="text" value={values.ASSISTANT_NAME || ""} onChange={(e) => set("ASSISTANT_NAME", e.target.value)} placeholder="Kairos" />
          <label>Votre titre — utilisé dans presque chaque phrase</label>
          <input type="text" value={values.OWNER_TITLE || ""} onChange={(e) => set("OWNER_TITLE", e.target.value)} placeholder="Monsieur" />
          <label>Votre prénom (optionnel, utilisé de temps en temps)</label>
          <input type="text" value={values.OWNER_NAME || ""} onChange={(e) => set("OWNER_NAME", e.target.value)} />
          <label>Fuseau horaire</label>
          <input type="text" value={values.TIMEZONE || ""} onChange={(e) => set("TIMEZONE", e.target.value)} placeholder="Europe/Paris" />
          <label>Sensibilité aux claquements de mains (0 = désactivé, 9000 = normal)</label>
          <input type="text" value={values.CLAP_THRESHOLD || ""} onChange={(e) => set("CLAP_THRESHOLD", e.target.value)} placeholder="9000" />
          <details>
            <summary>Hugging Face (optionnel)</summary>
            <Secret name="HF_TOKEN" label="Jeton Hugging Face" data={data} values={values} onChange={set} hint="Accélère les téléchargements de modèles ; sinon inutile." />
          </details>
          <ResultLine r={result} />
          <div className="actions">
            <button className="btn ghost" onClick={() => setStep(2)}>Retour</button>
            <button className="btn primary" disabled={busy} onClick={() => next(youKeys)}>Enregistrer et continuer</button>
          </div>
        </>)}

        {step === 5 && (<>
          <h1>Vérification</h1>
          <p className="lead">Chaque service est testé en direct. Les tests Claude prennent quelques secondes ; l'essai vocal se joue dans le navigateur, en français puis en anglais.</p>
          <button className="btn" disabled={busy || Object.values(checks).includes("…")} onClick={runAllChecks}>Lancer les tests</button>
          <div className="checks">
            {[["claude_key", "Claude — clé API"], ["claude_subscription", "Claude — abonnement"], ["elevenlabs", "ElevenLabs — voix"],
              ["whisper", "Écoute"], ["huggingface", "Hugging Face"]].map(([k, label]) => {
              const r = checks[k];
              return (
                <div key={k} className="check">
                  <span>{label}</span>
                  <small style={{ color: r === "…" ? undefined : r?.ok ? "var(--ok)" : r ? "var(--bad)" : undefined }}>
                    {r === "…" ? "en cours…" : r ? `${r.ok ? "✓" : "✗"} ${r.detail}` : "—"}
                  </small>
                </div>
              );
            })}
          </div>
          <div className="actions">
            <button className="btn ghost" onClick={() => setStep(CONNECTIONS_STEP)}>Retour</button>
            <button className="btn primary" disabled={busy} onClick={async () => { await api.complete(); onDone(); }}>{data.configured ? "Enregistrer et revenir" : `Terminer et démarrer ${name}`}</button>
          </div>
        </>)}
      </div>}
    </div>
  );
}

function Ears({ data, values, set, busy, result, reload, onBack, onNext }: {
  data: SetupData; values: Record<string, string>; set: (k: string, v: string) => void; busy: boolean;
  result: Result | null; reload: () => Promise<void>; onBack: () => void; onNext: () => void;
}) {
  const [status, setStatus] = useState(data.whisper);
  const backend = values.HEARING || "auto";
  const usesMlx = backend === "mlx" || (backend === "auto" && data.hearing?.backend === "mlx");
  useEffect(() => {
    if (!status.downloading) return;
    const id = window.setInterval(async () => {
      const s = await api.whisperStatus();
      setStatus({ ...status, ...s });
      if (s.ready || !s.downloading) { window.clearInterval(id); reload(); }
    }, 2000);
    return () => window.clearInterval(id);
  }, [status.downloading]);

  return (<>
    <h1>Les oreilles</h1>
    <p className="lead">La reconnaissance vocale s'adapte à la machine : sur Mac Apple Silicon et sur tout ordinateur avec un processeur ou une carte graphique, elle tourne en local, sans rien envoyer sur internet. Sur un serveur sans moteur local, ElevenLabs Scribe prend le relais dans le cloud.</p>
    <label>Moteur</label>
    <select value={backend} onChange={(e) => set("HEARING", e.target.value)}>
      <option value="auto">Automatique — {data.hearing?.detail ?? "détection"} (recommandé)</option>
      <option value="mlx">Whisper local — Apple Silicon</option>
      <option value="faster">Whisper local — processeur / carte graphique (toute machine)</option>
      <option value="elevenlabs">ElevenLabs Scribe — cloud, avec la clé ElevenLabs</option>
    </select>
    {usesMlx && (<>
      <label>Modèle Whisper</label>
      <select value={values.WHISPER_MODEL || "mlx-community/whisper-large-v3-turbo-q4"} onChange={(e) => set("WHISPER_MODEL", e.target.value)}>
        <option value="mlx-community/whisper-large-v3-turbo-q4">Whisper large v3 turbo, 4 bits — 460 Mo, précis en français (recommandé)</option>
        <option value="mlx-community/whisper-large-v3-turbo">Whisper large v3 turbo — 1,6 Go, le plus précis</option>
        <option value="mlx-community/whisper-small-mlx">Whisper small — 480 Mo, plus léger, moins précis</option>
      </select>
      <div className="row" style={{ marginTop: 12 }}>
        <span className={`result ${status.ready ? "ok" : ""}`} style={{ margin: 0 }}>
          {status.ready ? "✓ Modèle présent" : status.downloading ? "Téléchargement en cours…" : "Modèle absent"}
        </span>
        {!status.ready && <button className="btn" disabled={busy || status.downloading} onClick={async () => { await api.save({ WHISPER_MODEL: values.WHISPER_MODEL || "mlx-community/whisper-large-v3-turbo-q4" }); await api.whisperDownload(); setStatus({ ...status, downloading: true }); }}>Télécharger</button>}
      </div>
    </>)}
    {backend === "faster" && (<>
      <label>Modèle Whisper (faster-whisper)</label>
      <input type="text" value={values.FASTER_WHISPER_MODEL || "turbo"} onChange={(e) => set("FASTER_WHISPER_MODEL", e.target.value)} />
      <div className="hint">« turbo » est rapide et précis ; « small » pour une petite machine. Téléchargé au premier démarrage.</div>
    </>)}
    <ResultLine r={result} />
    <div className="actions">
      <button className="btn ghost" onClick={onBack}>Retour</button>
      <button className="btn primary" disabled={busy} onClick={onNext}>Enregistrer et continuer</button>
    </div>
  </>);
}
