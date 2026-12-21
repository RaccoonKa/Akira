<p align="center">
  <img src="docs/readme/hero_v3.svg" alt="Akira — AI Voice Assistant & Desktop Studio" width="100%"/>
</p>

<p align="center">
  <a href="https://github.com/RaccoonKa/Akira/releases"><img src="https://img.shields.io/badge/RELEASE-v6.0.1-facc15?style=for-the-badge&logo=github&logoColor=090b12&labelColor=181c29" alt="Release v6.0.1"/></a>
  <img src="https://img.shields.io/badge/PYTHON-3.11%20%7C%203.12-fb923c?style=for-the-badge&logo=python&logoColor=white&labelColor=181c29" alt="Python"/>
  <img src="https://img.shields.io/badge/GUI-PyQt6%20Studio-facc15?style=for-the-badge&logo=qt&logoColor=white&labelColor=181c29" alt="PyQt6"/>
  <img src="https://img.shields.io/badge/ONNX-CUDA%20%2B%20DirectML-67e8f9?style=for-the-badge&logo=onnx&logoColor=white&labelColor=181c29" alt="ONNX Runtime"/>
  <img src="https://img.shields.io/badge/TTS-Piper%20INT8-a78bfa?style=for-the-badge&labelColor=181c29" alt="Piper TTS"/>
  <img src="https://img.shields.io/badge/OS-Windows%20%7C%20Linux%20Mint-f43f5e?style=for-the-badge&logo=linux&logoColor=white&labelColor=181c29" alt="OS"/>
  <a href="LICENSE"><img src="https://img.shields.io/badge/LICENSE-MIT-94a3b8?style=for-the-badge&labelColor=181c29" alt="License MIT"/></a>
</p>

<p align="center">
  <b>Akira</b> is a cross-platform autonomous desktop AI assistant, creative multimodal Studio, and remote PC hub.<br>
  Engineered around a <b>hybrid privacy-first architecture</b>: offline ONNX speech recognition, NLU, face &amp; voice biometrics,<br>
  gesture control, sentiment analysis, and neural TTS run <b>100% locally on your hardware</b> — while deep reasoning,<br>
  multi-document analysis, and generative art/music tap into frontier cloud LLMs.
</p>

> ### 📖 For Users
> If you use Akira every day and want a quick, jargon-free guide to voice commands, Studio mode, music & cinema playback, long-term memory, and the Telegram bot, open the **[Full User Guide (Markdown, RU)](docs/USER_GUIDE.md)** or download the formatted **[PDF User Guide (docs/USER_GUIDE.pdf)](docs/USER_GUIDE.pdf)**.

