import { useEffect, useState } from "react";
import { api, type Extension, type ExtensionDraft, type Result } from "./api";

const KINDS: { id: Extension["kind"]; label: string; about: string }[] = [
  { id: "stdio", label: "Serveur MCP sur cette machine", about: "Un programme lancé par une commande, par exemple avec npx ou uvx." },
  { id: "http", label: "Serveur MCP distant", about: "Un service en ligne joint par son adresse." },
  { id: "agent", label: "Agent seul", about: "Un spécialiste défini par ses consignes, sans service derrière." },
  { id: "plugin", label: "Plugin", about: "Un plugin Claude Code : un dossier avec ses skills, ses commandes, ses agents et ses serveurs MCP." },
];
const MODELS = [["", "Par défaut"], ["claude-haiku-5-5", "Haiku 5.5"], ["claude-sonnet-5-5", "Sonnet 5.5"], ["claude-opus-5-5", "Opus 5.5"], ["claude-fable-5-1", "Fable 5.1"]];
const EMPTY: Draft = { name: "", label: "", description: "", kind: "stdio", instructions: "", command: "", url: "", path: "", keys: "", model: "", enabled: true };

/** The form's own shape: keys are typed one per line, `NOM=valeur`. */
type Draft = Omit<ExtensionDraft, "secrets"> & { keys: string };

const toKeys = (text: string) => Object.fromEntries(
  text.split("\n").map((line) => line.trim()).filter((line) => line.includes("="))
    .map((line) => [line.slice(0, line.indexOf("=")).trim(), line.slice(line.indexOf("=") + 1).trim()]));

const count = (list: string[], one: string) => `${list.length} ${one}${list.length > 1 ? "s" : ""}`;

