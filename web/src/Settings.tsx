import { useEffect, useState } from "react";
import { api, playClips, type Resources, type Result, type SetupData, type Snapshot, type Voice } from "./api";
import { Extensions } from "./Extensions";
import { Head } from "./head/Head";
import { Lessons } from "./Lessons";
import { mb, useResources } from "./Home";
import { Alerts, Connections, SystemPermissions, type Notice } from "./Integrations";
import { MOTIONS, useMotion } from "./prefs";

export type SectionId = "overview" | "cerveau" | "voix" | "oreilles" | "vous" | "connexions" | "extensions" | "alertes" | "ressources" | "permissions" | "verification";
type Part = Exclude<SectionId, "overview">;
const SECTIONS: { id: Part; label: string }[] = [
  { id: "cerveau", label: "Cerveau" }, { id: "voix", label: "Voix" }, { id: "oreilles", label: "Oreilles" }, { id: "vous", label: "Vous" },
  { id: "connexions", label: "Connexions" }, { id: "extensions", label: "Extensions" }, { id: "alertes", label: "Alertes" }, { id: "ressources", label: "Ressources et veille" },
  { id: "permissions", label: "Permissions" }, { id: "verification", label: "Vérification" },
];
const MODELS = [
  ["claude-haiku-5-5", "Haiku 5.5 — le plus rapide"],
  ["claude-sonnet-5-5", "Sonnet 5.5 — équilibré"],
  ["claude-opus-5-5", "Opus 5.5 — très puissant"],
  ["claude-fable-5-1", "Fable 5.1 — le plus puissant, pour les tâches denses"],
];
const SERVICE_CHECKS = [["elevenlabs", "ElevenLabs — voix"], ["whisper", "Écoute"], ["huggingface", "Hugging Face"]];
/** The brain that is chosen is the one that is tested. */
const checksFor = (local: boolean) => [
  ...(local ? [["local_model", "Modèle local — réponse et outils"]] : [["claude_key", "Claude — clé API"], ["claude_subscription", "Claude — abonnement"]]),
  ...SERVICE_CHECKS,
];
const isLocal = (values: Record<string, string>) => values.BRAIN === "local";
const BRAINS = [["claude", "Claude"], ["local", "Modèle local"]];
const ALERT_KEYS = ["ALERTS_DEPLOYS", "ALERTS_MAIL", "ALERTS_MEETINGS", "ALERTS_CALLS"];
const STANDBY = [60, 120, 300, 600, 1800];
const CLAUDE_KEYS = ["BRAIN", "LOCAL_MODEL_URL", "LOCAL_MODEL", "LOCAL_MODEL_KEY", "CLAUDE_API_KEY", "CLAUDE_AUTH", "JARVIS_MODEL", "JARVIS_MODEL_ENGINEER", "JARVIS_MODEL_STRATEGIST", "JARVIS_MODEL_NAVIGATOR", "JARVIS_EFFORT", "OPENAI_API_KEY", "GEMINI_API_KEY"];
const VOICE_KEYS = ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_VOICE_ID_FR", "ELEVENLABS_VOICE_ID_EN", "ELEVENLABS_MODEL", "VOICE_ENERGY"];
const EAR_KEYS = ["HEARING", "WHISPER_MODEL", "FASTER_WHISPER_MODEL"];
const YOU_KEYS = ["ASSISTANT_NAME", "OWNER_NAME", "OWNER_TITLE", "TIMEZONE", "CLAP_THRESHOLD", "HF_TOKEN"];

interface Props {
  snap: Snapshot;
  level: React.MutableRefObject<number>;
  initial: SectionId;
  notice?: Notice | null;
  onClose: () => void;
}

/** What one system is in right now: ready, to be set, or simply informative (null). */
interface State { ok: boolean | null; state: string; text: string }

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
      <label htmlFor={name}>{label}</label>
      <input id={name} type="password" value={values[name] ?? ""} placeholder={saved?.set ? `Enregistrée (${saved.hint}) — laisser vide pour garder` : ""}
             onChange={(e) => onChange(name, e.target.value)} autoComplete="off" />
      {hint && <div className="hint">{hint}</div>}
    </>
  );
}

