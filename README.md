# E.D.W.I.N.

**Engine for Digital Workflows, Integrations & Notifications**: a personal bilingual (French / English) assistant in the spirit of Tony Stark's JARVIS — named after Edwin Jarvis, the Stark family's butler.
- **At your Mac:** say his name in a sentence (« Edwin, quelle heure est-il ? »), greet him (« Bonjour Edwin »), or clap twice — he answers « Monsieur ? » and listens.
- **From your iPhone:** over iMessage, in your own « to myself » thread, and/or over Discord, in a private conversation with his bot (text and voice memos both ways), plus a weekday morning briefing. You can also talk with him live in a Discord voice channel, and he calls you there for what cannot wait.
- **Of his own accord:** a failed deployment, an important mail, a meeting in ten minutes — he writes to the phone without being asked (iMessage, Discord or both: `PREFERRED_CHANNEL`).

Claude is the brain (a fast model for the conversation, which delegates development to an *ingénieur* on Opus and dense work to a *stratège* on Fable), ElevenLabs the voice (one bilingual voice: a French speaker fluent in English, so the timbre never changes), and Whisper the ears (local on Apple Silicon or any CPU/GPU; ElevenLabs Scribe in the cloud as a fallback).

The name is a setting (`ASSISTANT_NAME` in `.env`). It is both what he calls himself and the word he wakes up to.

## Start
```bash
uv sync          # once
uv run edwin    # opens http://127.0.0.1:8787
```
On a Mac you can also double-click `Edwin.command`, or have him start at login (`uv run edwin install`, see below). The page always opens on the **home page**. On the first visit he says there that he is not set up yet, and the button under his words opens the **settings** (brain, voice, ears, you, connections, alerts, resources and standby, permissions, verification): keys are tested live and saved **encrypted** in `data/jarvis.db` (the encryption key lives in the macOS Keychain). No `.env` needed — it remains an optional developer layer for the other settings, and an explicit environment variable still overrides those. Keys and tokens are read from the database only: one left in `.env` is moved there at the next start and removed from the file. Once set up, the home page shows his **head**, a wireframe bust that sleeps on standby, turns an ear to you while listening, looks up while thinking and moves its jaw with his voice; his words light up under it as he says them, with what he heard, the last exchanges, what he uses of his memory budget, his connections and the system permissions around it. There is no input field: you talk to him. The assistant runs as a worker process you can stop and start from the page.

## Commands
| Command | What it does |
|---|---|
| `uv run edwin` | Web interface (home page with his head + settings) and the assistant (`serve --no-browser` to not open the page) |
| `uv run edwin install` / `uninstall` | macOS: start at login through a LaunchAgent, or stop doing so (see « Start at login ») |
| `uv run edwin check` | Health check: ElevenLabs voice, local Whisper + name detection, Claude key + Max login, Hugging Face |
| `uv run edwin chat` | Text chat in the terminal (same brain, memory, reminders) |
| `uv run edwin stop` | Turn it off from any terminal (or say « Edwin, arrête-toi », or Ctrl-C) |
| `uv run edwin alerts [--send]` | One sweep of the proactive alerts (failed deployments, important mail, meetings): dry run, or really sent and recorded with `--send` |
| `uv run edwin voice` | Voice mode. Say his name in your request, or call him (« Edwin ? », « Hey Edwin », two claps), wait for « Monsieur ? », then ask. For 5 s after each reply you can continue without the name |