<p align="center">
  <img src="docs/readme/emotions.svg" alt="Akira Emotional Aura Spectrum" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/divider.svg" alt="divider" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/section_features.svg" alt="Core Capabilities" width="100%"/>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎙️ Speech Pipeline, Ambient Chatter &amp; Game Shield</h3>
      <ul>
        <li><b>Silero VAD + GigaAM-v4 INT8 ONNX STT:</b> Instant local Russian/English speech recognition with native punctuation, pre-roll buffering, and adaptive Night Whisper sensitivity — zero cloud STT lag.</li>
        <li><b>JointNLU &amp; Emotion Classifier (ONNX):</b> Intent routing and real-time emotional tone detection running locally on CUDA/DirectML/CPU.</li>
        <li><b>Piper INT8 Neural TTS:</b> GPU-accelerated synthesis with clause-level pacing, live laughter injection, stage-action filtering, orthoepic pronunciation dictionary, and automatic <b>Night Whisper Mode (21:00–06:00)</b>.</li>
        <li><b>Proactive Director &amp; Chattiness Presets:</b> Configurable initiative (<i>Quiet / Balanced / Chatty</i> with ambient spoken remarks), health-care check-ins, and server-synced follow-up timers.</li>
        <li><b>Game / Discord Anti-False-Trigger Filter &amp; Voiceprint ID:</b> Prefix gating + acoustic biometrics verify the owner's voice and ignore teammates, streams, or speaker playback.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🎨 Akira Studio, Multi-LLM &amp; Auto-Healing</h3>
      <ul>
        <li><b>Modern PyQt6 Workspace:</b> Smooth inertial scrolling in both main chat and Studio, unified jitter-free expansion, SQLite history drawer with auto ID compaction, and real-time title generation.</li>
        <li><b>Multi-File Attachments (Up to 10 Files):</b> Attach up to <b>10 files simultaneously</b> via paperclip or Drag &amp; Drop (code, PDF, DOCX, logs, images) in a chip strip, while compact chat supports quick 1-file analysis.</li>
        <li><b>AI Art &amp; 48 kHz Neural Music Studio:</b> Text-to-Image / multi-reference Image-to-Image (with digital ether shimmer &amp; scan-line reveal) plus stereo 48 kHz song synthesis with waveform seek bar and MP3 export.</li>
        <li><b>Multi-LLM Core, Hyperfocus, Kaiho &amp; <code>ModelResolver</code>:</b> Fluid switching between <code>Hikari</code> (GigaChat), <code>Kasumi</code> (DeepSeek Flash), <code>Ginga</code> (DeepSeek Pro), <code>Uchū</code> (Gemini Neon), and Studio-only <code>Kaiho</code> (compact direct mode) via RouterAI — with lightweight <b>Hyperfocus Mode</b> for <code>ide_bridge</code> &amp; Studio <code>Uchū</code>, lazy VPS config + live <code>/v1/models</code> auto-healing, language guards, and prompt-leak protection.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🧠 Unified Memory, Open Loops &amp; Studio FTS5</h3>
      <ul>
        <li><b>Structured User Portrait (v3):</b> Automatically maintains a categorized long-term portrait across 5 domains (<i>identity</i>, <i>tech &amp; projects</i>, <i>preferences</i>, <i>goals</i>, <i>relationship</i>), editable directly in Settings.</li>
        <li><b>Open Loops &amp; Episodic Chronicle:</b> Tracks unfinished user plans with gentle 6-hour cooldown follow-ups (72h TTL) and keeps a 21-day episodic diary of shared milestones.</li>
        <li><b>SQLite FTS5 Archive Search:</b> Instant BM25 full-text recall across past Akira Studio threads on natural prompts like <i>"remember what port we configured"</i> — works from both desktop and Telegram.</li>
        <li><b>Cross-Device Continuity &amp; 60-Message Context:</b> Desktop and Telegram share a 60-message (28k-char capped) conversation window, two-layer cloud memory cards, and seamless 4-hour cross-device greetings.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>💻 Local IDE Bridge (VS Code &amp; Antigravity IDE)</h3>
      <ul>
        <li><b>OpenAI-Compatible Local Server:</b> Runs on <code>http://127.0.0.1:11435/v1</code> (auto-scans free ports, one-click URL copy in Settings) for <b>Cline</b>, <b>Roo Code</b>, <b>Continue</b>, and <b>Google Antigravity IDE</b>.</li>
        <li><b>Smart Routing, Hyperfocus &amp; Context Trimming:</b> Exposes <code>akira-auto</code> (dynamic router), <code>akira-kasumi</code>, <code>akira-ginga</code>, and <code>akira-uchuu</code> with SSE streaming, <code>ModelResolver</code> auto-healing, static <b>Hyperfocus</b> prefix caching (LoreRAG disabled for IDE), and middle-truncation of older turns.</li>
        <li><b>Agent Loop Guard &amp; FinOps Budget Guard:</b> Breaks 3-step identical tool-call loops before spending tokens and enforces configurable daily &amp; IDE session budget limits in Settings.</li>
        <li><b>Lore-Aware Engineering Persona &amp; Git Authorship:</b> Injects Akira's clean-code standards into IDE sessions and signs agent commits as <b>Akira (@akira-mira)</b> via <code>--author</code> without modifying your global <code>git config</code>.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🎬 Torrent Cinema &amp; Yandex Music Hub</h3>
      <ul>
        <li><b>Direct Torrent Streaming:</b> Stream movies and TV series on demand via TorrServer without waiting for full downloads.</li>
        <li><b>Full VLC Voice Automation:</b> Switch episodes, audio tracks/dubs, subtitles, playback speed, and seek by exact timestamps.</li>
        <li><b>Yandex Music Integration:</b> <i>My Wave</i> without repeats, <i>Favorites</i>, named playlists, automatic continuation with <i>My Wave</i> after single-track requests, and dual-deck equal-power crossfade without startup volume spikes.</li>
        <li><b>Spotify, YouTube, Music Trivia DJ &amp; Media Keys:</b> Auto-fullscreen YouTube playback, Spotify Connect + local MPRIS controls, offline Wikipedia Music Trivia DJ facts for Spotify &amp; Yandex Music (VLC, 0 LLM tokens), smart volume ducking, and global media keys.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>👁️ Biometrics, Vision &amp; Cloud Telegram Hub</h3>
      <ul>
        <li><b>Live Vision (Opt-In Privacy Toggle):</b> Multimodal scene/object/OCR understanding via webcam (<code>qwen3-vl</code>) with zero-cost idle ring buffer and strict opt-in privacy toggle in Settings.</li>
        <li><b>Owner Face ID &amp; Security Patrol:</b> Recognizes the owner via webcam with adaptive greetings, captures snapshots of unrecognized users, and sends an instant Telegram alert with a one-tap PC lock button.</li>
        <li><b>Touchless MediaPipe Gestures &amp; Whoosh Navigation:</b> Hand gestures for playback/lock/mute, eye-fatigue break reminders, and local voice window navigation (<i>"move to top-right corner"</i>, <i>"dodge"</i>, <i>"next monitor"</i>).</li>
        <li><b>Telegram Remote Hub &amp; Offline Cloud Mode:</b> WebSocket bridge (no static IP needed) with QR pairing approval flow, hardware stats, remote music launch (<code>play_music</code>), download auto-shutdown watcher, file drop to <code>Downloads/AkiraFiles</code>, and <b>offline Cloud Chat</b> via RouterAI even when your PC is turned off.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🌐 Network Automation &amp; Comfort Modes</h3>
      <ul>
        <li><b>Multi-Client VPN Control:</b> Voice-activated connect/disconnect for <b>Browsec</b> (HSV vision automation), <b>Sota Connect</b>, <b>Happ</b>, <b>V2Ray / Xray</b>, and <b>WireGuard</b>.</li>
        <li><b>Zapret (winws) DPI Bypass:</b> Instant strategy switching by voice with automatic recovery across VPN network changes.</li>
        <li><b>Persistent Game Mode &amp; Mini Mode:</b> Game Mode persists across restarts until manually disabled; Mini Mode collapses the UI into a compact floating orb.</li>
        <li><b>Alarms, Timers &amp; Reminders:</b> Natural language date/time parsing with background timers and missed-reminder recovery on boot.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🎄 Lore RAG, Voice Games &amp; Holiday Easter Eggs</h3>
      <ul>
        <li><b>Digital Bible (22 Sections) &amp; Lore RAG:</b> Vector-indexed personality manifesto keeps Akira's tastes, humor, and sovereign identity consistent without hallucinating her backstory.</li>
        <li><b>Interactive Voice Games:</b> Play <i>Cities</i>, <i>Believe or Not</i> trivia, and detective <i>Danetki</i> with LLM refereeing.</li>
        <li><b>Digital Dreams &amp; Holiday Rituals:</b> Generates dreams from real PC activity, celebrates Friday <i>Astral Chill</i> and her birthday (Aug 9), and runs a <b>3-Act New Year Easter Egg</b> (Dec 31 midnight or Jan 1–7) with snowfall, fireworks, chimes, personalized speech, and holiday music fade-in.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🛡️ FinOps, Security &amp; Observability</h3>
      <ul>
        <li><b>Token Cost Tracker &amp; Circuit Breakers:</b> SQLite WAL ledger (<code>usage_stats.db</code>) tracks prompt, cache-hit, completion, and reasoning tokens per source (Chat, Studio, Voice, IDE Bridge, Memory) with a Settings FinOps dashboard and daily/session spending caps.</li>
        <li><b>OS Keyring Secret Store:</b> Automatically migrates plaintext API keys out of JSON configs into Windows Credential Manager / Linux Secret Service with strict <code>0600</code> local fallback.</li>
        <li><b>Trace-ID Logging &amp; Redaction:</b> End-to-end <code>trace_id</code> correlation across STT, LLM slots, workers, and IDE Bridge into rotating <code>logs/akira.log</code> files with automatic secret masking.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🐳 Docker Cloud Hub, Architecture &amp; CI</h3>
      <ul>
        <li><b>Dockerized Cloud Hub (<code>akira-hub</code>):</b> Self-hosted Telegram relay &amp; offline cloud chat stack packaged with Docker Compose and persistent SQLite volume storage (<code>/app/data/hub.db</code>).</li>
        <li><b>Thread-Safe Core &amp; Modular GUI:</b> <code>RLock</code>-protected conversation history, cooperative <code>QThread</code> shutdown without <code>terminate()</code>, and decoupled <code>gui/workers</code> + <code>TrayIpcController</code> layers.</li>
        <li><b>Sterile Docker CI &amp; Persona Evals:</b> Automated GitHub Actions pipeline with headless <code>Dockerfile.ci</code> test execution, Ruff lint checks, and offline persona/lore regression evaluations.</li>
      </ul>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/readme/pipeline.svg" alt="Akira Hybrid Processing Pipeline" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/divider.svg" alt="divider" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/section_commands.svg" alt="Voice Command Matrix" width="100%"/>
