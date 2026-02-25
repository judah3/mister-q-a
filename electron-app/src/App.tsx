import { useEffect, useRef, useState } from "react";
import { Toolbar } from "./components/Toolbar";
import { LivePanel } from "./components/LivePanel";
import { SettingsModal } from "./components/SettingsModal";
import { useEngineSocket } from "./hooks/useEngineSocket";
import type { AppSettings, AudioDevice, TranscriptLine } from "./types/contracts";

const SETTINGS_STORAGE_KEY = "suggest_ai.transcribe.settings.v1";

const defaultSettings: AppSettings = {
  sourceLanguage: "en",
  whisperModel: "medium",
  computeMode: "cuda",
  transcriptionPreset: "custom",
  questionTriggerMode: "automatic",
  enableNlp: true,
  enableRawWhisper: false,
  enableVad: true,
  aiProvider: "ollama",
  aiModel: "llama3.1:8b"
};

export function App() {
  const [settings, setSettings] = useState<AppSettings>(() => loadPersistedSettings());
  const [devices, setDevices] = useState<AudioDevice[]>([]);
  const [deviceId, setDeviceId] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [audioListening, setAudioListening] = useState(false);
  const [audioError, setAudioError] = useState<string | undefined>();
  const [isBooting, setIsBooting] = useState(true);
  const [loadingInfo, setLoadingInfo] = useState("Preparing runtime...");
  const [isTogglingCapture, setIsTogglingCapture] = useState(false);
  const [uiActiveAudio, setUiActiveAudio] = useState(false);
  const [liveCaptionMode, setLiveCaptionMode] = useState(false);
  const [answersOnlyMode, setAnswersOnlyMode] = useState(false);
  const idleHoldTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const { state, clear, triggerManualQuestion } = useEngineSocket(settings, { liveCaptionMode });

  useEffect(() => {
    persistSettings(settings);
  }, [settings]);

  useEffect(() => {
    if (!window.suggestAi) {
      setAudioError("Electron bridge unavailable. Restart the app.");
      setLoadingInfo("Startup failed.");
      setIsBooting(false);
      return;
    }
    let cancelled = false;
    let startedBackends = false;
    const startBackendsPromise = (async () => {
      await window.suggestAi.startBackends();
      startedBackends = true;
    })();

    const run = async () => {
      try {
        setIsBooting(true);
        setLoadingInfo("Starting backend services...");
        await startBackendsPromise;
        if (cancelled) {
          return;
        }
        setLoadingInfo("Loading audio devices...");
        const available = await window.suggestAi.listAudioDevices();
        if (cancelled) {
          return;
        }
        setDevices(available);
        setAudioError(undefined);
        if (available.length > 0) {
          setDeviceId(available[0].id);
          setLoadingInfo(`Ready. Found ${available.length} audio device${available.length === 1 ? "" : "s"}.`);
        } else {
          setLoadingInfo("Ready. No output audio devices detected.");
        }
      } catch (error) {
        setAudioError(toDisplayErrorMessage(error));
        setLoadingInfo("Startup failed.");
      } finally {
        setIsBooting(false);
      }
    };

    void run();

    const off = window.suggestAi.onAudioStatus((event) => {
      setAudioListening(event.listening);
      setAudioError(event.error);
    });

    return () => {
      cancelled = true;
      off();
      void (async () => {
        try {
          await startBackendsPromise;
        } catch {
          // Startup failed; no running backends to stop.
        }
        if (startedBackends) {
          await window.suggestAi.stopBackends();
        }
      })();
    };
  }, []);

  const listening = audioListening || state.listening;
  const activeAudio = Boolean(state.activeAudio);
  useEffect(() => {
    if (activeAudio) {
      if (idleHoldTimerRef.current) {
        clearTimeout(idleHoldTimerRef.current);
        idleHoldTimerRef.current = null;
      }
      setUiActiveAudio(true);
      return;
    }
    if (!listening) {
      setUiActiveAudio(false);
      return;
    }
    idleHoldTimerRef.current = setTimeout(() => {
      setUiActiveAudio(false);
      idleHoldTimerRef.current = null;
    }, 2200);
    return () => {
      if (idleHoldTimerRef.current) {
        clearTimeout(idleHoldTimerRef.current);
        idleHoldTimerRef.current = null;
      }
    };
  }, [activeAudio, listening]);

  useEffect(() => {
    if (!window.suggestAi?.setAlwaysOnTop) {
      return;
    }
    void window.suggestAi.setAlwaysOnTop(listening);
    return () => {
      void window.suggestAi.setAlwaysOnTop(false);
    };
  }, [listening]);

  useEffect(() => {
    if (!window.suggestAi?.setAnswersOnlyMode) {
      return;
    }
    void window.suggestAi.setAnswersOnlyMode(answersOnlyMode);
    return () => {
      void window.suggestAi.setAnswersOnlyMode(false);
    };
  }, [answersOnlyMode]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (settings.questionTriggerMode !== "manual") {
        return;
      }
      if (event.key !== " " && event.code !== "Space") {
        return;
      }
      const target = event.target;
      if (
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        (target instanceof HTMLElement && target.isContentEditable)
      ) {
        return;
      }
      event.preventDefault();
      if (!listening || isBooting || isTogglingCapture) {
        return;
      }
      triggerManualQuestion();
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [isBooting, isTogglingCapture, listening, settings.questionTriggerMode, triggerManualQuestion]);

  const controlsBusy = isBooting || isTogglingCapture;
  const busyLabel = isBooting
    ? "Starting services..."
    : isTogglingCapture
      ? listening
        ? "Stopping capture..."
        : "Starting capture..."
      : undefined;
  const transcriptLines: TranscriptLine[] = settings.enableRawWhisper
    ? state.rawTranscriptLines.map((text) => ({ text }))
    : state.transcriptLines;
  const transcriptionPartialLabel = formatTranscriptionPartialLabel(state.partialPhase, state.partialConfidence);
  const latestLine = transcriptLines[transcriptLines.length - 1];
  const currentTranscriptFinal = String(latestLine?.text ?? "").trim();
  const currentTranscriptFinalIsQuestion = Boolean(latestLine?.isQuestion);
  const retainedTranscriptFinal = useRetainedCaptionLine(currentTranscriptFinal, liveCaptionMode);
  const answerPanelPartial = formatAnswerPanelPartial(state.questionStatus, state.latestQuestionText);
  const answerPanelPartialLabel = formatAnswerPanelLabel(state.questionStatus);
  const answerPanelStatus = formatAnswerPanelStatus(state.questionStatus);
  const answerPanelSubtitle = `${state.answerLines.length} ${state.answerLines.length === 1 ? "answer" : "answers"}`;
  const transcriptionPanelStatus = activeAudio ? "Live" : listening ? "Idle" : "Stopped";
  const transcriptionPanelSubtitle = `${transcriptLines.length} ${transcriptLines.length === 1 ? "line" : "lines"}`;
  const aiStatus = formatAiStatus(settings.aiProvider, settings.aiModel, state.questionStatus, state.latestQuestionError);
  const transcriptionStatus = formatTranscriptionModelStatus(state.transcriptionModelStatus);
  const questionModeStatus =
    settings.questionTriggerMode === "manual" ? "Question mode: manual (press Space)" : "Question mode: automatic";
  const statusDetail =
    audioError ||
    state.lastError ||
    (isBooting
      ? `Initializing services... ${loadingInfo}`
      : isTogglingCapture
        ? (listening ? "Stopping capture..." : "Starting capture...")
      : "") ||
    `${questionModeStatus} | ${state.runtimeDevice ? `Mode: ${state.runtimeDevice}/${state.runtimeComputeType || "auto"} | ` : ""}Transcriber: ${transcriptionStatus} | ${aiStatus} | Latency: ${state.latencyMs}ms | RMS: ${(state.rms ?? 0).toFixed(4)}`;
  const hasError = Boolean(audioError || state.lastError);
  const modeToggleButton = (
    <button
      className={answersOnlyMode ? "mode-toggle-btn show-all-trigger" : "mode-toggle-btn answers-only-trigger"}
      onClick={() => setAnswersOnlyMode((prev) => !prev)}
      aria-label={answersOnlyMode ? "Show all panels" : "Show answers panel only"}
      title={answersOnlyMode ? "Show all panels" : "Focus on Answers panel only"}
    >
      {answersOnlyMode ? (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 7h16M4 12h16M4 17h16" />
        </svg>
      ) : (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <rect x="4" y="5" width="16" height="14" rx="2" />
          <path d="M8 10h8M8 14h5" />
        </svg>
      )}
    </button>
  );

  const handleToggleListening = async () => {
    if (controlsBusy) {
      return;
    }
    setAudioError(undefined);
    setIsTogglingCapture(true);
    try {
      if (listening) {
        await window.suggestAi.stopCapture();
      } else {
        await window.suggestAi.startCapture({ deviceId });
      }
    } catch (error) {
      setAudioError(error instanceof Error ? error.message : "Failed to toggle capture");
    } finally {
      setIsTogglingCapture(false);
    }
  };

  return (
    <main className={answersOnlyMode ? "app-shell answers-only-shell" : "app-shell"}>
      {!answersOnlyMode ? (
        <Toolbar
          devices={devices}
          selectedDevice={deviceId}
          sourceLanguage={settings.sourceLanguage}
          listening={listening}
          busy={controlsBusy}
          busyLabel={busyLabel}
          liveCaptionMode={liveCaptionMode}
          questionTriggerMode={settings.questionTriggerMode}
          onDeviceChange={setDeviceId}
          onSourceChange={(sourceLanguage) => setSettings((prev) => ({ ...prev, sourceLanguage }))}
          onToggleLiveCaptionMode={() => setLiveCaptionMode((prev) => !prev)}
          onToggleQuestionTriggerMode={() =>
            setSettings((prev) => ({
              ...prev,
              questionTriggerMode: prev.questionTriggerMode === "manual" ? "automatic" : "manual"
            }))
          }
          onToggleListening={() => void handleToggleListening()}
          onOpenSettings={() => setSettingsOpen(true)}
          onClear={clear}
        />
      ) : null}
      <div className={answersOnlyMode ? "grid answers-only" : "grid"}>
        <LivePanel
          panelClassName="answers-panel"
          headerLeftControl={modeToggleButton}
          title="Answers to Questions"
          subtitle={answerPanelSubtitle}
          statusPill={answerPanelStatus}
          animateNewCards
          alwaysAutoScroll
          newestOnTop
          lines={state.answerLines}
          partial={answerPanelPartial}
          partialLoadingLabel={answerPanelPartialLabel}
          captionMode={false}
          speechActive={false}
          currentFinalText=""
          currentFinalIsQuestion={false}
          retainedFinalText=""
          retainedFinalFading={false}
        />
        {!answersOnlyMode ? (
          <LivePanel
            panelClassName="transcription-panel"
            title="Live Transcription"
            subtitle={transcriptionPanelSubtitle}
            statusPill={transcriptionPanelStatus}
            alwaysAutoScroll
            newestOnTop
            lines={transcriptLines}
          partial={state.partialText}
          partialIsQuestion={state.partialIsQuestion}
            partialLoadingLabel={transcriptionPartialLabel}
            captionMode={liveCaptionMode}
            speechActive={activeAudio}
            currentFinalText={currentTranscriptFinal}
            currentFinalIsQuestion={currentTranscriptFinalIsQuestion}
            retainedFinalText={retainedTranscriptFinal.text}
            retainedFinalFading={retainedTranscriptFinal.fading}
          />
        ) : null}
      </div>

      {answersOnlyMode ? (
        <button
          className={`answers-only-listen-btn ${listening ? "stop" : "start"}`}
          onClick={() => void handleToggleListening()}
          disabled={controlsBusy}
          aria-label={listening ? "Stop listening" : "Start listening"}
          title={listening ? "Stop listening" : "Start listening"}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 4a4 4 0 0 1 4 4v4a4 4 0 1 1-8 0V8a4 4 0 0 1 4-4Z" />
            <path d="M5 11v1a7 7 0 0 0 14 0v-1" />
            <path d="M12 19v3" />
            <path d="M8 22h8" />
            {listening ? <path d="M5 5l14 14" /> : null}
          </svg>
          {controlsBusy ? (listening ? "Stopping..." : "Starting...") : listening ? "Stop Listening" : "Start Listening"}
        </button>
      ) : null}

      {isBooting ? (
        <section className="startup-info">
          <strong>Loading...</strong>
          <span>{loadingInfo}</span>
        </section>
      ) : null}

      <footer className="status-bar">
        <span className={listening ? "status listening" : "status"}>
          {listening ? (uiActiveAudio ? "Listening..." : "Idle (no audio)") : "Idle"}
        </span>
        <span className={hasError ? "status-detail error" : "status-detail"}>{statusDetail}</span>
      </footer>

      <SettingsModal
        open={settingsOpen}
        settings={settings}
        transcriptionModelStatus={state.transcriptionModelStatus}
        onChange={setSettings}
        onClose={() => setSettingsOpen(false)}
      />
    </main>
  );
}