## Tests
```bash
uv sync                  # once: installs the dev tools (pytest, ruff) with everything else
uv run pytest            # unit tests, a second or so
uv run ruff check .      # lint: classic rules + import order (uv run ruff check . --fix tidies imports)
```
The suite covers the logic that needs neither hardware nor network: the filters on what Whisper invents and the detection of his name (`hearing.py`), language guessing and sentence splitting (`tts.py`), the morning-briefing window (`scheduler.py`), keys, Unicode, the pointer, scrolling, screens and the action journal for the Mac (`desktop.py`), which elements of a window are listed, their text and menu paths (`ax.py`), delegations kept in the foreground (`brain.py`), budgets with their tenth of tolerance, what is trimmed and what is stopped, and standby (`resources.py`), the iMessage self-thread and his invisible signature (`channels/imessage.py`), who the Discord bot answers, voice memos, the voice-bubble fallback, calls and the card's checks (`channels/discord.py`, with mocked Discord), the live conversation in a voice channel — the wire to the Node process, audio conversions, his voice cutting in, the goodbye (`channels/discord_live.py`), the hand-over of urgent mail (`watch.py`), where his messages go (`outbox.py`), the settings layers (`config.py`), the encrypted settings store (`vault.py`, `settings_store.py`) and the rate limits on live events (`web/events.py`). It runs on Linux as well as macOS: `tests/conftest.py` points the data folder to a temporary one, replaces `sounddevice` with a stub, and hands the tests a fake Quartz and an in-memory encryption key, so nothing touches your microphone, your Keychain or your `data/`.

The same two commands run in GitHub Actions on every pull request and on `develop` (`.github/workflows/ci.yml`), together with a check that `web/dist` is exactly what `web/` builds: if you change the interface, run `cd web && npm run build` and commit the result.