/** What a plugin brings, and what each part costs: nothing is left unsaid of what runs or weighs when it is not used. */
function Provides({ e, name }: { e: Extension; name: string }) {
  if (e.broken) return <div className="result bad">✗ {e.broken} {name} ne le charge plus.</div>;
  const p = e.provides;
  if (!p) return null;
  const known = [...p.skills, ...p.commands];
  const s = (list: string[]) => (list.length > 1 ? "s" : "");
  return (
    <ul className="provides">
      {known.length > 0 && <li><b>{[p.skills.length > 0 && count(p.skills, "skill"), p.commands.length > 0 && count(p.commands, "commande")].filter(Boolean).join(" et ")}</b> ({known.join(", ")}) : lu{s(known)} par son spécialiste quand il démarre, environ {p.words.toLocaleString("fr-FR")} mots. Rien dans la conversation.</li>}
      {p.servers.length > 0 && <li><b>{count(p.servers, "serveur")} MCP</b> ({p.servers.join(", ")}) : démarré{s(p.servers)} quand son spécialiste travaille, arrêté{s(p.servers)} dès qu'il a fini.</li>}
      {p.agents.length > 0 && <li><b>{count(p.agents, "agent")}</b> ({p.agents.join(", ")}) : ajouté{s(p.agents)} aux spécialistes de {name}, comme le plugin {p.agents.length > 1 ? "les" : "le"} définit. Chacun pèse une ligne dans la conversation, à chaque tour.</li>}
      {p.hooks.length > 0 && <li><b>{count(p.hooks, "hook")}</b> ({p.hooks.join(", ")}) : jamais exécuté{s(p.hooks)}. Un hook tournerait à chaque tour, que le plugin serve ou non.</li>}
      {known.length + p.servers.length + p.agents.length + p.hooks.length === 0 && <li>Ce dossier ne contient ni skill, ni commande, ni agent, ni serveur.</li>}
    </ul>
  );
}

/** Any MCP server, agent or plugin of the owner's own: listed, tried, added, removed. */
export function Extensions({ name, local }: { name: string; local: boolean }) {
  const [list, setList] = useState<Extension[] | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState("");
  const [saved, setSaved] = useState<Result | null>(null);
  const [tried, setTried] = useState<Record<string, Result>>({});

  const reload = () => api.extensions().then((r) => setList(r.extensions));
  useEffect(() => { reload(); }, []);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => (d ? { ...d, [key]: value } : d));
  const edit = ({ secrets, specialist: _s, provides: _p, broken: _b, ...e }: Extension) => {
    setSaved(null);
    setDraft({ ...e, keys: Object.keys(secrets).map((k) => `${k}=`).join("\n") });
  };
  const save = async () => {
    if (!draft) return;
    setBusy("save");
    try {
      const { keys, ...rest } = draft;
      const r = await api.saveExtension({ ...rest, secrets: toKeys(keys) });
      setSaved(r.ok ? { ok: true, detail: `${draft.label || "Le plugin"} est enregistré. ${name} le connaîtra à sa prochaine conversation après une veille, ou au redémarrage.` }
                    : { ok: false, detail: r.detail ?? "Échec de l'enregistrement." });
      if (r.ok) { setDraft(null); await reload(); }
    } finally { setBusy(""); }
  };
  const attempt = async (e: Extension) => {
    setBusy(e.name);
    try { const r = await api.testExtension(e.name); setTried((t) => ({ ...t, [e.name]: r })); } finally { setBusy(""); }
  };
  const toggle = async (e: Extension) => {
    const r = await api.saveExtension({ ...e, secrets: Object.fromEntries(Object.keys(e.secrets).map((k) => [k, ""])), enabled: !e.enabled });
    setSaved(r.ok ? null : { ok: false, detail: r.detail ?? "Échec de l'enregistrement." });
    await reload();
  };
  const remove = async (e: Extension) => {
    if (!window.confirm(`Retirer ${e.label} ? Ses clés sont effacées de la base.`)) return;
    await api.deleteExtension(e.name);
    await reload();
  };

  const kind = KINDS.find((k) => k.id === draft?.kind);
  const plugin = draft?.kind === "plugin";
  return (
    <>
      <div className="card">
        <h2>Ce qui est branché</h2>
        {list === null ? <div className="hint">Chargement…</div> : list.length === 0 ? (
          <p className="lead">Rien pour l'instant. Une extension donne à {name} un service de plus : il la confie à un spécialiste, et le service ne tourne que pendant que ce spécialiste travaille.</p>
        ) : (
          <div className="checks">
            {list.map((e) => (
              <div key={e.name} className="extension">
                <div className="check">
                  <span><b>{e.label}</b> <small className="kind">{KINDS.find((k) => k.id === e.kind)?.label}</small></span>
                  <div className="row">
                    <label className="switch"><input type="checkbox" checked={e.enabled} onChange={() => toggle(e)} aria-label={`${e.label} activé`} /><span className="track" /></label>
                    {e.kind !== "agent" && <button className="btn" disabled={!!busy} onClick={() => attempt(e)}>{busy === e.name ? "Essai…" : "Essayer"}</button>}
                    <button className="btn" disabled={!!busy} onClick={() => edit(e)}>Modifier</button>
                    <button className="btn ghost" disabled={!!busy} onClick={() => remove(e)}>Retirer</button>
                  </div>
                </div>
                <div className="hint">{e.description}{Object.keys(e.secrets).length > 0 && ` · clés : ${Object.keys(e.secrets).join(", ")}`}</div>
                {e.kind === "plugin" && <Provides e={e} name={name} />}
                {tried[e.name] && <div className={`result ${tried[e.name].ok ? "ok" : "bad"}`}>{tried[e.name].ok ? "✓" : "✗"} {tried[e.name].detail}</div>}
              </div>
            ))}
          </div>
        )}
        {saved && <div className={`result ${saved.ok ? "ok" : "bad"}`}>{saved.ok ? "✓" : "✗"} {saved.detail}</div>}
        {!draft && <div className="row" style={{ marginTop: 16 }}><button className="btn primary" onClick={() => { setSaved(null); setDraft(EMPTY); }}>Ajouter une extension</button></div>}
      </div>

      {draft && (
        <div className="card">
          <h2>{draft.name ? `Modifier ${draft.label}` : "Nouvelle extension"}</h2>
          <label>Type</label>
          <div className="segmented" role="group" aria-label="Type d'extension">
            {KINDS.map((k) => (
              <button key={k.id} type="button" aria-pressed={draft.kind === k.id} className={draft.kind === k.id ? "on" : ""} onClick={() => set("kind", k.id)}>{k.label}</button>
            ))}
          </div>
          <div className="hint">{kind?.about}</div>
          {plugin && (<>
            <label htmlFor="ext-path">Dossier du plugin</label>
            <input id="ext-path" type="text" value={draft.path} onChange={(e) => set("path", e.target.value)} placeholder="/Users/moi/plugins/mon-plugin" autoComplete="off" spellCheck={false} />
            <div className="hint">Celui qui contient .claude-plugin/plugin.json. Un plugin apporte des consignes et des programmes écrits par quelqu'un d'autre, qui agissent sur cette machine avec vos droits et, pour ses agents, avec les outils de {name} : ne branchez que ce dont vous connaissez la provenance.</div>
          </>)}
          <label htmlFor="ext-label">Nom</label>
          <input id="ext-label" type="text" value={draft.label} onChange={(e) => set("label", e.target.value)} disabled={!!draft.name} placeholder={plugin ? "Vide : le nom du plugin" : "Linear, Notion, Relecteur…"} autoComplete="off" />
          <label htmlFor="ext-description">Quand s'en servir</label>
          <input id="ext-description" type="text" value={draft.description} onChange={(e) => set("description", e.target.value)} placeholder={plugin ? "Vide : la description que le plugin donne de lui-même" : "Les tickets et les projets de l'équipe : en créer, les lire, les mettre à jour."} autoComplete="off" />
          <div className="hint">C'est cette phrase que {name} lit pour savoir à qui confier une demande.</div>
          {draft.kind === "stdio" && (<>
            <label htmlFor="ext-command">Commande</label>
            <input id="ext-command" type="text" value={draft.command} onChange={(e) => set("command", e.target.value)} placeholder="npx -y @modelcontextprotocol/server-filesystem /Users/moi/Documents" autoComplete="off" spellCheck={false} />
            <div className="hint">Elle s'exécute sur cette machine, avec vos droits : ne branchez que ce dont vous connaissez la provenance.</div>
          </>)}
          {draft.kind === "http" && (<>
            <label htmlFor="ext-url">Adresse</label>
            <input id="ext-url" type="text" inputMode="url" value={draft.url} onChange={(e) => set("url", e.target.value)} placeholder="https://mcp.exemple.com/mcp" autoComplete="off" spellCheck={false} />
          </>)}
          {draft.kind !== "agent" && (<>
            <label htmlFor="ext-keys">{draft.kind === "http" ? "En-têtes et clés" : "Variables et clés"}</label>
            <textarea id="ext-keys" rows={3} value={draft.keys} onChange={(e) => set("keys", e.target.value)} spellCheck={false}
                      placeholder={draft.kind === "http" ? "Authorization=Bearer …" : "LINEAR_API_KEY=…"} />
            <div className="hint">Une par ligne, NOM=valeur. {plugin && "Elles sont données aux serveurs MCP du plugin et remplacent ses ${NOM}. "}Elles sont gardées chiffrées dans la base et ne sont jamais réaffichées{draft.name ? " : une valeur laissée vide garde celle déjà enregistrée" : ""}.</div>
          </>)}
          <label htmlFor="ext-instructions">Consignes pour ce spécialiste (facultatif)</label>
          <textarea id="ext-instructions" rows={3} value={draft.instructions} onChange={(e) => set("instructions", e.target.value)} placeholder="Ce qu'il doit toujours faire, ou ne jamais faire." />
          {!local && (<>
            <label htmlFor="ext-model">Modèle</label>
            <select id="ext-model" value={draft.model} onChange={(e) => set("model", e.target.value)}>
              {MODELS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
          </>)}
          <div className="row" style={{ marginTop: 16 }}>
            <button className="btn primary" disabled={!!busy} onClick={save}>Enregistrer</button>
            <button className="btn ghost" disabled={!!busy} onClick={() => setDraft(null)}>Annuler</button>
          </div>
          {saved && !saved.ok && <div className="result bad">✗ {saved.detail}</div>}
        </div>
      )}
    </>
  );
}