function useRetainedCaptionLine(
  currentFinal: string,
  enabled: boolean,
  holdMs = 3000,
  fadeMs = 700
): { text: string; fading: boolean } {
  const [retained, setRetained] = useState<{ text: string; fading: boolean }>({ text: "", fading: false });
  const lastSeenFinalRef = useRef("");
  const holdUntilRef = useRef(0);
  const fadeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const clearTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const clearTimers = () => {
      if (fadeTimerRef.current) {
        clearTimeout(fadeTimerRef.current);
        fadeTimerRef.current = null;
      }
      if (clearTimerRef.current) {
        clearTimeout(clearTimerRef.current);
        clearTimerRef.current = null;
      }
    };

    if (!enabled) {
      clearTimers();
      lastSeenFinalRef.current = "";
      holdUntilRef.current = 0;
      setRetained({ text: "", fading: false });
      return;
    }

    const next = currentFinal.trim();
    if (!next || next === lastSeenFinalRef.current) {
      return;
    }
    const previous = lastSeenFinalRef.current.trim();
    lastSeenFinalRef.current = next;
    if (!previous || previous === next) {
      return;
    }

    const now = Date.now();
    if (now < holdUntilRef.current) {
      return;
    }

    clearTimers();
    holdUntilRef.current = now + holdMs + fadeMs;
    setRetained({ text: previous, fading: false });

    fadeTimerRef.current = setTimeout(() => {
      setRetained((prev) => (prev.text === previous ? { ...prev, fading: true } : prev));
    }, holdMs);
    clearTimerRef.current = setTimeout(() => {
      setRetained((prev) => (prev.text === previous ? { text: "", fading: false } : prev));
      holdUntilRef.current = 0;
    }, holdMs + fadeMs);

    return () => {
      clearTimers();
    };
  }, [currentFinal, enabled, holdMs, fadeMs]);

  return retained;
}

