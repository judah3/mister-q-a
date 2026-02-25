# Mister QandA

Desktop app for local, real-time transcription on Windows.

The app captures system output audio (WASAPI loopback), streams it to a local Python transcription engine, and renders live transcript updates in an Electron UI.

## Features

- Local-first transcription pipeline (no cloud service required for core flow)
- Real-time partial and finalized transcript updates with confidence/phase tracking (`interim`, `refined`)
- Two live panels: `Answers to Questions` and `Live Transcription`
- Automatic question detection plus manual trigger mode (press `Space`)
- AI answer generation with provider/model selection (`ollama`, `ollama_cloud`, `openai`)
- `Focus Answer only` mode with narrow right-docked window layout
- Optional `Live Caption` mode (single-line rolling transcript view)
- Output-device audio capture on Windows
- Configurable source language, Whisper model, compute mode, and VAD
- Optional raw Whisper stream view for debugging (`Enable raw stream`)
- Auto-scroll in each panel with newest-first updates
- Automatic always-on-top while listening
- Built-in backend lifecycle management (start/stop Python + audio service from UI)

## Use Cases

- Live interview support:
  - Capture interviewer audio from system output.
  - Detect likely interview questions in real time.
  - Generate concise candidate-style answer suggestions.
- Meeting assistant:
  - Keep a rolling transcript of spoken discussion.
  - Surface likely action/question prompts as they happen.
- Practice and rehearsal:
  - Run mock interviews locally.
  - Review generated answers and transcript quality.
- Research/user calls:
  - Capture question-heavy sessions for quick follow-up response drafting.

## Portfolio Project Snapshot

### Elevator Pitch

Mister QandA is a Windows desktop interview copilot that captures system audio in real time, transcribes speech locally, detects likely questions, and generates concise answer suggestions in a low-latency Electron interface.

### Problem Solved

- Interview and meeting conversations move faster than manual note-taking.
- Switching between call windows and external AI tools increases response delay.
- Cloud-only solutions can introduce privacy concerns and network dependency.

### My Contribution