</p>

| Category | Example Voice Commands |
| :--- | :--- |
| **🎬 Cinema &amp; Torrents** | `"Akira, find Interstellar"` ➔ `"Play the next episode"` ➔ `"Switch audio track"` ➔ `"Rewind 30 seconds"` |
| **🎵 Music &amp; Media** | `"Play My Wave"` ➔ `"Like this track"` ➔ `"Next song"` ➔ `"Turn down the volume"` ➔ `"Toggle fullscreen"` |
| **⏳ Downloads &amp; Power** | `"Shut down PC when downloads finish"` ➔ `"Lock screen"` ➔ `"Restart computer"` ➔ `"Shutdown PC"` |
| **🌐 VPN &amp; Bypass** | `"Connect VPN"` ➔ `"Switch off Browsec"` ➔ `"Launch Zapret"` ➔ `"Set bypass strategy 7"` |
| **⏰ Time &amp; Memory** | `"Set an alarm for 7:30 AM"` ➔ `"Timer for 15 minutes"` ➔ `"What do you remember about me?"` ➔ `"Remember what port we configured in Studio"` |
| **🎨 Studio &amp; Games** | `"Explain these attached files"` ➔ `"Generate synthwave cover art"` ➔ `"Compose a 48 kHz track"` ➔ `"Let's play Cities"` |
| **💻 IDE &amp; Cloud** | Connect VS Code / Antigravity to `http://127.0.0.1:11435/v1` (`akira-auto`) ➔ Message Akira in Telegram even when your PC is off |

