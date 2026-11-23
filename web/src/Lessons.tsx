import { useEffect, useState } from "react";
import { api, type Lesson } from "./api";

const STATES: Record<Lesson["state"], string> = { pending: "en vérification", confirmed: "confirmée", contested: "contestée" };

/** What he learnt from being corrected (a local brain only): each correction, its verification, what awaits training. */
export function Lessons({ name }: { name: string }) {
  const [data, setData] = useState<{ lessons: Lesson[]; untrained: number } | null>(null);
  const reload = () => api.lessons().then(setData);
  useEffect(() => { reload(); const timer = window.setInterval(reload, 15000); return () => window.clearInterval(timer); }, []);

  const forget = async (lesson: Lesson) => {
    if (!window.confirm(`Oublier cette correction ? « ${lesson.question} »`)) return;
    await api.deleteLesson(lesson.id);
    await reload();
  };

  return (
    <div className="card">
      <h2>Ce qu'il a appris</h2>
      <p className="lead">Quand vous corrigez un fait, {name} le note, le vérifie sur Internet en arrière-plan, puis s'en sert dès la réponse suivante. Les leçons confirmées servent ensuite à entraîner le modèle lui-même.</p>
      {data === null ? <div className="hint">Chargement…</div> : data.lessons.length === 0 ? (
        <div className="hint">Aucune correction pour l'instant. Dites-lui simplement « non, c'est… » quand il se trompe.</div>
      ) : (
        <div className="checks">
          {data.lessons.map((lesson) => (
            <div key={lesson.id} className="extension">
              <div className="check">
                <span><b>{lesson.question}</b> <small className="kind">{lesson.right}</small></span>
                <div className="row">
                  <small className={lesson.state === "confirmed" ? "ok" : lesson.state === "contested" ? "bad" : ""}>{STATES[lesson.state]}</small>
                  <button className="btn ghost" onClick={() => forget(lesson)}>Oublier</button>
                </div>
              </div>
              <div className="hint">
                {lesson.state === "pending" ? `Il avait répondu « ${lesson.wrong} ». La vérification est en cours ou attend son tour.` : lesson.why}
                {lesson.state === "confirmed" && ` · ${lesson.examples} exemples · ${lesson.trained ? "modèle entraîné" : "en attente d'entraînement"}`}
              </div>
              {lesson.sources.length > 0 && <div className="hint">Sources : {lesson.sources.map((s) => { try { return new URL(s).hostname; } catch { return s; } }).join(", ")}</div>}
            </div>
          ))}
        </div>
      )}
      <div className="hint">La vérification cherche sur le web avec DuckDuckGo : la question quitte cette machine, rien d'autre. L'entraînement du modèle n'est pas encore branché : {data?.untrained ?? 0} leçon{(data?.untrained ?? 0) > 1 ? "s" : ""} l'attend{(data?.untrained ?? 0) > 1 ? "ent" : ""}.</div>
    </div>
  );
}
