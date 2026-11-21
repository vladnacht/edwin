import { useEffect, useState } from "react";
import { api } from "./api";
import { Home } from "./Home";
import type { Notice } from "./Integrations";
import { Settings, type SectionId } from "./Settings";
import { useLive } from "./useLive";

export function App() {
  const { snap, setSnap, level, voice, ready } = useLive();
  const [settings, setSettings] = useState<{ open: boolean; section: SectionId; notice: Notice | null }>({ open: false, section: "overview", notice: null });
  const refresh = () => api.state().then(setSnap);

  // Coming back from an OAuth provider: /?view=setup&tab=connexions&connected=google (or &error=…)
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (params.get("view") === "setup") {
      const connected = params.get("connected"), error = params.get("error");
      const notice: Notice | null = connected
        ? { kind: "ok", text: `${connected.charAt(0).toUpperCase() + connected.slice(1)} est connecté.` }
        : error ? { kind: "bad", text: error } : null;
      setSettings({ open: true, section: params.get("tab") === "connexions" ? "connexions" : "overview", notice });
      history.replaceState(null, "", "/");
    }
  }, []);

  useEffect(() => { if (snap.assistant) document.title = snap.assistant.toUpperCase(); }, [snap.assistant]);

  const openSettings = (section: SectionId) => setSettings({ open: true, section, notice: null });
  const closeSettings = () => { setSettings({ open: false, section: "overview", notice: null }); refresh(); };

  // The home page comes first, always. Settings open when asked for (a button, or what the home page says is
  // missing), never by themselves — and nothing is shown before the server has said what the real state is,
  // so the settings can no longer flash by on the way to the home page.
  if (!ready) return <div className="app" />;
  return (
    <div className="app">
      {settings.open
        ? <Settings snap={snap} level={level} initial={settings.section} notice={settings.notice} onClose={closeSettings} />
        : <Home snap={snap} level={level} voice={voice} onOpen={openSettings} refresh={refresh} />}
    </div>
  );
}
