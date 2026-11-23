export type Status = "offline" | "idle" | "listening" | "hearing" | "thinking" | "answering" | "speaking";

export interface Snapshot {
  configured: boolean;
  worker: "running" | "stopped" | "crashed";
  assistant: string;
  owner_title: string;
  tagline?: string;
  status: Status;
  text: string;
  level: number;
  transcript: { role: "user" | "assistant"; text: string }[];
  system?: { brain: string; engineer: string; strategist: string; navigator?: string; browser?: string; hearing: string; voice: string };
  integrations?: { id: string; label: string; configured: boolean; connected: boolean; account: string }[];
  permissions?: Permission[];
  responsible_app?: string;
  os?: string;
}

export interface Permission {
  id: string;
  label: string;
  ok: boolean;
  detail: string;
  how?: string;
  pane?: string;
}

export interface PermissionsData {
  os: string;
  app: string;
  binary?: string;
  launchd?: boolean;
  permissions: Permission[];
}

/** Start at login through a macOS LaunchAgent (`edwin install`). */
export interface Autostart {
  available: boolean;
  installed: boolean;
  loaded: boolean;
  launchd: boolean;
  plist: string;
  python: string;
  binary: string;
}

export interface SetupData {
  values: Record<string, string>;
  secrets: Record<string, { set: boolean; hint: string }>;
  configured: boolean;
  claude: { loggedIn: boolean; detail: string };
  whisper: { model: string; ready: boolean; downloading: boolean };
  hearing: { backend: string; detail: string; local?: boolean };
}

export interface Result {
  ok: boolean;
  detail: string;
  audio_b64?: string;
  mime?: string;
  clips?: { lang: string; audio_b64: string }[];
  voices?: Voice[];
  models?: string[];
}

export interface Voice {
  voice_id: string;
  name: string;
  preview_url?: string;
  meta: string;
  library: boolean;
}

export interface IMessageStatus {
  configured: boolean;
  connected: boolean;
  detail: string;
  account: string;
  installing?: boolean;
  steps?: { id: string; label: string; ok: boolean; detail: string }[];
}

export interface DiscordStatus {
  configured: boolean;
  connected: boolean;
  detail: string;
  account: string;
  application_id?: string;
  invite_url?: string;
  steps?: { id: string; label: string; ok: boolean; detail: string }[];
}

export interface Provider {
  id: string;
  label: string;
  configured: boolean;
  connected: boolean;
  account: string;
  connected_at: string;
  redirect_uri: string;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...init });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}

/** An MCP server, an agent or a plugin of the owner's own. `secrets` holds the names of its keys with a hint, never a value. */
export interface Extension {
  name: string; label: string; description: string; kind: "stdio" | "http" | "agent" | "plugin"; instructions: string;
  command: string; url: string; path: string; secrets: Record<string, string>; model: string; enabled: boolean; specialist?: string;
  /** A plugin: what its folder brings (`words`: what its specialist reads each time it starts)… */
  provides?: { plugin: string; version: string; skills: string[]; commands: string[]; agents: string[]; hooks: string[]; servers: string[]; words: number };
  /** …or why the folder is not a plugin any more. */
  broken?: string;
}
export type ExtensionDraft = Omit<Extension, "specialist" | "provides" | "broken">;

/** A correction the owner made, and what its verification found. `examples` is how many training examples it has. */
export interface Lesson {
  id: number; question: string; wrong: string; right: string; state: "pending" | "confirmed" | "contested";
  why: string; sources: string[]; examples: number; trained: boolean;
}

export type Resources = {
  total_mb: number; budget_mb: number; cpu: number; mode: "stopped" | "standby" | "awake";
  machine: { ram_mb: number; available_mb: number; cores: number };
  parts: { id: string; label: string; mb: number; budget_mb: number; cpu: number; processes: number; state: "ok" | "tight" | "over" }[];
  local_model_mb?: number;  // the local model's server (LM Studio, Ollama): shown beside the budget, not counted in it
};