## How it is wired
- `jarvis/web/server.py`: FastAPI control plane — setup API, live events over WebSocket, worker lifecycle. `web/` is the React + Vite interface (`Home.tsx`, `Settings.tsx`, `Integrations.tsx`, the head in `head/Head.tsx`); `web/dist` is prebuilt and committed, so users never run npm (developers: `cd web && npm install && npm run build`). Nothing is fetched from the network when the page loads: the fonts (Geist and Geist Mono, SIL Open Font License 1.1, from the `@fontsource-variable` packages) are bundled into `web/dist`. The head's mesh (`web/src/head/bust.json`) is a reduced version of the ICT FaceKit head model (USC Institute for Creative Technologies, MIT licence, kept next to it in `LICENSE-ICT-FaceKit.txt`); it is drawn on a plain 2D canvas, without any 3D library.
- `jarvis/config.py`: settings = environment > database (web setup) > `.env`, except keys and tokens, which come from the database only. `settings_store.py` + `vault.py` hold the encrypted values.
- `jarvis/web/events.py`: the voice worker streams its state (idle / listening / thinking / speaking, text, audio level) to the server, which animates his head on the home page.
- `jarvis/brain.py`: one persistent Claude Agent SDK session. It uses `CLAUDE_API_KEY` first and falls back to the Claude Code (Max) login on auth/billing errors. It is isolated from your `~/.claude` settings and hooks.
- `jarvis/extensions.py`: any MCP server (a command on this machine, or a remote address) or an agent of your own, added in Réglages → Extensions. Each one is a specialist the brain delegates to (`ext_<name>`) and that carries its own server: the engine starts the server when the specialist starts and stops it when the specialist is done, so nothing of an extension runs, or weighs on the conversation's context, while it is not used. An extension is kept whole in the database, encrypted (its keys with it); the page shows which keys exist, never their value, and « Essayer » starts the server alone and lists its tools. The server refuses any request that changes something unless it comes from its own page on this machine.
- `jarvis/local_model.py`: a local model as the brain instead of Claude (Réglages → Cerveau, or `BRAIN=local`). The engine stays the same: its CLI is pointed at the Anthropic-compatible interface (`/v1/messages`) that LM Studio, Ollama and llama.cpp serve, so the tools, the specialists and the MCP servers are unchanged. One model then does everything, the web search goes away (it is a service of Anthropic's), and a server that does not answer is said aloud: he never falls back to Claude by himself. The settings page lists the server's models and tries the chosen one: it must answer and call a tool. The server's memory is shown beside his budget, not counted in it. Claude remains the default.
- `jarvis/autostart.py`: the macOS LaunchAgent (`edwin install`) and the « Lancer Edwin à l'ouverture de session » switch.
- `jarvis/tools.py`: memory, reminders, `message_owner`, `call_owner` (Discord), opening apps/URLs, Apple Shortcuts. Web search is Claude's built-in.
- `jarvis/channels/`: `imessage.py` and `discord.py`, the phone channels; `jarvis/outbox.py` sends his own messages (reminders, briefing, alerts, `message_owner`) to the active ones according to `PREFERRED_CHANNEL`.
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
- **Browser**: Playwright's MCP server (`npm install` at the project root installs it) drives Google Chrome with the assistant's own profile in `data/browser`. Sign in to Google there once; it stays signed in. The `navigateur` specialist uses it for anything inside a web page (write in Gemini, fill forms, upload files). The bridge only runs **on demand**: it is switched off as soon as the session starts and switched on (150 ms) the first time the `navigateur` is called, then stopped again, Chrome included, after ten minutes without a browser action (`BROWSER_IDLE` in `brain.py`).
- **The Mac, used the way a person uses it**: `jarvis/desktop.py` gives the `ordinateur` specialist eyes on every screen (`screens`, `screenshot` of the screen showing the front window or of any other, `zoom` on a detail, `windows`), hands (`move` to hover, `click` with double, triple and modifier keys, `scroll`, `drag`, `type_text`, `press_keys`, `clipboard_read` / `clipboard_write`, `wait`) and, through macOS accessibility (`jarvis/ax.py`), the names of things: `ui_elements` lists a window's buttons, fields and links with numbers, `ui_click` clicks one, `ui_read` reads the text of a whole window without scrolling it, `menu` picks an item of the menu bar by its path. This works in native applications and in Electron ones (Claude, Discord, Slack, VS Code), which publish their content once their window is in front. A scroll says when nothing moved, a click says what it landed on, and every action is appended to `data/logs/desktop.jsonl` so you can read afterwards what was done. He asks before anything irreversible and never types a password or a card number. macOS asks once for **Screen Recording** and **Accessibility** for the app that launches the assistant.
- Both run on `JARVIS_MODEL_NAVIGATOR` (Sonnet by default: reliable vision and judgement).

## iMessage
No new Apple ID: the assistant uses the Messages account already signed in on this Mac and only reads your « to myself » thread. Settings → Connexions → iMessage walks through it: install `imsg` (Homebrew), grant **Full Disk Access** to the app that launches the assistant, enter your own number or Apple ID e-mail, « Détecter » finds the thread, « Envoyer un message test » checks sending (macOS asks once to let the app control Messages). His messages carry an invisible mark so he never answers himself. Voice memos are transcribed locally and answered with text plus an audio reply; `message_owner`, reminders and the morning briefing (`BRIEFING_TIME`, weekdays) use the same thread. Code: `jarvis/channels/imessage.py`.

## Discord
An **official bot** from the Discord developer portal, never your account or a second user account: automating a user account (a « self-bot ») is forbidden by Discord's rules and gets accounts banned. A bot cannot be your friend and can only write to people it shares a server with, so you give it a small private server of its own. The bot opens an outgoing connection to Discord (nothing listens on the Mac), answers **your private messages only** (`DISCORD_OWNER_ID`) and ignores everything else.

What it does (code: `jarvis/channels/discord.py`):
- **Text**: you write to the bot in private, he answers there (`canal: discord`).
- **Voice memos**: Discord's memos (OGG/Opus) are decoded with PyAV and transcribed by the local Whisper; he answers in text and with his ElevenLabs voice, as a real voice bubble when Discord accepts it from the bot (the upload-slot protocol, flag 8192), otherwise as an mp3 attachment.
- **His own messages**: `message_owner`, reminders, the morning briefing and the proactive alerts go to iMessage, Discord or both, per `PREFERRED_CHANNEL` (`imessage` by default, so nothing changes with iMessage alone; when the preferred channel is not set up or a send fails, the other active one is used).
- **Talking live** (`jarvis/channels/discord_live.py`): enter the voice channel of your private server and he joins you within a few seconds, listens and answers aloud, like a phone call. Your voice has priority: speak while he is thinking or talking and he goes quiet at once and listens; « merci, à tout à l'heure » ends the conversation, and he also leaves when you do or after two minutes of silence. discord.py cannot hear a voice channel yet (calls are end-to-end encrypted), so for the length of a call only, a small Node process (`discord_voice.mjs`, `npm install` at the project root) holds the voice connection and carries the Opus packets; hearing, thinking and speaking stay in Python, with the same Whisper and voice as at the Mac.
- **Calls** (`call_owner`, kept for what cannot wait or when you ask): a bot cannot ring a phone, so he joins the voice channel, sends « Monsieur, je vous appelle » with the channel's link (a notification on your phone: one tap to open, one to join) and waits about a minute. When you join he tells you what it is about and the two of you talk; if you do not come, the message is left as text and audio. With `ALERTS_CALLS` (on by default), each new important mail is also handed to him with its first lines: he calls only when he judges it cannot wait, and never between 23:00 and 07:00. Without Node the call is one way: he reads the message and leaves. The card's « Appel test » is always one way (it runs outside the assistant).
- Voice needs libopus (`brew install opus`; if it is missing, the copy bundled with PyAV is used) and the DAVE end-to-end encryption that Discord requires since March 2026, handled by discord.py 2.7.1 with `davey` (pinned below 0.2: davey 0.2.0 makes discord.py 2.7.1 silent).

What you do yourself, once (Réglages → Connexions → Discord walks through it):
1. On https://discord.com/developers/applications, signed in with **your own** account: « New Application », named like the assistant.
2. Tab **Bot**: « Reset Token », copy the token and paste it into the card's « Jeton du bot » field (saved encrypted in `data/jarvis.db`). Leave « Message Content Intent » off: private messages to the bot carry their content without it.
3. In the Discord app: « + » → « Créer un serveur » → « Pour moi et mes amis ». That is your private server with the bot; it already has a voice channel.
4. Discord settings → Advanced → **Developer Mode**, then right-click your name → « Copier l'identifiant de l'utilisateur », and paste it into « Votre identifiant Discord ».
5. « Enregistrer et vérifier », then « Lien d'invitation »: pick your private server and authorise (the link asks only for view, send, attach files, read history, connect and speak).
6. The checklist should show: connected as the bot, common server found, private messages possible, voice channel found, libopus present, live conversation available. The server and the voice channel are found automatically when the bot is on one server (otherwise give their ids under « Réglages avancés »).
7. Switch « Canal Discord actif » on, choose where he writes to you, restart the assistant (■ then ▶), then « Message test » and « Appel test » (touch the notification on your iPhone, then « Rejoindre le vocal »). On the iPhone, keep Discord's notifications on for direct messages.

## Proactive alerts
Once iMessage or Discord is set up, the voice worker keeps a quiet watch (`jarvis/watch.py`): one sweep every three minutes, never a tight loop, so it costs nothing at rest. Three watches, each with its own switch in the iMessage card (Réglages → Connexions); they go where `PREFERRED_CHANNEL` says, on by default and applied without a restart:
- **Déploiements** (`ALERTS_DEPLOYS`): a GitHub Actions run that failed since the last sweep, in any repository pushed within the last seven days → « Monsieur, le déploiement *workflow* de *dépôt* a échoué sur *branche* : *lien* ».
- **Mails importants** (`ALERTS_MAIL`): new unread mail marked important in the primary inbox (`in:inbox category:primary is:important is:unread`) → sender and subject, one line per mail, grouped in a single message when several arrive together.
- **Réunions** (`ALERTS_MEETINGS`): an event of the primary calendar starting in ten minutes → title, time and Meet link. Declined and all-day events are skipped.

Everything sent is recorded in `data/jarvis.db` (table `alerts`), so an alert is never sent twice, even after a restart. Between 23:00 and 07:00 only meeting reminders go out; failures and mail from the night are reported after 07:00 (within 24 hours). GitHub and Google must be connected; if one is not, that watch simply logs a warning once and the others keep running. `uv run edwin alerts` runs one sweep by hand and prints what would be sent (dry run, nothing recorded); `uv run edwin alerts --send` really sends and records it, handy to test with an event created ten minutes ahead or a mail to yourself marked important.

## Connections (Google, GitHub, Notion, iMessage, Discord) and system permissions
All in the settings page (« Réglages » → section **Connexions**; the home page's « Connecter » buttons act directly). The **Permissions** section detects the OS (macOS / Windows / Linux), checks each permission for real (screen, accessibility, automation, microphone on macOS; microphone and notes about Wayland on Linux), triggers the system prompts and opens the right settings pane; `uv run edwin permissions [--request]` does the same from a terminal. The **publisher** registers each OAuth application once (client id + secret, saved encrypted); the page shows where and the redirect URI to declare (`http://127.0.0.1:8787/oauth/<provider>/callback`). Every **user** then just clicks « Connecter », approves in the browser and lands back on the page; tokens are stored encrypted and Google's are refreshed automatically (`jarvis/integrations.py`).

## Start at login (launchd)
`uv run edwin install` writes `~/Library/LaunchAgents/com.edwin.assistant.plist` and loads it: launchd runs `.venv/bin/python -m jarvis serve --no-browser` from the project folder at every login (and right away), restarts it after a crash (not after a deliberate stop), and keeps its output in `data/logs/launchd.out.log` / `launchd.err.log`. The page then answers on http://127.0.0.1:8787 and starts the worker as usual. `uv run edwin uninstall` removes it; the switch **Lancer Edwin à l'ouverture de session** (⚙ Réglages → Connexions) does the same from the page. If a server you started by hand is still running, launchd's copy retries every 30 s and takes over as soon as yours stops. Useful: `launchctl kickstart -k gui/$UID/com.edwin.assistant` restarts it, `launchctl print gui/$UID/com.edwin.assistant` shows its state.

**Permissions change hands.** macOS attributes Screen Recording, Accessibility, Microphone, Automation and Full Disk Access to the *application* that launched the process: Terminal or Claude when you run `uv run edwin` from there. Under launchd there is no application above the assistant, so the permissions belong to the Python binary itself (`~/.local/share/uv/python/…/bin/python3.13`, shown by the Permissions card as « Python (launchd) » with its path, and by `uv run edwin permissions`) — and what you granted to Terminal or Claude does **not** carry over. To grant them again, with the assistant running under launchd: on the Permissions card, « Demander les permissions manquantes » makes macOS show its prompts for Screen Recording, Accessibility and the microphone (the binary is added to the lists; tick it there, Accessibility asks for your password). Full Disk Access has no prompt: open the pane, press « + », press ⌘⇧G and paste the binary's path (« Révéler le binaire dans le Finder » on the card shows it), then restart the assistant (■ then ▶). The first iMessage send asks once to control Messages. If you later move the project or recreate `.venv` (`uv sync` after a Python upgrade changes the binary), run `uv run edwin install` again and re-grant.

## Rules of address
Edwin always uses « vous » and calls you by `OWNER_TITLE` (« Monsieur »), including in his instant phrases (« Un instant, Monsieur. »). Change the title in `.env`; the phrases are regenerated at the next start.

## Resources and performance
Measured on an Apple Silicon MacBook: at rest the assistant process uses ~0.3 % CPU; while people talk in the room without addressing it, ~5 %. Three choices keep it cool enough for an 8 GB machine with a modest CPU:
- **Two-stage hearing**: a small Whisper model (`WHISPER_QUICK_MODEL`, ~150 MB) reads ambient speech about once a second just to notice the name; the full model only works on what is addressed to the assistant (and confirms a wake-up before taking over).
- **The web server stays light**: it never loads the speech or voice stacks; the assistant runs as a separate worker you can stop from the page.
- **His head** is drawn at most 24 times a second while he listens, thinks or speaks, and not at all on standby, when stopped or when the tab is hidden: it then keeps one still picture. « Réglages » → **Ressources et veille** lets you choose between animated, economical (8 pictures a second, nothing else moves) and a still picture per state — a choice kept in the browser — and the system's « reduce motion » setting forces the still picture.
### Standby, and a ceiling for every part
At rest he is on **standby**: the microphone and the small speech model, nothing else. Hearing his name (or two claps, or a message from the phone) wakes the rest — the full speech model, then the Claude session, which starts connecting while you are still speaking. A closing phrase (« OK, merci, à tout à l'heure ») puts everything down again at once; so do `STANDBY_AFTER` seconds without an exchange (300 by default). The conversation is kept: the session resumes where it was.

`jarvis/resources.py` is the governor. Every five seconds (twice a second near a limit) it measures the real memory of each part of the assistant and compares it with its budget, in MB: voice and listening 1 400, the Claude session 450, the browser 1 024, a Discord call 250. A budget is a ceiling with a tenth of tolerance: **at the budget** the part is asked to trim (the full speech model is unloaded, caches dropped); **past budget × 1.1** it is stopped — the browser is closed, the session put down — and comes back the next time it is needed; he is told what was stopped and says so if it matters. The same rule holds for the whole: `RESOURCE_BUDGET_MB`, by default three tenths of the machine's memory (2.4 GB on an 8 GB machine), the browser giving way first. It is plain code, not a language model: a limit has to hold within seconds and cost nothing (one measure is about 20 ms). It runs on macOS, Linux and Windows (`psutil`); on macOS the figure is the physical footprint, which counts what the GPU holds for the speech models and that RSS misses. The page shows the figures (Ressources), he can read them himself (`resource_usage`: « combien consommez-vous ? »), and every action is journalled in `data/logs/resources.jsonl`.

Measured on an Apple Silicon Mac (physical footprint of the worker's process tree):

| | before | now |
|---|---|---|
| At rest | about 2.5 GB (both speech models and their buffer cache 2.1 GB, Claude session 0.26 GB) | 0.45 to 0.76 GB on standby |
| In conversation | the same | about 1.4 GB (worker with the full model 1.1 GB, Claude session 0.26 GB) |
| First word of the reply | 0.9 s | 0.9 s when awake; 1 to 1.5 s more on the first reply after standby (the session reconnects; the full speech model itself is back in 0.2 s) |

Most of the gain is one setting: MLX kept over a gigabyte of freed buffers for reuse, and 64 MB proved as fast. What standby cannot give back yet: once the speech library has been used, about 300 MB stay with the worker until it restarts (moving recognition to its own process would return them). The browser adds 300 MB to 1 GB while a page is open, within its ceiling. For a weaker machine, choose `whisper-small` in the Oreilles step, or the cloud engine (ElevenLabs Scribe), which needs no local model at all.

## Tuning
- Conversation feel: `FOLLOW_UP_WINDOW`, `ACK_DELAY` (filler only when Claude is slow) and the 0.6 s end-of-sentence silence live at the top of `jarvis/voice/loop.py` and `recorder.py`.
- Claps: `CLAP_THRESHOLD` (0–32767, default 9000): lower if he misses your claps, higher if noises wake him, 0 to disable.
- Models by role: `JARVIS_MODEL` (conversation, Haiku by default), `JARVIS_MODEL_ENGINEER` (Opus), `JARVIS_MODEL_STRATEGIST` (Fable). The conversation model decides when to delegate.
- Voice: `ELEVENLABS_VOICE_ID` (bilingual, default « Nicolas – French English Male »). `ELEVENLABS_VOICE_ID_FR` / `_EN` exist if you ever want one voice per language; each sentence is pronounced in the language it is written in.
- Hearing: `HEARING=auto|mlx|faster|elevenlabs`. `auto` picks local Whisper on Apple Silicon, faster-whisper elsewhere, ElevenLabs Scribe if neither is available.
- Lighter or faster recognition: `WHISPER_MODEL`, e.g. `mlx-community/whisper-small-mlx`. Smaller models are less accurate in French.