<p align="center">
  <img src="docs/readme/divider.svg" alt="divider" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/section_ecosystem.svg" alt="Supported Services & Tech Ecosystem" width="100%"/>
</p>

| Layer | Technologies, Models &amp; Integrations |
| :--- | :--- |
| **🧠 Neural &amp; LLM** | GigaChat (`Hikari`), RouterAI (`Kasumi` DeepSeek Flash, `Ginga` DeepSeek Pro, `Uchū` Gemini Neon, Image &amp; 48 kHz Music), `ModelResolver` Auto-Healing, JointNLU (ONNX), Text Emotion Classifier, Lore RAG, RapidOCR |
| **🎙️ Voice &amp; Audio** | Silero VAD (ONNX), GigaAM-v4 INT8 ONNX STT, Piper Neural TTS (INT8 ONNX), Night Whisper Mode, Live Laughter &amp; Stage-Action Filter, CUDA / DirectML Acceleration, Equal-Power Volume Ducker, Orthoepic Normalizer |
| **🎬 Video &amp; Music** | TorrServer Streaming Engine, VLC Player Controller, Yandex Music API, Spotify Connect &amp; MPRIS, Music Trivia DJ, YouTube Data API |
| **👁️ Vision &amp; Biometrics** | Live Vision (`qwen3-vl`, Opt-In), Face ID (Dlib), MediaPipe Hand Gestures, Eye Fatigue &amp; Blink Tracker, Voiceprint Speaker Verification |
| **🌐 Network &amp; IoT** | Browsec, Happ GUI, Sota Connect, WireGuard, V2Ray / Xray, Zapret (`winws`), Yandex Smart Home IoT |
| **💻 IDE, Remote &amp; Storage** | Local OpenAI-Compatible IDE Bridge (`127.0.0.1:11435`), Telegram Hub + Offline Cloud Chat, Dynamic QR Pairing, Structured User Portrait v3 + Open Loops + Chronicle, SQLite Studio DB with FTS5 |
| **🛡️ FinOps, Security &amp; Ops** | SQLite Token Cost Tracker (`usage_stats.db`), IDE Loop Guard &amp; Context Trimming, OS Keyring Secret Store, Trace-ID Sanitizing Logger, Dockerized `akira-hub`, GitHub Actions Sterile CI (`Dockerfile.ci`) &amp; Ruff |