function loadPersistedSettings(): AppSettings {
  try {
    const raw = window.localStorage.getItem(SETTINGS_STORAGE_KEY);
    if (!raw) {
      return defaultSettings;
    }
    const parsed = JSON.parse(raw) as Partial<AppSettings>;
    const computeMode = parsed.computeMode === "cpu" || parsed.computeMode === "cuda" ? parsed.computeMode : defaultSettings.computeMode;
    const transcriptionPreset =
      parsed.transcriptionPreset === "ultra_fast" ||
      parsed.transcriptionPreset === "balanced" ||
      parsed.transcriptionPreset === "high_accuracy" ||
      parsed.transcriptionPreset === "custom"
        ? parsed.transcriptionPreset
        : defaultSettings.transcriptionPreset;
    const aiProvider =
      parsed.aiProvider === "ollama" || parsed.aiProvider === "ollama_cloud" || parsed.aiProvider === "openai"
        ? parsed.aiProvider
        : defaultSettings.aiProvider;
    const questionTriggerMode =
      parsed.questionTriggerMode === "manual" || parsed.questionTriggerMode === "automatic"
        ? parsed.questionTriggerMode
        : defaultSettings.questionTriggerMode;
    return {
      sourceLanguage: typeof parsed.sourceLanguage === "string" && parsed.sourceLanguage ? parsed.sourceLanguage : defaultSettings.sourceLanguage,
      whisperModel: typeof parsed.whisperModel === "string" && parsed.whisperModel ? parsed.whisperModel : defaultSettings.whisperModel,
      computeMode,
      transcriptionPreset,
      questionTriggerMode,
      enableNlp: typeof parsed.enableNlp === "boolean" ? parsed.enableNlp : defaultSettings.enableNlp,
      enableRawWhisper:
        typeof parsed.enableRawWhisper === "boolean" ? parsed.enableRawWhisper : defaultSettings.enableRawWhisper,
      enableVad: typeof parsed.enableVad === "boolean" ? parsed.enableVad : defaultSettings.enableVad,
      aiProvider,
      aiModel: typeof parsed.aiModel === "string" && parsed.aiModel ? parsed.aiModel : defaultSettings.aiModel
    };
  } catch {
    return defaultSettings;
  }
}

