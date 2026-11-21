import { useEffect, useState } from "react";

/** How much the head may move: all of it, a slow version, or one still picture per state. */
export type Motion = "anime" | "econome" | "fixe";
export const MOTIONS: { id: Motion; label: string; detail: string }[] = [
  { id: "anime", label: "Animé", detail: "au plus 15 images par seconde au repos, 24 en conversation, 30 quand il parle" },
  { id: "econome", label: "Économe", detail: "8 images par seconde au plus, anneaux immobiles" },
  { id: "fixe", label: "Image fixe", detail: "une image par état, aucun mouvement" },
];

const KEY = "edwin.head.motion";
const listeners = new Set<(m: Motion) => void>();
let memory: Motion = "anime";  // used as is when the browser refuses its storage (private window, blocked site data)

function read(): Motion {
  try {
    const saved = window.localStorage.getItem(KEY);
    if (saved === "anime" || saved === "econome" || saved === "fixe") memory = saved;
  } catch { /* no storage: the choice lasts for this page only */ }
  return memory;
}

/** The owner's choice for the head's animation, remembered in this browser. */
export function useMotion(): [Motion, (m: Motion) => void] {
  const [motion, setMotion] = useState<Motion>(read);
  useEffect(() => {
    listeners.add(setMotion);
    return () => { listeners.delete(setMotion); };
  }, []);
  const choose = (m: Motion) => {
    memory = m;
    try { window.localStorage.setItem(KEY, m); } catch { /* kept in memory */ }
    listeners.forEach((l) => l(m));
  };
  return [motion, choose];
}