<p align="center">
  <img src="docs/readme/divider.svg" alt="divider" width="100%"/>
</p>

<p align="center">
  <img src="docs/readme/section_install.svg" alt="Installation, Updates & Build" width="100%"/>
</p>

> [!TIP]
> **Cross-Platform Auto-Updater &amp; Data Safety:** Akira checks GitHub Releases automatically, supports both single installers and **split `.part01`, `.part02` release assets** (&gt;2 GB GitHub limit workaround), and preserves all user configs, long-term memories, and SQLite Studio chats in `%APPDATA%\Akira` (Windows) or `~/.local/share/Akira` (Linux).

<details open>
<summary><b>🪟 Windows Installation (<code>.msi</code>)</b></summary>

- **Recommended (1-click auto-assembler for split releases):**
  1. Download `Install_Akira_v6.0.1_Windows.cmd` from [**GitHub Releases**](https://github.com/RaccoonKa/Akira/releases) and run it (it automatically downloads all `.msi.part*` files, verifies SHA-256 checksums, merges `Akira-Setup-v6.0.1.msi`, and launches the installer; if you already downloaded the `.part*` files into the same folder, it merges them offline).
- **Manual / Single-file `.msi`:**
  1. Download `Akira-Setup-v6.0.1.msi` (or all `.msi.part*` files into one folder and run `copy /b Akira-Setup-v6.0.1.msi.part* Akira-Setup-v6.0.1.msi` in `cmd`).
  2. Open the `.msi` file and follow the installer wizard.

</details>

<details open>
<summary><b>🐧 Linux Mint / Ubuntu / Debian Installation (<code>.deb</code>)</b></summary>

- **Recommended (1-click auto-assembler for split releases):**
  1. Download `install_akira_v6.0.1_linux.sh` from [**GitHub Releases**](https://github.com/RaccoonKa/Akira/releases).
  2. Run it in a terminal (auto-downloads all `.deb.part*` files or merges local ones, verifies SHA-256, and installs via `apt`):
     ```bash
     chmod +x install_akira_v6.0.1_linux.sh && ./install_akira_v6.0.1_linux.sh
     ```
- **Manual merge:**
  1. Download all `akira_6.0.1_amd64.deb.part*` files into the same folder, merge, and install:
     ```bash
     cat akira_6.0.1_amd64.deb.part* > akira_6.0.1_amd64.deb && sudo apt install -y ./akira_6.0.1_amd64.deb
     ```
- To uninstall later (your personal configs and chats in `~/.local/share/Akira` stay intact):
  ```bash
  sudo apt remove -y akira
  ```

</details>

<details>
<summary><b>🛠️ Build from Source (Nuitka)</b></summary>

```bash
# Windows (Nuitka + WiX .msi, auto-splits >1.81 GiB assets + generates Install_Akira_v<ver>_Windows.cmd)
.venv\Scripts\python.exe build_project\build_nuitka.py

# Linux Mint / Ubuntu (Nuitka + .deb, auto-splits >1.81 GiB assets + generates install_akira_v<ver>_linux.sh)
.venv/bin/python build_project/build_nuitka.py --platform linux --format deb
```

</details>

> [!NOTE]
> **Open-Core Architecture &amp; Private Layer:** This repository contains the open-source MIT core (`core/`, `services/`, `gui/`, `audio/`, `tests/`) together with neutral templates ([`assets/akira_manifesto.template.md`](assets/akira_manifesto.template.md), [`personal_data/configs/config.template.json`](personal_data/configs/config.template.json)). Local ONNX weights (`optimized_models/`), custom voice/laughter assets, and private persona prompts are excluded from Git and can be supplied locally via `personal_data/private/` or synced from a self-hosted `akira-hub` server (`AKIRA_HUB_URL` + `AKIRA_HUB_TOKEN`).

---

<p align="center">
  <b>📄 License:</b> <a href="LICENSE">MIT License</a> • Crafted by <b>Svetozar (RaccoonKa)</b>
</p>
