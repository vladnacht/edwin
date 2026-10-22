# E.D.W.I.N.

**Engine for Digital Workflows, Integrations & Notifications**: a personal bilingual (French / English) assistant in the spirit of Tony Stark's JARVIS — named after Edwin Jarvis, the Stark family's butler.
- **At your Mac:** say his name in a sentence (« Edwin, quelle heure est-il ? »), greet him (« Bonjour Edwin »), or clap twice — he answers « Monsieur ? » and listens.
- **From your iPhone (phase 3):** over iMessage.

Claude is the brain (a fast model for the conversation, which delegates development to an *ingénieur* on Opus and dense work to a *stratège* on Fable), ElevenLabs the voice (one bilingual voice: a French speaker fluent in English, so the timbre never changes), and Whisper the ears (local on Apple Silicon or any CPU/GPU; ElevenLabs Scribe in the cloud as a fallback).

The name is a setting (`ASSISTANT_NAME` in `.env`). It is both what he calls himself and the word he wakes up to.

## Start
```bash
uv sync          # once
uv run edwin    # opens http://127.0.0.1:8787
```
On a Mac you can also double-click `Edwin.command`. The first visit opens the **setup wizard** (brain, voice, ears, you, verification): keys are tested live and saved **encrypted** in `data/jarvis.db` (the encryption key lives in the macOS Keychain). No `.env` needed — it remains an optional developer layer, and an explicit environment variable still overrides everything. After the setup, the page shows the **globe**, which breathes at rest, ripples while listening, spins while thinking and pulses with the voice; the assistant runs as a worker process you can stop and start from the page.

## Commands
| Command | What it does |
|---|---|
| `uv run edwin` | Web interface (setup wizard + globe) and the assistant |
| `uv run edwin check` | Health check: ElevenLabs voice, local Whisper + name detection, Claude key + Max login, Hugging Face |
| `uv run edwin chat` | Text chat in the terminal (same brain, memory, reminders) |
| `uv run edwin stop` | Turn it off from any terminal (or say « Edwin, arrête-toi », or Ctrl-C) |
| `uv run edwin voice` | Voice mode. Say his name in your request, or call him (« Edwin ? », « Hey Edwin », two claps), wait for « Monsieur ? », then ask. For 5 s after each reply you can continue without the name |

## How it is wired
- `jarvis/web/server.py`: FastAPI control plane — setup API, live events over WebSocket, worker lifecycle. `web/` is the React + Vite interface; `web/dist` is prebuilt and committed, so users never run npm (developers: `cd web && npm install && npm run build`).
- `jarvis/config.py`: settings = environment > database (web setup) > `.env`. `settings_store.py` + `vault.py` hold the encrypted values.
- `jarvis/web/events.py`: the voice worker streams its state (idle / listening / thinking / speaking, text, audio level) to the server, which animates the globe.
- `jarvis/brain.py`: one persistent Claude Agent SDK session. It uses `CLAUDE_API_KEY` first and falls back to the Claude Code (Max) login on auth/billing errors. It is isolated from your `~/.claude` settings and hooks.
- `jarvis/tools.py`: memory, reminders, iMessage, opening apps/URLs, Apple Shortcuts. Web search is Claude's built-in.
- `jarvis/voice/`:
  - `recorder.py`: microphone input and end of sentence (webrtcvad)
  - `hearing.py`: local Whisper transcription and name detection; nothing leaves the Mac unless the name was said
  - `tts.py`: ElevenLabs, streamed sentence by sentence
  - `loop.py`: ties it together
- `data/` (gitignored):
  - `memory.md`: facts the assistant remembers; you can edit it by hand
  - `jarvis.db`: reminders
  - `logs/jarvis.log`: includes the latency of each voice turn

## Hands: browser and Mac
- **Browser**: Playwright's MCP server (`npm install` at the project root installs it) drives Google Chrome with the assistant's own profile in `data/browser`. Sign in to Google there once; it stays signed in. The `navigateur` specialist uses it for anything inside a web page (write in Gemini, fill forms, upload files).
- **Mac applications**: `jarvis/desktop.py` gives the `ordinateur` specialist a screenshot, clicks, typing, shortcuts, scrolling and drag (Quartz events). macOS asks once for **Screen Recording** and **Accessibility** for the app that launches the assistant.
- Both run on `JARVIS_MODEL_NAVIGATOR` (Sonnet by default: reliable vision and judgement).

## Connections (Google, GitHub, Notion, iMessage) and system permissions
All in the settings page (⚙ Réglages → tab **Connexions**; the HUD's « Connecter » buttons act directly). The **Permissions** card detects the OS (macOS / Windows / Linux), checks each permission for real (screen, accessibility, automation, microphone on macOS; microphone and notes about Wayland on Linux), triggers the system prompts and opens the right settings pane; `uv run edwin permissions [--request]` does the same from a terminal. The **publisher** registers each OAuth application once (client id + secret, saved encrypted); the page shows where and the redirect URI to declare (`http://127.0.0.1:8787/oauth/<provider>/callback`). Every **user** then just clicks « Connecter », approves in the browser and lands back on the page; tokens are stored encrypted and Google's are refreshed automatically (`jarvis/integrations.py`).

## Rules of address
Edwin always uses « vous » and calls you by `OWNER_TITLE` (« Monsieur »), including in his instant phrases (« Un instant, Monsieur. »). Change the title in `.env`; the phrases are regenerated at the next start.

## Tuning
- Conversation feel: `FOLLOW_UP_WINDOW`, `ACK_DELAY` (filler only when Claude is slow) and the 0.6 s end-of-sentence silence live at the top of `jarvis/voice/loop.py` and `recorder.py`.
- Claps: `CLAP_THRESHOLD` (0–32767, default 9000): lower if he misses your claps, higher if noises wake him, 0 to disable.
- Models by role: `JARVIS_MODEL` (conversation, Haiku by default), `JARVIS_MODEL_ENGINEER` (Opus), `JARVIS_MODEL_STRATEGIST` (Fable). The conversation model decides when to delegate.
- Voice: `ELEVENLABS_VOICE_ID` (bilingual, default « Nicolas – French English Male »). `ELEVENLABS_VOICE_ID_FR` / `_EN` exist if you ever want one voice per language; each sentence is pronounced in the language it is written in.
- Hearing: `HEARING=auto|mlx|faster|elevenlabs`. `auto` picks local Whisper on Apple Silicon, faster-whisper elsewhere, ElevenLabs Scribe if neither is available.
- Lighter or faster recognition: `WHISPER_MODEL`, e.g. `mlx-community/whisper-small-mlx`. Smaller models are less accurate in French.