function persistSettings(settings: AppSettings): void {
  try {
    window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(settings));
  } catch {
    // Best-effort only.
  }
}

function toDisplayErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error ?? "Failed to start services");
  let cleaned = raw.replace(/^Error invoking remote method '[^']+':\s*/, "");
  cleaned = cleaned.replace(/^Error:\s*/, "");

  if (!cleaned.startsWith("Unable to start Python engine. Tried:")) {
    return cleaned;
  }

  const attempts = cleaned
    .replace("Unable to start Python engine. Tried:", "")
    .split("|")
    .map((part) => part.trim())
    .filter(Boolean);

  const formattedAttempts = attempts.length > 0 ? attempts.map((part) => `- ${part}`).join("\n") : "- No launch attempts reported.";
  const hasBundledAttempt = attempts.some((part) => part.toLowerCase().startsWith("bundled python:"));
  const recoveryHint = hasBundledAttempt
    ? "Repair or reinstall the app using the installer to restore bundled runtime files."
    : "Run ./scripts/bootstrap.ps1 to install Python dependencies.";
  return [
    "Unable to start Python engine.",
    "Attempts:",
    formattedAttempts,
    recoveryHint
  ].join("\n");
}

function formatTranscriptionPartialLabel(
  phase?: "interim" | "refined",
  confidence?: number
): string {
  const score = typeof confidence === "number" && Number.isFinite(confidence)
    ? `${Math.round(Math.max(0, Math.min(1, confidence)) * 100)}%`
    : "";
  if (phase === "interim") {
    return score ? `Interim ${score}` : "Interim";
  }
  if (phase === "refined") {
    return score ? `Refined ${score}` : "Refined";
  }
  return "Transcribing...";
}

