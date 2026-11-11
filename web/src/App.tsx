import { useEffect, useState } from "react";
import { api } from "./api";
import { Hud } from "./Hud";
import type { Notice } from "./Integrations";
import { CONNECTIONS_STEP, Setup } from "./Setup";
import { useLive } from "./useLive";

export function App() {
  const { snap, setSnap, level, ready } = useLive();
  const [settings, setSettings] = useState<{ open: boolean; step: number; notice: Notice | null }>({ open: false, step: 0, notice: null });
  const refresh = () => api.state().then(setSnap);

  // Coming back from an OAuth provider: /?view=setup&tab=connexions&connected=google (or &error=…)
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (params.get("view") === "setup") {
      const connected = params.get("connected"), error = params.get("error");
      const notice: Notice | null = connected
        ? { kind: "ok", text: `${connected.charAt(0).toUpperCase() + connected.slice(1)} est connecté.` }
        : error ? { kind: "bad", text: error } : null;
      setSettings({ open: true, step: params.get("tab") === "connexions" ? CONNECTIONS_STEP : 0, notice });
      history.replaceState(null, "", "/");
    }
  }, []);

  useEffect(() => { if (snap.assistant) document.title = snap.assistant.toUpperCase(); }, [snap.assistant]);

  const openSettings = (step = 0) => setSettings({ open: true, step, notice: null });
  const closeSettings = () => { setSettings({ open: false, step: 0, notice: null }); refresh(); };

  // The home page comes first, always. Settings open when asked for (a button, or what the home page says is
  // missing), never by themselves — and nothing is shown before the server has said what the real state is,
  // so the settings can no longer flash by on the way to the home page.
  if (!ready) return <div className="app" />;
  if (settings.open) {
    return (
      <div className="app">
        <Setup initialStep={settings.step} notice={settings.notice} onDone={closeSettings} onCancel={closeSettings} />
      </div>
    );
  }
  return (
    <div className="app">
      <Hud snap={snap} level={level} onSettings={() => openSettings(0)} onIntegrations={() => openSettings(CONNECTIONS_STEP)} refresh={refresh} />
    </div>
  );
}
