import React from "react";
import type { AudioDevice, QuestionTriggerMode } from "../types/contracts";

interface ToolbarProps {
  devices: AudioDevice[];
  selectedDevice: string;
  sourceLanguage: string;
  listening: boolean;
  busy?: boolean;
  busyLabel?: string;
  liveCaptionMode: boolean;
  questionTriggerMode: QuestionTriggerMode;
  onDeviceChange: (deviceId: string) => void;
  onSourceChange: (lang: string) => void;
  onToggleLiveCaptionMode: () => void;
  onToggleQuestionTriggerMode: () => void;
  onToggleListening: () => void;
  onOpenSettings: () => void;
  onClear: () => void;
}

const languages = [
  { value: "en", label: "en" },
  { value: "es", label: "es" },
  { value: "fr", label: "fr" },
  { value: "de", label: "de" },
  { value: "it", label: "it" },
  { value: "pt", label: "pt" },
  { value: "ja", label: "ja" },
  { value: "ko", label: "ko" },
  { value: "zh", label: "zh" },
  { value: "tl", label: "tl (Tagalog/Filipino)" }
];

export function Toolbar(props: ToolbarProps) {
  const busy = Boolean(props.busy);
  const listenTitle = busy
    ? props.listening
      ? "Stopping capture..."
      : "Starting capture..."
    : props.listening
      ? "Stop listening"
      : "Start listening";
  const captionTitle = props.liveCaptionMode ? "Disable live caption mode" : "Enable live caption mode";
  const triggerModeTitle =
    props.questionTriggerMode === "manual"
      ? "Switch to automatic question detection"
      : "Switch to manual mode (press Space)";

  return (
    <div className="toolbar">
      {props.busyLabel ? <div className="toolbar-status">{props.busyLabel}</div> : null}
      <label>
        Output Device
        <select
          value={props.selectedDevice}
          onChange={(e) => props.onDeviceChange(e.target.value)}
          disabled={busy}
        >
          {props.devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Source Language
        <select
          value={props.sourceLanguage}
          onChange={(e) => props.onSourceChange(e.target.value)}
          disabled={busy}
        >
          {languages.map((lang) => (
            <option key={lang.value} value={lang.value}>
              {lang.label}
            </option>
          ))}
        </select>
      </label>
      <div className="toolbar-actions">
        <button
          className={`btn icon-btn ${props.listening ? "stop" : "start"}`}
          onClick={props.onToggleListening}
          disabled={busy}
          aria-label={listenTitle}
          title={listenTitle}
        >
          {props.listening ? (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 4a4 4 0 0 1 4 4v4a4 4 0 1 1-8 0V8a4 4 0 0 1 4-4Z" />
              <path d="M5 11v1a7 7 0 0 0 14 0v-1" />
              <path d="M12 19v3" />
              <path d="M8 22h8" />
              <path d="M5 5l14 14" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 4a4 4 0 0 1 4 4v4a4 4 0 1 1-8 0V8a4 4 0 0 1 4-4Z" />
              <path d="M5 11v1a7 7 0 0 0 14 0v-1" />
              <path d="M12 19v3" />
              <path d="M8 22h8" />
            </svg>
          )}
        </button>
        <button className="btn icon-btn settings" onClick={props.onOpenSettings} disabled={busy} aria-label="Open settings" title="Open settings">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 9.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5Z" />
            <path d="M19.4 15a1 1 0 0 0 .2 1.1l.1.1a1 1 0 0 1 0 1.4l-1 1a1 1 0 0 1-1.4 0l-.1-.1a1 1 0 0 0-1.1-.2 1 1 0 0 0-.6.9V20a1 1 0 0 1-1 1h-1.5a1 1 0 0 1-1-1v-.2a1 1 0 0 0-.6-.9 1 1 0 0 0-1.1.2l-.1.1a1 1 0 0 1-1.4 0l-1-1a1 1 0 0 1 0-1.4l.1-.1a1 1 0 0 0 .2-1.1 1 1 0 0 0-.9-.6H4a1 1 0 0 1-1-1v-1.5a1 1 0 0 1 1-1h.2a1 1 0 0 0 .9-.6 1 1 0 0 0-.2-1.1l-.1-.1a1 1 0 0 1 0-1.4l1-1a1 1 0 0 1 1.4 0l.1.1a1 1 0 0 0 1.1.2 1 1 0 0 0 .6-.9V4a1 1 0 0 1 1-1h1.5a1 1 0 0 1 1 1v.2a1 1 0 0 0 .6.9 1 1 0 0 0 1.1-.2l.1-.1a1 1 0 0 1 1.4 0l1 1a1 1 0 0 1 0 1.4l-.1.1a1 1 0 0 0-.2 1.1 1 1 0 0 0 .9.6H20a1 1 0 0 1 1 1v1.5a1 1 0 0 1-1 1h-.2a1 1 0 0 0-.4 1Z" />
          </svg>
        </button>
        <button className="btn icon-btn clear" onClick={props.onClear} disabled={busy} aria-label="Clear transcript and answers" title="Clear transcript and answers">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 7h16" />
            <path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
            <path d="M6 7l1 12a1 1 0 0 0 1 .9h8a1 1 0 0 0 1-.9l1-12" />
            <path d="M10 11v6M14 11v6" />
          </svg>
        </button>
        <button
          className={`btn icon-btn ${props.liveCaptionMode ? "caption-on" : "caption-off"}`}
          onClick={props.onToggleLiveCaptionMode}
          disabled={busy}
          aria-label={captionTitle}
          title={captionTitle}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <rect x="3" y="5" width="18" height="14" rx="2" />
            <path d="M7 10h10M7 14h7" />
          </svg>
        </button>
        <button
          className={`btn icon-btn ${props.questionTriggerMode === "manual" ? "manual-mode-on" : "manual-mode-off"}`}
          onClick={props.onToggleQuestionTriggerMode}
          disabled={busy}
          aria-label={triggerModeTitle}
          title={triggerModeTitle}
        >
          {props.questionTriggerMode === "manual" ? (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="3" y="6" width="18" height="12" rx="2" />
              <path d="M8 12h8" />
              <path d="M6 9h1M9 9h1M12 9h1M15 9h1M18 9h1" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 3v18" />
              <path d="M3 12h18" />
              <circle cx="12" cy="12" r="7" />
            </svg>
          )}
        </button>
      </div>
      {props.liveCaptionMode ? (
        <div className="caption-flags">
          <span className="caption-flag">Word-by-word</span>
          <span className="caption-flag">No history</span>
        </div>
      ) : null}
    </div>
  );
}