function formatTranscriptionModelStatus(
  status?: "not_downloaded" | "downloading" | "ready"
): string {
  if (status === "downloading") {
    return "downloading";
  }
  if (status === "ready") {
    return "ready";
  }
  if (status === "not_downloaded") {
    return "not downloaded";
  }
  return "unknown";
}

function formatAiStatus(
  provider: string,
  model: string,
  questionStatus?: "idle" | "queued" | "processing" | "answered" | "error",
  questionError?: string
): string {
  const providerLabel =
    provider === "ollama_cloud"
      ? "ollama-cloud"
      : provider === "ollama"
        ? "ollama-local"
        : "openai";
  if (questionStatus === "processing" || questionStatus === "queued") {
    return `AI: ${providerLabel}/${model} (answering...)`;
  }
  if (questionStatus === "error") {
    return `AI: ${providerLabel}/${model} (error: ${questionError || "failed"})`;
  }
  if (questionStatus === "answered") {
    return `AI: ${providerLabel}/${model} (answered)`;
  }
  return `AI: ${providerLabel}/${model} (idle)`;
}

function formatAnswerPanelPartial(
  questionStatus?: "idle" | "queued" | "processing" | "answered" | "error",
  latestQuestionText?: string
): string | undefined {
  if (questionStatus !== "queued" && questionStatus !== "processing") {
    return undefined;
  }
  const q = (latestQuestionText || "").trim();
  if (q) {
    return `Generating answer for: ${q}`;
  }
  return "Generating answer...";
}

function formatAnswerPanelLabel(
  questionStatus?: "idle" | "queued" | "processing" | "answered" | "error"
): string {
  if (questionStatus === "queued") {
    return "Queued";
  }
  if (questionStatus === "processing") {
    return "Answering...";
  }
  return "Ready";
}

function formatAnswerPanelStatus(
  questionStatus?: "idle" | "queued" | "processing" | "answered" | "error"
): string {
  if (questionStatus === "queued") {
    return "Queued";
  }
  if (questionStatus === "processing") {
    return "Answering";
  }
  if (questionStatus === "answered") {
    return "Updated";
  }
  if (questionStatus === "error") {
    return "Error";
  }
  return "Ready";
}