- Designed and implemented a multi-process desktop architecture (Electron + Python + C#).
- Built real-time WebSocket event pipelines for audio ingestion, transcription, and UI updates.
- Implemented question detection and answer generation flow with provider/model switching.
- Developed an interview-focused UX with answer-first layout, live transcription, and focus mode.
- Added runtime controls for language/model/compute settings and resilient backend lifecycle handling.

### Technical Highlights

- Local-first transcription using `faster-whisper` for responsive partial/final text updates.
- WASAPI loopback capture service in C# (`NAudio`) for output-device audio capture.
- Typed websocket contracts and reducer-based UI state handling in React + TypeScript.
- Duplicate suppression, buffering, and reconnect logic to improve stream stability.
- Packaged Windows installer with bundled runtime dependencies via `electron-builder`.

### Engineering Challenges and Solutions

- Low-latency streaming:
  - Batched high-frequency events with urgent-event fast paths to keep UI responsive.
- Noisy speech and partial fragments:
  - Added stabilization/finalization logic and optional raw-stream diagnostics.
- Reliability across long sessions:
  - Implemented reconnect strategy, queue backpressure controls, and timeout fallbacks.
- Interview usability:
  - Built `Focus Answer only` mode with window docking and always-on-top behavior while listening.

### Portfolio Tags

`Electron` `React` `TypeScript` `Python` `C#` `WebSocket` `faster-whisper` `NAudio` `Desktop App` `Real-time AI` `Interview Copilot`

## Tech Stack

- Electron + React + TypeScript (`electron-app`)
- Python transcription engine with `faster-whisper` (`python-engine`)
- C# audio loopback capture service with `NAudio` (`audio-service-csharp`)
- WebSocket IPC between audio service, Python engine, and UI

## Prerequisites

- Windows 10/11
- Node.js 20+
- Python 3.10, 3.11, or 3.12
- .NET SDK 8.0+

Optional:

- NVIDIA GPU (for faster transcription when CUDA mode is selected)

## Quick Start (Development)

From repository root:

```powershell
./scripts/bootstrap.ps1
./scripts/start-dev.ps1
```

What this does:

- Installs Electron dependencies
- Creates/updates Python virtual environment in `python-engine/.venv`
- Installs Python engine dependencies
- Restores C# project dependencies
- Starts Vite + Electron dev runtime

## Manual Development Commands

If you want to run pieces manually:

```powershell
cd electron-app
npm install
npm run dev
```

Build check:

```powershell
cd electron-app
npm run build
```

## Windows Installer Build

From `electron-app`:

```powershell
npm run dist:win
```

This runs:

1. Renderer + Electron build
2. Runtime bundling via `scripts/prepare-runtime.ps1`
3. NSIS installer packaging with `electron-builder`

Expected installer output:

```text
electron-app/release/Mister-QandA-Setup-<version>.exe
```

## Runtime Architecture

1. Electron starts Python engine and C# audio service.
2. Audio service captures selected output device and sends float32 mono audio to `ws://127.0.0.1:8765/audio`.
3. Python engine performs streaming transcription, question detection/rewrite, and answer generation, then publishes events over `ws://127.0.0.1:8765/ws`.
4. Renderer consumes events and updates the `Answers to Questions` and `Live Transcription` panels.

## Case Study: Interview Copilot (Example Flow)

1. A recruiter call plays through a selected Windows output device.
2. The audio service streams loopback audio to the Python engine.
3. The engine emits live partial and finalized transcript lines.
4. Realtime NLP identifies likely interviewer questions.
5. The question is rewritten into a clean prompt (noise/stutter reduced).
6. AI provider (`ollama`/`ollama_cloud`/`openai`) returns a concise suggested response.
7. The `Answers to Questions` panel highlights the newest answer and keeps live updates at the top.
8. User can switch to `Focus Answer only` for a narrow, right-docked view during active interviews.

Expected outcome:
- Lower response latency during interviews.
- Better continuity between conversation context and answer quality.
- Minimal context switching due to single-window workflow.

## UI Behavior (Current)

- Header controls are icon-based with tooltips.
- `Focus Answer only` toggle is in the left side of the `Answers to Questions` panel header.
- In answer-only mode:
  - top toolbar is hidden
  - a bottom-center listening button is shown
  - Electron window resizes to a narrow layout and docks to the right edge of the active display
- Footer status bar is pinned at the bottom of the app layout.
- Newest answer is highlighted with entry/fade animation.

## Project Details

### Design Goals

- Local-first core transcription.
- Fast feedback loop (<1 second partials under typical local conditions).
- Practical UI for real-time usage with low interaction overhead.
- Provider flexibility for AI answering (local or cloud).

### Core Components

- `audio-service-csharp`:
  - Captures WASAPI loopback output.
  - Sends float32 PCM chunks to Python over WebSocket.
- `python-engine`:
  - Streaming transcription (`faster-whisper`).
  - Stabilization and sentence finalization.
  - Realtime question detection and grouping.
  - Question rewrite and answer generation.
- `electron-app`:
  - Control surface for runtime settings.
  - Two-panel live output with answer-first focus mode.
  - Window behavior controls (always-on-top and answer-only resize/dock).

### Data and Control Flow

- Renderer sends runtime config updates to Python via Electron IPC + WebSocket control messages.
- Python broadcasts typed events (`status`, `transcription_partial`, `transcription_final`, `question_status`, `question_suggestion`, etc.).
- Renderer state machine maps events to UI panels and status footer.

### Reliability and Timeout Strategy

- Backpressure handling in audio queue to prevent unbounded growth.
- Time-based partial finalization for stalled speech segments.
- Rewrite/answer timeout fallback paths so transcription UI remains responsive.
- Backend start/stop lease handling in Electron main process to avoid duplicate lifecycle calls.

### Current Constraints

- Windows-targeted loopback capture (WASAPI dependency).
- AI answer quality depends on selected model/provider and local hardware/network.
- First-run model warmup/download can add startup delay.

## Project Structure

```text
suggest_ai/
  electron-app/
    electron/                # Main/preload process and child-process orchestration
    src/                     # React renderer
  python-engine/
    app/                     # Transcription websocket server + engine code
  audio-service-csharp/
    src/                     # WASAPI loopback capture service
  scripts/                   # Bootstrap/dev/runtime prep scripts
```

## Important Scripts

- `scripts/bootstrap.ps1`: initial dependency setup
- `scripts/start-dev.ps1`: start full local dev app
- `scripts/prepare-runtime.ps1`: prepare bundled runtime assets for packaging
- `electron-app/package.json`:
  - `npm run dev`
  - `npm run build`
  - `npm run dist:win`

## Common Troubleshooting

- Python version error:
  - Ensure `py -3.12` (or 3.11/3.10) works in terminal.
- Backend port conflicts (`5173` / `8765`):
  - `start-dev.ps1` attempts to stop conflicting processes automatically; rerun if needed.
- No audio devices listed:
  - Verify Windows output devices are enabled and active.
- Engine startup failure:
  - Re-run `./scripts/bootstrap.ps1`, then `./scripts/start-dev.ps1`.
- Slow first run:
  - Initial model download/load can take longer.

## Notes

- This project is transcription-only (translation code paths removed).
- The app currently targets Windows because audio capture relies on WASAPI loopback.

## Optional: AI Answers For Detected Questions

The app supports AI answers for detected questions with a provider switch:

- `ollama` (default) for local inference
- `ollama_cloud` for hosted Ollama Cloud inference
- `openai` when API access is available

Provider/model are controlled in the in-app settings modal.

Environment variables:

- `OLLAMA_BASE_URL`: local Ollama API URL (default: `http://127.0.0.1:11434`)
- `OPENAI_API_KEY`: OpenAI API key (only needed when provider is `openai`)
- `OPENAI_MODEL`: OpenAI model fallback (default: `gpt-4o-mini`)
- `AI_TIMEOUT_SECONDS`: request timeout in seconds (default: `3.5`)
- `OLLAMA_TIMEOUT_SECONDS`: primary Ollama timeout in seconds (default: `20.0`)
- `OLLAMA_RETRY_TIMEOUT_SECONDS`: one-time extended retry timeout after primary timeout (default: `35.0`)
- `OLLAMA_WARMUP_TIMEOUT_SECONDS`: timeout used for background model warmup calls (default: `45.0`)
- `QUESTION_REWRITE_TIMEOUT_SECONDS`: timeout for question rewrite calls (defaults to `OLLAMA_TIMEOUT_SECONDS`, fallback `8.0`)
- `SUGGEST_AI_CONTEXT_DIR`: optional context folder path (default auto-detects `model_context/`)

Set these in repository root `.env` (a `.env.example` is provided).

Context for speed:

- Keep context in small `.txt` files under `model_context/`.
- Prefer short, high-signal notes over long documents.
- The engine retrieves only top matching snippets per question to reduce latency.