export const api = {
  state: () => call<Snapshot>("/api/state"),
  resources: () => call<Resources>("/api/resources"),
  setup: () => call<SetupData>("/api/setup"),
  save: (values: Record<string, string>) =>
    call<{ ok: boolean; detail?: string }>("/api/setup", { method: "POST", body: JSON.stringify({ values }) }),
  complete: () => call<{ ok: boolean }>("/api/setup/complete", { method: "POST" }),
  test: (service: string) => call<Result>(`/api/test/${service}`, { method: "POST" }),
  voices: (q = "") => call<Result>(`/api/voices?q=${encodeURIComponent(q)}`),
  extensions: () => call<{ extensions: Extension[] }>("/api/extensions"),
  saveExtension: (extension: ExtensionDraft) =>
    call<{ ok: boolean; detail?: string; name?: string }>("/api/extensions", { method: "POST", body: JSON.stringify(extension) }),
  deleteExtension: (name: string) => call<{ ok: boolean }>(`/api/extensions/${encodeURIComponent(name)}`, { method: "DELETE" }),
  testExtension: (name: string) => call<Result>(`/api/extensions/${encodeURIComponent(name)}/test`, { method: "POST" }),
  lessons: () => call<{ enabled: boolean; untrained: number; lessons: Lesson[] }>("/api/lessons"),
  deleteLesson: (id: number) => call<{ ok: boolean }>(`/api/lessons/${id}`, { method: "DELETE" }),
  localModels: (url = "") => call<Result>(`/api/local/models?url=${encodeURIComponent(url)}`),
  claudeLogin: () => call<Result>("/api/claude/login", { method: "POST" }),
  claudeStatus: () => call<{ loggedIn: boolean; detail: string }>("/api/claude/status"),
  whisperStatus: () => call<{ ready: boolean; downloading: boolean }>("/api/whisper/status"),
  whisperDownload: () => call<Result>("/api/whisper/download", { method: "POST" }),
  workerStart: () => call<{ ok: boolean; detail?: string }>("/api/worker/start", { method: "POST" }),
  workerStop: () => call<{ ok: boolean }>("/api/worker/stop", { method: "POST" }),
  integrations: () => call<{ providers: Provider[] }>("/api/integrations"),
  permissions: () => call<PermissionsData>("/api/permissions"),
  requestPermissions: () => call<PermissionsData>("/api/permissions/request", { method: "POST" }),
  openPermission: (id: string) => call<{ ok: boolean }>(`/api/permissions/open/${id}`, { method: "POST" }),
  revealBinary: () => call<{ ok: boolean }>("/api/permissions/reveal", { method: "POST" }),
  autostart: () => call<Autostart>("/api/autostart"),
  autostartEnable: () => call<Autostart & { ok: boolean; detail: string }>("/api/autostart/enable", { method: "POST" }),
  autostartDisable: () => call<Autostart & { ok: boolean; detail: string }>("/api/autostart/disable", { method: "POST" }),
  imessageStatus: (fresh = false) => call<IMessageStatus>(`/api/imessage/status?fresh=${fresh}`),
  imessageInstall: () => call<Result>("/api/imessage/install", { method: "POST" }),
  imessageDetect: () => call<Result>("/api/imessage/detect", { method: "POST" }),
  imessageTest: () => call<Result>("/api/imessage/test", { method: "POST" }),
  discordStatus: (fresh = false) => call<DiscordStatus>(`/api/discord/status?fresh=${fresh}`),
  discordTest: () => call<Result>("/api/discord/test", { method: "POST" }),
  discordCall: () => call<Result>("/api/discord/call", { method: "POST" }),
  disconnect: (provider: string) => call<{ ok: boolean }>(`/api/integrations/${provider}/disconnect`, { method: "POST" }),
};

/** Play audio clips one after the other (the voice test returns a French and an English sample). */
export async function playClips(r: Result): Promise<void> {
  const clips = r.clips ?? (r.audio_b64 ? [{ lang: "fr", audio_b64: r.audio_b64 }] : []);
  for (const clip of clips) {
    await new Promise<void>((done) => {
      const audio = new Audio(`data:${r.mime ?? "audio/mpeg"};base64,${clip.audio_b64}`);
      audio.onended = () => done();
      audio.onerror = () => done();
      audio.play().catch(() => done());
    });
  }
}