function ModelSelect({ name, values, set, fallback }: { name: string; values: Record<string, string>; set: (k: string, v: string) => void; fallback: string }) {
  return (
    <select id={name} value={values[name] || fallback} onChange={(e) => set(name, e.target.value)}>
      {MODELS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
  );
}

const minutes = (seconds: number) => (seconds < 60 ? `${seconds} s` : `${(seconds / 60).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} min`);

export function Settings({ snap, level, initial, notice, onClose }: Props) {
  const [data, setData] = useState<SetupData | null>(null);
  const [section, setSection] = useState<SectionId>(initial);
  useEffect(() => { setSection(initial); }, [initial]);  // the home page can ask for a given section after mount
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [query, setQuery] = useState("");
  const [checks, setChecks] = useState<Record<string, Result | "…">>({});
  const [localModels, setLocalModels] = useState<string[]>([]);
  const usage = useResources();

  const reload = () => api.setup().then((d) => { setData(d); setValues((v) => ({ ...d.values, ...v })); });
  useEffect(() => { reload(); }, []);

  const name = values.ASSISTANT_NAME || snap.assistant || "Edwin";
  const go = (id: SectionId) => { setResult(null); setSection(id); window.scrollTo({ top: 0 }); };
  const top = (
    <header className="settings-top">
      <div className="left">
        <div className="wordmark">{name.toUpperCase()}</div>
        <span className="mono">Réglages{section !== "overview" ? ` / ${SECTIONS.find((s) => s.id === section)?.label}` : ""}</span>
      </div>
      <button className="btn primary" onClick={onClose}>Revenir à {name}</button>
    </header>
  );
  if (!data) return <div className="settings">{top}<div className="card">Chargement…</div></div>;

  const set = (k: string, v: string) => setValues((s) => ({ ...s, [k]: v }));
  const changed = (keys: string[]) => Object.fromEntries(keys.filter((k) => values[k] !== undefined && values[k] !== "").map((k) => [k, values[k]]));
  const save = async (keys: string[]) => {
    setBusy(true);
    try {
      const r = await api.save(changed(keys));
      setResult(r.ok ? { ok: true, detail: "Enregistré." } : { ok: false, detail: r.detail ?? "Échec de l'enregistrement" });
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
  const index = SECTIONS.findIndex((s) => s.id === section);
  const before = index > 0 ? SECTIONS[index - 1].id : "overview";
  const after = index >= 0 && index < SECTIONS.length - 1 ? SECTIONS[index + 1].id : "verification";
  const next = async (keys: string[]) => { if (await save(keys)) go(after); };
  const local = isLocal(values);
  const CHECKS = checksFor(local);
  const findLocalModels = async () => {
    const r = await run(() => api.localModels(values.LOCAL_MODEL_URL ?? ""));
    setLocalModels(r.models ?? []);
    if (r.models?.length && !values.LOCAL_MODEL) set("LOCAL_MODEL", r.models[0]);
  };
  const tryLocalModel = async () => { if (await save(CLAUDE_KEYS)) await run(() => api.test("local_model")); };
  const runAllChecks = async () => {
    for (const [id] of CHECKS) {
      setChecks((c) => ({ ...c, [id]: "…" }));
      const r = await api.test(id);
      if (id === "elevenlabs") await playClips(r);
      setChecks((c) => ({ ...c, [id]: r }));
    }
  };
  const voiceName = (id: string) => voices.find((v) => v.voice_id === id)?.name ?? (id ? `${id.slice(0, 8)}…` : "—");
  const states = systems(data, values, snap, usage, checks);
  /** Save and stay, go back, or save and go on: the same three buttons under every form. */
  const formActions = (keys: string[]) => (
    <div className="actions">
      <button className="btn ghost" onClick={() => go(before)}>Retour</button>
      <div className="row">
        <button className="btn" disabled={busy} onClick={() => save(keys)}>Enregistrer</button>
        <button className="btn primary" disabled={busy} onClick={() => next(keys)}>Enregistrer et continuer</button>
      </div>
    </div>
  );
  const walk = (
    <div className="actions">
      <button className="btn ghost" onClick={() => go(before)}>Retour</button>
      <button className="btn primary" onClick={() => go(after)}>Continuer</button>
    </div>
  );

  return (
    <div className="settings">
      {top}
      <div className="settings-body">
        <nav className="rail" aria-label="Sections des réglages">
          <button className={section === "overview" ? "on" : ""} onClick={() => go("overview")} aria-current={section === "overview" ? "page" : undefined}>
            <span className="num">00</span><span className="name">Vue d'ensemble</span>
          </button>
          {SECTIONS.map((s, i) => (
            <button key={s.id} className={section === s.id ? "on" : ""} onClick={() => go(s.id)} aria-current={section === s.id ? "page" : undefined}>
              <span className="num">{String(i + 1).padStart(2, "0")}</span><span className="name">{s.label}</span>
              {states[s.id].ok !== null && <span className={`dot ${states[s.id].ok ? "" : "bad"}`} aria-hidden="true" />}
            </button>
          ))}
        </nav>

        {section === "overview" && <Overview data={data} snap={snap} level={level} states={states} name={name} go={go} />}

        {section === "cerveau" && (
          <div className="section">
            <header><h1>Le cerveau</h1><p>{local
              ? `Un modèle installé sur cette machine réfléchit pour ${name}, servi par LM Studio ou Ollama. Rien de ce que vous dites ne part chez Claude.`
              : `Claude réfléchit pour ${name}. Une clé API Claude, ou votre abonnement Claude : l'un des deux suffit, les deux donnent une sauvegarde automatique.`}</p></header>
            <div className="card">
              <h2>Qui réfléchit</h2>
              <div className="segmented" role="group" aria-label="Qui réfléchit">
                {BRAINS.map(([id, label]) => (
                  <button key={id} type="button" aria-pressed={local === (id === "local")} className={local === (id === "local") ? "on" : ""}
                          onClick={() => { setResult(null); set("BRAIN", id); }}>{label}</button>
                ))}
              </div>
              <div className="hint">{local
                ? "Le changement vaut une fois enregistré, au prochain démarrage de l'assistant. Vos réglages Claude sont gardés : vous y revenez d'un clic."
                : "Par défaut. Le plus capable, et le seul à pouvoir chercher sur le web."}</div>
            </div>
            {local && (
              <div className="card">
                <h2>Le modèle local</h2>
                <p className="lead">Lancez d'abord le serveur de LM Studio ou d'Ollama, avec un modèle qui sait appeler des outils.</p>
                <label htmlFor="LOCAL_MODEL_URL">Adresse du serveur</label>
                <input id="LOCAL_MODEL_URL" type="text" inputMode="url" value={values.LOCAL_MODEL_URL ?? ""} placeholder="http://localhost:1234"
                       onChange={(e) => set("LOCAL_MODEL_URL", e.target.value)} autoComplete="off" spellCheck={false} />
                <div className="hint">LM Studio : http://localhost:1234 · Ollama : http://localhost:11434</div>
                <label htmlFor="LOCAL_MODEL">Modèle</label>
                <div className="row">
                  {localModels.length > 0 ? (
                    <select id="LOCAL_MODEL" value={values.LOCAL_MODEL ?? ""} onChange={(e) => set("LOCAL_MODEL", e.target.value)}>
                      {[...new Set([values.LOCAL_MODEL, ...localModels].filter(Boolean))].map((m) => <option key={m} value={m}>{m}</option>)}
                    </select>
                  ) : (
                    <input id="LOCAL_MODEL" type="text" value={values.LOCAL_MODEL ?? ""} placeholder="Son nom, tel que le serveur le donne"
                           onChange={(e) => set("LOCAL_MODEL", e.target.value)} autoComplete="off" spellCheck={false} />
                  )}
                  <button className="btn" disabled={busy} onClick={findLocalModels}>Lister les modèles du serveur</button>
                </div>
                <details>
                  <summary>Clé du serveur (facultatif)</summary>
                  <Secret name="LOCAL_MODEL_KEY" label="Clé du serveur local" data={data} values={values} onChange={set}
                          hint="Seulement si vous en avez défini une sur votre serveur. Elle est gardée chiffrée, comme les autres." />
                </details>
                <div className="row" style={{ marginTop: 16 }}>
                  <button className="btn" disabled={busy || !values.LOCAL_MODEL} onClick={tryLocalModel}>{busy ? "Essai en cours…" : "Enregistrer et essayer ce modèle"}</button>
                </div>
                <div className="hint">L'essai lui demande de répondre et d'appeler un outil. Le premier peut prendre une à trois minutes, le temps que le modèle se charge.</div>
                <ResultLine r={result} />
              </div>
            )}
            {local && <Lessons name={name} />}
            {local && (
              <div className="card">
                <h2>Ce qui change avec un modèle local</h2>
                <div className="checks">
                  <div className="check"><span>Un seul modèle</span><small>Il tient la conversation et fait aussi le travail des spécialistes.</small></div>
                  <div className="check"><span>Recherche web</span><small>Celle de Claude n'existe plus ; il cherche avec DuckDuckGo, sans clé, puis lit les pages.</small></div>
                  <div className="check"><span>Apprentissage</span><small>Il retient vos corrections une fois vérifiées. Avec Claude, cet apprentissage est coupé.</small></div>
                  <div className="check"><span>Mémoire</span><small>Le modèle occupe sa propre mémoire, hors du budget de l'assistant : LM Studio ou Ollama la tient.</small></div>
                  <div className="check"><span>S'il ne répond pas</span><small>{name} le dit et attend : il ne repasse jamais par Claude sans vous.</small></div>
                </div>
              </div>
            )}
            {!local && (<>
            <div className="card">
              <Secret name="CLAUDE_API_KEY" label="Clé API Claude (Console)" data={data} values={values} onChange={set}
                      hint="platform.claude.com → API keys. Avec un abonnement Max, des crédits API mensuels sont inclus." />
              <label>Abonnement Claude (Pro / Max)</label>
              <div className="row">
                <span className={`result plain ${data.claude.loggedIn ? "ok" : ""}`}>{data.claude.loggedIn ? "✓ Connecté via Claude Code" : "Non connecté"}</span>
                <button className="btn" disabled={busy} onClick={() => run(api.claudeLogin).then(reload)}>
                  {data.claude.loggedIn ? "Se reconnecter" : "Se connecter avec mon abonnement"}
                </button>
              </div>
              <div className="hint">Ouvre le navigateur pour vous identifier ; rien à copier. Usage personnel uniquement.</div>
              <label htmlFor="CLAUDE_AUTH">Ordre d'utilisation</label>
              <select id="CLAUDE_AUTH" value={values.CLAUDE_AUTH || "key_then_subscription"} onChange={(e) => set("CLAUDE_AUTH", e.target.value)}>
                <option value="key_then_subscription">Clé API d'abord, abonnement en secours</option>
                <option value="key">Clé API uniquement</option>
                <option value="subscription">Abonnement uniquement</option>
              </select>
            </div>
            <div className="card">
              <h2>Qui fait quoi</h2>
              <p className="lead">{name} juge la complexité de chaque demande et délègue aux spécialistes quand il le faut.</p>
              <label htmlFor="JARVIS_MODEL">Conversation — répond en direct, doit être rapide</label>
              <ModelSelect name="JARVIS_MODEL" values={values} set={set} fallback="claude-haiku-5-5" />
              <label htmlFor="JARVIS_MODEL_ENGINEER">Ingénieur — développement, analyses techniques, rédaction longue</label>
              <ModelSelect name="JARVIS_MODEL_ENGINEER" values={values} set={set} fallback="claude-opus-5-5" />
              <label htmlFor="JARVIS_MODEL_STRATEGIST">Stratège — tâches denses demandant une longue réflexion</label>
              <ModelSelect name="JARVIS_MODEL_STRATEGIST" values={values} set={set} fallback="claude-fable-5-1" />
              <label htmlFor="JARVIS_MODEL_NAVIGATOR">Navigateur et mains — agit dans les sites web et les applications du Mac (vision)</label>
              <ModelSelect name="JARVIS_MODEL_NAVIGATOR" values={values} set={set} fallback="claude-sonnet-5-5" />
              <details>
                <summary>Modèles d'appoint (optionnel) : OpenAI, Gemini</summary>
                <Secret name="OPENAI_API_KEY" label="Clé API OpenAI" data={data} values={values} onChange={set} />
                <Secret name="GEMINI_API_KEY" label="Clé API Gemini" data={data} values={values} onChange={set} />
                <div className="hint">Réservés à des tâches précises ; le cerveau reste Claude.</div>
              </details>
              <ResultLine r={result} />
            </div>
            </>)}
            {formActions(CLAUDE_KEYS)}
          </div>
        )}

        {section === "voix" && (
          <div className="section">
            <header><h1>La voix</h1><p>Une voix native par langue : {name} passe de l'une à l'autre selon la langue que vous parlez, sans que cela s'entende.</p></header>
            <div className="card">
              <Secret name="ELEVENLABS_API_KEY" label="Clé API ElevenLabs" data={data} values={values} onChange={set}
                      hint="elevenlabs.io → Profil → API keys. Le plan Starter est nécessaire pour les voix de la bibliothèque." />
              <div className="chosen">
                <span>Français : <b>{voiceName(values.ELEVENLABS_VOICE_ID_FR || values.ELEVENLABS_VOICE_ID || "")}</b></span>
                <span>Anglais : <b>{voiceName(values.ELEVENLABS_VOICE_ID_EN || values.ELEVENLABS_VOICE_ID || "")}</b></span>
              </div>
              <div className="row" style={{ marginTop: 12 }}>
                <button className="btn" disabled={busy} onClick={async () => { if (await save(["ELEVENLABS_API_KEY"])) loadVoices(); }}>Mes voix</button>
                <input type="text" aria-label="Rechercher une voix dans la bibliothèque" placeholder="Rechercher : butler, English gentleman, voix française calme…" value={query}
                       onChange={(e) => setQuery(e.target.value)} onKeyDown={async (e) => { if (e.key === "Enter") { if (await save(["ELEVENLABS_API_KEY"])) loadVoices(query); } }}
                       style={{ flex: "1 1 220px", width: "auto" }} />
              </div>
              {voices.length > 0 && (
                <div className="voices">
                  {voices.map((v) => {
                    const isFr = values.ELEVENLABS_VOICE_ID_FR === v.voice_id, isEn = values.ELEVENLABS_VOICE_ID_EN === v.voice_id;
                    return (
                      <div key={v.voice_id} className={`voice ${isFr ? "fr" : ""} ${isEn ? "en" : ""}`}>
                        {v.preview_url && <button className="play" aria-label={`Écouter ${v.name}`} onClick={() => new Audio(v.preview_url!).play()}>▶</button>}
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
              <label htmlFor="voice-fr">Identifiant de la voix française</label>
              <input id="voice-fr" type="text" value={values.ELEVENLABS_VOICE_ID_FR || ""} onChange={(e) => set("ELEVENLABS_VOICE_ID_FR", e.target.value)} placeholder="Collez un identifiant, ou choisissez ci-dessus" />
              <label htmlFor="voice-en">Identifiant de la voix anglaise</label>
              <input id="voice-en" type="text" value={values.ELEVENLABS_VOICE_ID_EN || ""} onChange={(e) => set("ELEVENLABS_VOICE_ID_EN", e.target.value)} placeholder="Vide : la voix française est utilisée aussi en anglais" />
              <label htmlFor="VOICE_ENERGY">Caractère de la voix</label>
              <select id="VOICE_ENERGY" value={values.VOICE_ENERGY || "lively"} onChange={(e) => set("VOICE_ENERGY", e.target.value)}>
                <option value="lively">Dynamique — assuré, énergique, conseiller droit (recommandé)</option>
                <option value="balanced">Équilibré</option>
                <option value="calm">Posé — narrateur calme</option>
              </select>
              <label htmlFor="ELEVENLABS_MODEL">Modèle vocal</label>
              <select id="ELEVENLABS_MODEL" value={values.ELEVENLABS_MODEL || "eleven_flash_v2_5"} onChange={(e) => set("ELEVENLABS_MODEL", e.target.value)}>
                <option value="eleven_flash_v2_5">Flash v2.5 — le plus rapide (recommandé)</option>
                <option value="eleven_turbo_v2_5">Turbo v2.5 — un peu plus naturel</option>
                <option value="eleven_multilingual_v2">Multilingual v2 — le plus naturel, plus lent</option>
              </select>
              <div className="row" style={{ marginTop: 14 }}>
                <button className="btn" disabled={busy} onClick={async () => { if (await save(VOICE_KEYS)) { const r = await run(() => api.test("elevenlabs")); await playClips(r); } }}>Écouter un essai dans les deux langues</button>
              </div>
              <ResultLine r={result} />
            </div>
            {formActions(VOICE_KEYS)}
          </div>
        )}

        {section === "oreilles" && (
          <div className="section">
            <header><h1>Les oreilles</h1><p>La reconnaissance vocale s'adapte à la machine : sur Mac Apple Silicon et sur tout ordinateur avec un processeur ou une carte graphique, elle tourne en local, sans rien envoyer sur internet. Sur un serveur sans moteur local, ElevenLabs Scribe prend le relais dans le cloud.</p></header>
            <Ears data={data} values={values} set={set} busy={busy} result={result} reload={reload} />
            {formActions(EAR_KEYS)}
          </div>
        )}

        {section === "vous" && (
          <div className="section">
            <header><h1>Vous</h1><p>Comment l'assistant s'appelle, et comment il s'adresse à vous.</p></header>
            <div className="card">
              <label htmlFor="ASSISTANT_NAME">Prénom de l'assistant (c'est aussi le mot qui le réveille)</label>
              <input id="ASSISTANT_NAME" type="text" value={values.ASSISTANT_NAME || ""} onChange={(e) => set("ASSISTANT_NAME", e.target.value)} placeholder="Edwin" />
              <label htmlFor="OWNER_TITLE">Votre titre — utilisé dans presque chaque phrase</label>
              <input id="OWNER_TITLE" type="text" value={values.OWNER_TITLE || ""} onChange={(e) => set("OWNER_TITLE", e.target.value)} placeholder="Monsieur" />
              <label htmlFor="OWNER_NAME">Votre prénom (optionnel, utilisé de temps en temps)</label>
              <input id="OWNER_NAME" type="text" value={values.OWNER_NAME || ""} onChange={(e) => set("OWNER_NAME", e.target.value)} />
              <label htmlFor="TIMEZONE">Fuseau horaire</label>
              <input id="TIMEZONE" type="text" value={values.TIMEZONE || ""} onChange={(e) => set("TIMEZONE", e.target.value)} placeholder="Europe/Paris" />
              <label htmlFor="CLAP_THRESHOLD">Sensibilité aux claquements de mains (0 = désactivé, 9000 = normal)</label>
              <input id="CLAP_THRESHOLD" type="text" value={values.CLAP_THRESHOLD || ""} onChange={(e) => set("CLAP_THRESHOLD", e.target.value)} placeholder="9000" />
              <details>
                <summary>Hugging Face (optionnel)</summary>
                <Secret name="HF_TOKEN" label="Jeton Hugging Face" data={data} values={values} onChange={set} hint="Accélère les téléchargements de modèles ; sinon inutile." />
              </details>
              <ResultLine r={result} />
            </div>
            {formActions(YOU_KEYS)}
          </div>
        )}

        {section === "connexions" && (
          <div className="section">
            <header><h1>Par où il vous joint</h1><p>Chaque connexion montre sa chaîne de contrôles. Tant qu'un maillon manque, {name} vous le dit.</p></header>
            <Connections notice={notice} />
            {walk}
          </div>
        )}

        {section === "extensions" && (
          <div className="section">
            <header><h1>Ce qu'on lui branche</h1><p>N'importe quel serveur MCP, un agent à vous, ou un plugin Claude Code. {name} le confie à un spécialiste : le service démarre quand ce spécialiste travaille et s'arrête quand il a fini.</p></header>
            <Extensions name={name} local={local} />
            {walk}
          </div>
        )}

        {section === "alertes" && (
          <div className="section">
            <header><h1>Quand il vous prévient</h1><p>Ce que {name} vous écrit sans que vous le demandiez, à quelle heure, et par quel canal.</p></header>
            <Alerts />
            {walk}
          </div>
        )}

        {section === "ressources" && (
          <div className="section">
            <header><h1>Ce qu'il a le droit de dépenser</h1><p>Vous fixez un budget de mémoire. Chaque partie a sa part et ne la dépasse pas ; ce qui ne sert pas s'endort.</p></header>
            <ResourcesSection usage={usage} values={values} reload={reload} />
            {walk}
          </div>
        )}

        {section === "permissions" && (
          <div className="section">
            <header><h1>Ce que le système lui autorise</h1><p>Pour vous entendre, voir l'écran, cliquer et taper à votre place, et démarrer avec votre session.</p></header>
            <SystemPermissions name={name} />
            {walk}
          </div>
        )}

        {section === "verification" && (
          <div className="section">
            <header><h1>Vérification</h1><p>Chaque service est testé en direct. {local ? "L'essai du modèle local peut prendre une à trois minutes" : "Les tests Claude prennent quelques secondes"} ; l'essai vocal se joue dans le navigateur, en français puis en anglais.</p></header>
            <div className="card">
              <button className="btn" disabled={busy || Object.values(checks).includes("…")} onClick={runAllChecks}>Lancer les tests</button>
              <div className="checks" style={{ marginTop: 10 }}>
                {CHECKS.map(([k, label]) => {
                  const r = checks[k];
                  return (
                    <div key={k} className="check">
                      <span>{label}</span>
                      <small className={r && r !== "…" ? (r.ok ? "ok" : "bad") : ""}>{r === "…" ? "en cours…" : r ? `${r.ok ? "✓" : "✗"} ${r.detail}` : "—"}</small>
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="actions">
              <button className="btn ghost" onClick={() => go(before)}>Retour</button>
              <button className="btn primary" disabled={busy} onClick={async () => { await api.complete(); onClose(); }}>{data.configured ? "Enregistrer et revenir" : `Terminer et démarrer ${name}`}</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** The real state of each system, from what the server knows. */
function systems(data: SetupData, values: Record<string, string>, snap: Snapshot, usage: Resources | null, checks: Record<string, Result | "…">): Record<Part, State> {
  const local = isLocal(values), CHECKS = checksFor(local);
  const brain = local ? !!values.LOCAL_MODEL : data.secrets.CLAUDE_API_KEY?.set || data.claude.loggedIn;
  const voice = !!data.secrets.ELEVENLABS_API_KEY?.set && !!(values.ELEVENLABS_VOICE_ID_FR || values.ELEVENLABS_VOICE_ID);
  const backend = values.HEARING || "auto";
  const mlx = backend === "mlx" || (backend === "auto" && data.hearing?.backend === "mlx");
  const ears = !mlx || data.whisper.ready;
  const you = !!values.ASSISTANT_NAME && !!values.OWNER_TITLE;
  const links = snap.integrations ?? [], linked = links.filter((c) => c.connected);
  const perms = snap.permissions ?? [], granted = perms.filter((p) => p.ok).length;
  const alerts = ALERT_KEYS.filter((k) => (values[k] ?? "true") !== "false").length;
  const done = CHECKS.map(([id]) => checks[id]).filter((r): r is Result => !!r && r !== "…");
  const standby = Number(values.STANDBY_AFTER) || 300;
  return {
    cerveau: { ok: brain, state: brain ? "prêt" : "à régler",
               text: local ? (brain ? `${values.LOCAL_MODEL}, modèle local, pour la conversation et les spécialistes.` : "Il lui faut le nom du modèle local.")
                 : brain ? `${snap.system?.brain ?? "Claude"} pour la conversation, ${[data.secrets.CLAUDE_API_KEY?.set && "clé API", data.claude.loggedIn && "abonnement"].filter(Boolean).join(" et ")}.` : "Il lui faut une clé API Claude ou votre abonnement." },
    voix: { ok: voice, state: voice ? "prête" : "à régler", text: voice ? `ElevenLabs, ${snap.system?.voice ?? "voix choisie"}.` : "Il lui faut une clé ElevenLabs et une voix." },
    oreilles: { ok: ears, state: ears ? "prêtes" : "modèle absent", text: data.hearing?.detail ?? "Reconnaissance vocale." },
    vous: { ok: you, state: you ? "réglé" : "à régler", text: you ? `Il s'appelle ${values.ASSISTANT_NAME} et vous dit « ${values.OWNER_TITLE} ».` : "Son prénom et votre titre." },
    connexions: { ok: null, state: `${linked.length} sur ${links.length}`, text: linked.length ? `${linked.map((c) => c.label).join(", ")} ${linked.length > 1 ? "répondent" : "répond"}.` : "Aucune connexion pour l'instant : elles sont facultatives." },
    extensions: { ok: null, state: "à la demande", text: "Serveurs MCP, agents et plugins, démarrés seulement quand il s'en sert." },
    alertes: { ok: null, state: `${alerts} sur ${ALERT_KEYS.length}`, text: `Point du matin ${values.BRIEFING_TIME === "" ? "désactivé" : `à ${values.BRIEFING_TIME || "08:00"}`}.` },
    ressources: { ok: usage ? usage.total_mb <= usage.budget_mb : null, state: usage ? `${mb(usage.total_mb)} sur ${mb(usage.budget_mb)}` : "mesure…", text: `Un budget par partie. Veille après ${minutes(standby)} sans échange.` },
    permissions: { ok: perms.length ? granted === perms.length : null, state: perms.length ? `${granted} sur ${perms.length}` : "vérification…",
                   text: perms.length ? (granted === perms.length ? "Tout est accordé." : `Il manque : ${perms.filter((p) => !p.ok).map((p) => p.label).join(", ")}.`) : "Micro, écran, accessibilité." },
    verification: { ok: done.length ? done.every((r) => r.ok) : null, state: done.length ? `${done.filter((r) => r.ok).length} sur ${done.length}` : "à lancer", text: "Un essai en direct de chaque service." },
  };
}

function Overview({ data, snap, level, states, name, go }: {
  data: SetupData; snap: Snapshot; level: React.MutableRefObject<number>; states: Record<Part, State>; name: string; go: (id: SectionId) => void;
}) {
  const judged = SECTIONS.filter((s) => states[s.id].ok !== null), ready = judged.filter((s) => states[s.id].ok).length;
  const missing = judged.filter((s) => !states[s.id].ok);
  const round = 2 * Math.PI * 108, share = judged.length ? ready / judged.length : 0;
  return (
    <div className="section overview">
      <aside className="gauge">
        <div className="dial">
          <svg width="230" height="230" viewBox="0 0 230 230" aria-hidden="true">
            <circle cx="115" cy="115" r="108" fill="none" stroke={missing.length ? "var(--alert)" : "var(--line)"} strokeWidth="4" strokeDasharray="6 5" />
            {share > 0 && <circle cx="115" cy="115" r="108" fill="none" stroke="var(--surface)" strokeWidth="8" strokeDasharray={`${round * share + 6} ${round}`} />}
            {share > 0 && <circle cx="115" cy="115" r="108" fill="none" stroke="var(--accent)" strokeWidth="4" strokeLinecap="round" strokeDasharray={`${round * share} ${round}`} />}
          </svg>
          <div className="bust"><Head status={snap.status} level={level} motion="fixe" label={`Le visage de ${name}`} /></div>
        </div>
        <div className="count"><b>{ready}<i> / {judged.length}</i></b><span>systèmes prêts</span></div>
        {missing.slice(0, 2).map((s) => (
          <button key={s.id} className="todo" onClick={() => go(s.id)}>
            <span className="dot bad" aria-hidden="true" />
            <span>{s.label}<small>{states[s.id].text}</small></span>
          </button>
        ))}
        {!data.configured && <button className="btn primary" onClick={() => go("cerveau")}>Commencer le premier réglage</button>}
      </aside>
      <div className="section" style={{ maxWidth: "none" }}>
        <header>
          <h1>{data.configured ? "Neuf systèmes, un coup d'œil" : `Régler ${name} pour la première fois`}</h1>
          <p>{data.configured ? "Chaque tuile dit ce qui est réglé et si cela répond. Ouvrez celle qui vous intéresse."
                              : "Suivez les sections dans l'ordre, du cerveau à la vérification : c'est elle qui termine et le démarre."}</p>
        </header>
        <div className="tiles">
          {SECTIONS.map((s, i) => {
            const st = states[s.id];
            return (
              <button key={s.id} className={`tile ${st.ok === false ? "bad" : ""}`} onClick={() => go(s.id)}>
                <span className="top">
                  <span>{String(i + 1).padStart(2, "0")}</span>
                  <span className="state"><span className={`dot ${st.ok === false ? "bad" : st.ok === null ? "off" : ""}`} aria-hidden="true" />{st.state}</span>
                </span>
                <h3>{s.label}</h3>
                <p>{st.text}</p>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function Ears({ data, values, set, busy, result, reload }: {
  data: SetupData; values: Record<string, string>; set: (k: string, v: string) => void; busy: boolean;
  result: Result | null; reload: () => Promise<void>;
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

  return (
    <div className="card">
      <label htmlFor="HEARING">Moteur</label>
      <select id="HEARING" value={backend} onChange={(e) => set("HEARING", e.target.value)}>
        <option value="auto">Automatique — {data.hearing?.detail ?? "détection"} (recommandé)</option>
        <option value="mlx">Whisper local — Apple Silicon</option>
        <option value="faster">Whisper local — processeur / carte graphique (toute machine)</option>
        <option value="elevenlabs">ElevenLabs Scribe — cloud, avec la clé ElevenLabs</option>
      </select>
      {usesMlx && (<>
        <label htmlFor="WHISPER_MODEL">Modèle Whisper</label>
        <select id="WHISPER_MODEL" value={values.WHISPER_MODEL || "mlx-community/whisper-large-v3-turbo-q4"} onChange={(e) => set("WHISPER_MODEL", e.target.value)}>
          <option value="mlx-community/whisper-large-v3-turbo-q4">Whisper large v3 turbo, 4 bits — 460 Mo, précis en français (recommandé)</option>
          <option value="mlx-community/whisper-large-v3-turbo">Whisper large v3 turbo — 1,6 Go, le plus précis</option>
          <option value="mlx-community/whisper-small-mlx">Whisper small — 480 Mo, plus léger, moins précis</option>
        </select>
        <div className="row" style={{ marginTop: 12 }}>
          <span className={`result plain ${status.ready ? "ok" : ""}`}>{status.ready ? "✓ Modèle présent" : status.downloading ? "Téléchargement en cours…" : "Modèle absent"}</span>
          {!status.ready && <button className="btn" disabled={busy || status.downloading} onClick={async () => { await api.save({ WHISPER_MODEL: values.WHISPER_MODEL || "mlx-community/whisper-large-v3-turbo-q4" }); await api.whisperDownload(); setStatus({ ...status, downloading: true }); }}>Télécharger</button>}
        </div>
      </>)}
      {backend === "faster" && (<>
        <label htmlFor="FASTER_WHISPER_MODEL">Modèle Whisper (faster-whisper)</label>
        <input id="FASTER_WHISPER_MODEL" type="text" value={values.FASTER_WHISPER_MODEL || "turbo"} onChange={(e) => set("FASTER_WHISPER_MODEL", e.target.value)} />
        <div className="hint">« turbo » est rapide et précis ; « small » pour une petite machine. Téléchargé au premier démarrage.</div>
      </>)}
      <ResultLine r={result} />
    </div>
  );
}

/** The memory budget, the delay before standby, the figures of each part, and how much the head may move. */
function ResourcesSection({ usage, values, reload }: { usage: Resources | null; values: Record<string, string>; reload: () => Promise<void> }) {
  const saved = Math.max(0, Number(values.RESOURCE_BUDGET_MB) || 0);
  const [auto, setAuto] = useState(saved === 0);
  const [budget, setBudget] = useState(saved || usage?.budget_mb || 2048);
  useEffect(() => { if (saved === 0 && usage) setBudget(usage.budget_mb); }, [saved, usage?.budget_mb]);
  const standby = Number(values.STANDBY_AFTER) || 300;
  const [result, setResult] = useState<Result | null>(null);
  const [motion, setMotion] = useMotion();
  const ceiling = Math.max(8192, Math.ceil((usage?.machine.ram_mb ?? 8192) / 1024) * 1024);
  const store = async (change: Record<string, string>, said: string) => {
    const r = await api.save(change);
    setResult({ ok: r.ok, detail: r.ok ? said : r.detail ?? "Enregistrement refusé." });
    await reload();
  };
  const delays = STANDBY.includes(standby) ? STANDBY : [...STANDBY, standby].sort((a, b) => a - b);
  return (
    <>
      <div className="card">
        <div className="budget">
          <div>
            <div className="mono">Budget total</div>
            <div className="total" style={{ marginTop: 8 }}><b>{mb(auto && usage ? usage.budget_mb : budget)}</b>{auto && <span>automatique</span>}</div>
            <label className="switch" style={{ marginTop: 14 }}>
              <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
              <span className="track" aria-hidden="true" />
              <span>Automatique : trois dixièmes de la mémoire de la machine, entre 1,5 et 6 Go</span>
            </label>
            {!auto && (<>
              <label htmlFor="budget">Plafond pour tout l'assistant</label>
              <input id="budget" type="range" min={1024} max={ceiling} step={256} value={Math.min(budget, ceiling)} onChange={(e) => setBudget(Number(e.target.value))} />
              <div className="row spread"><span className="figure">1 Go</span><span className="figure">{mb(ceiling)}</span></div>
            </>)}
            <div className="row" style={{ marginTop: 14 }}>
              <button className="btn" onClick={() => store({ RESOURCE_BUDGET_MB: auto ? "0" : String(budget) }, auto ? "Budget automatique." : `Budget fixé à ${mb(budget)}.`)}>Enregistrer le budget</button>
            </div>
            <div className="hint">{usage ? `Cette machine a ${mb(usage.machine.ram_mb)} de mémoire, dont ${mb(usage.machine.available_mb)} libres.` : "Mesure en cours…"} Le nouveau plafond s'applique au plus tard au prochain démarrage.</div>
          </div>
          <div className="parts">
            <div className="row spread">
              <div className="mono">Ce que chaque partie utilise</div>
              <span className="figure">{usage ? `${mb(usage.total_mb)} sur ${mb(usage.budget_mb)} · processeur ${usage.cpu.toLocaleString("fr-FR")} %` : "…"}</span>
            </div>
            {(usage?.parts ?? []).map((p) => (
              <div key={p.id} className={`part ${p.state === "over" ? "over" : ""}`}>
                <div className="top"><b>{p.label}</b><span className="figure">{p.budget_mb ? `${mb(p.mb)} sur ${mb(p.budget_mb)}` : mb(p.mb)} · {p.cpu.toLocaleString("fr-FR")} %</span></div>
                <div className="track" style={{ width: `${p.budget_mb && usage ? Math.max(8, Math.min(100, (p.budget_mb / usage.budget_mb) * 100)) : 100}%` }}>
                  <i style={{ width: `${p.budget_mb ? Math.min(100, (p.mb / p.budget_mb) * 100) : usage ? Math.min(100, (p.mb / usage.budget_mb) * 100) : 0}%` }} />
                </div>
              </div>
            ))}
            {usage && usage.parts.length === 0 && <div className="hint">Rien ne tourne en ce moment.</div>}
            {usage?.local_model_mb != null && (
              <div className="part">
                <div className="top"><b>Modèle local</b><span className="figure">{mb(usage.local_model_mb)} · hors budget</span></div>
                <div className="hint">Tenu par LM Studio ou Ollama, que vous lancez et arrêtez vous-même.</div>
              </div>
            )}
            <div className="hint">La longueur d'une barre est la part du budget accordée à cette partie ; la couleur, ce qu'elle en utilise.</div>
          </div>
        </div>
        <ResultLine r={result} />
      </div>
      <div className="two">
        <div className="card">
          <h2>Veille</h2>
          <p className="lead">Sans échange, il pose son modèle de reconnaissance et sa session Claude, et n'écoute plus que son nom.</p>
          <label>Se met en veille sans échange depuis</label>
          <div className="segmented" role="group" aria-label="Délai avant la veille">
            {delays.map((s) => (
              <button key={s} type="button" aria-pressed={s === standby} className={s === standby ? "on" : ""}
                      onClick={() => store({ STANDBY_AFTER: String(s) }, `Veille après ${minutes(s)} sans échange.`)}>{minutes(s)}</button>
            ))}
          </div>
          <div className="hint">État en ce moment : {usage ? { stopped: "arrêté", standby: "en veille", awake: "éveillé" }[usage.mode] : "…"}.</div>
        </div>
        <div className="card">
          <h2>Le visage</h2>
          <p className="lead">Un visage animé demande du travail à la machine. Ce choix est gardé dans ce navigateur.</p>
          <div className="segmented" role="group" aria-label="Animation du visage">
            {MOTIONS.map((m) => (
              <button key={m.id} type="button" aria-pressed={m.id === motion} className={m.id === motion ? "on" : ""} onClick={() => setMotion(m.id)}>{m.label}</button>
            ))}
          </div>
          <div className="checks" style={{ marginTop: 10 }}>
            {MOTIONS.map((m) => <div key={m.id} className="check"><span>{m.label}</span><small>{m.detail}</small></div>)}
            <div className="check"><span>À l'arrêt, fenêtre cachée</span><small>aucune image n'est calculée</small></div>
          </div>
        </div>
      </div>
    </>
  );
}
