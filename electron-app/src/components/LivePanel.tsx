import React, { useEffect, useMemo, useRef, useState } from "react";
import type { TranscriptLine } from "../types/contracts";

interface PanelProps {
  title: string;
  lines: TranscriptLine[];
  panelClassName?: string;
  headerLeftControl?: React.ReactNode;
  subtitle?: string;
  statusPill?: string;
  animateNewCards?: boolean;
  partial?: string;
  partialIsQuestion?: boolean;
  loadingRows?: number[];
  loadingLabel?: string;
  partialLoadingLabel?: string;
  captionMode?: boolean;
  speechActive?: boolean;
  currentFinalText?: string;
  currentFinalIsQuestion?: boolean;
  retainedFinalText?: string;
  retainedFinalFading?: boolean;
  alwaysAutoScroll?: boolean;
  newestOnTop?: boolean;
}

export function LivePanel({
  title,
  lines,
  panelClassName = "",
  headerLeftControl,
  subtitle,
  statusPill,
  animateNewCards = false,
  partial,
  partialIsQuestion = false,
  loadingRows = [],
  loadingLabel = "Loading...",
  partialLoadingLabel = "Transcribing...",
  captionMode = false,
  speechActive = false,
  currentFinalText = "",
  currentFinalIsQuestion = false,
  retainedFinalText = "",
  retainedFinalFading = false,
  alwaysAutoScroll = false,
  newestOnTop = false
}: PanelProps) {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const stickToEdgeRef = useRef(true);
  const visibleLinesBase = lines;
  const visibleLines = newestOnTop ? [...visibleLinesBase].reverse() : visibleLinesBase;
  const loadingRowSet = useMemo(() => new Set(loadingRows), [loadingRows]);
  const [animatedRows, setAnimatedRows] = useState<Set<number>>(new Set());
  const lastLineCountRef = useRef(lines.length);
  const loadingRowsKey = loadingRows.join(",");

  useEffect(() => {
    const el = bodyRef.current;
    if (!el) {
      return;
    }

    const updateStickiness = () => {
      if (newestOnTop) {
        stickToEdgeRef.current = el.scrollTop <= 48;
        return;
      }
      const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
      stickToEdgeRef.current = distanceFromBottom <= 48;
    };

    updateStickiness();
    el.addEventListener("scroll", updateStickiness, { passive: true });
    return () => {
      el.removeEventListener("scroll", updateStickiness);
    };
  }, [newestOnTop]);

  useEffect(() => {
    if (!bodyRef.current) {
      return;
    }
    if (!alwaysAutoScroll) {
      return;
    }
    if (!stickToEdgeRef.current) {
      return;
    }
    const el = bodyRef.current;
    const rafId = requestAnimationFrame(() => {
      if (newestOnTop) {
        el.scrollTop = 0;
      } else {
        el.scrollTop = el.scrollHeight;
      }
    });
    return () => cancelAnimationFrame(rafId);
  }, [lines, partial, loadingRowsKey, captionMode, currentFinalText, retainedFinalText, retainedFinalFading, alwaysAutoScroll, newestOnTop]);

  useEffect(() => {
    if (!animateNewCards) {
      lastLineCountRef.current = lines.length;
      return;
    }
    const prev = lastLineCountRef.current;
    const next = lines.length;
    lastLineCountRef.current = next;
    if (next <= prev) {
      return;
    }
    const newRows = new Set<number>();
    for (let i = prev; i < next; i += 1) {
      newRows.add(i);
    }
    setAnimatedRows((current) => new Set([...current, ...newRows]));
    const timer = setTimeout(() => {
      setAnimatedRows((current) => {
        const updated = new Set(current);
        for (const idx of newRows) {
          updated.delete(idx);
        }
        return updated;
      });
    }, 700);
    return () => clearTimeout(timer);
  }, [animateNewCards, lines.length]);

  return (
    <section className={`panel ${panelClassName}`.trim()}>
      <header className="panel-header">
        <div className="panel-header-main">
          {headerLeftControl ? <div className="panel-header-left-control">{headerLeftControl}</div> : null}
          <span>{title}</span>
          {statusPill ? <span className="panel-status-pill">{statusPill}</span> : null}
        </div>
        {subtitle ? <div className="panel-header-subtitle">{subtitle}</div> : null}
      </header>
      <div className="panel-body" ref={bodyRef}>
        {speechActive ? (
          <div className="speech-active-indicator">
            <span className="speech-active-dot" />
            Speech detected
          </div>
        ) : null}
        {captionMode ? (
          <div className="caption-live">
            {retainedFinalText ? (
              <p className={retainedFinalFading ? "caption-retained fading" : "caption-retained"}>{retainedFinalText}</p>
            ) : null}
            {partial ? (
              <p className={partialIsQuestion ? "panel-partial caption-current question" : "panel-partial caption-current"}>
                <span className="panel-inline-loading" />
                {partial}
                <span className="panel-partial-label">{partialLoadingLabel}</span>
              </p>
            ) : (
              <p className={currentFinalIsQuestion ? "caption-current-final question" : "caption-current-final"}>
                {currentFinalText || "Waiting for input..."}
              </p>
            )}
          </div>
        ) : (
          <>
        {partial && newestOnTop ? (
          <p className={partialIsQuestion ? "panel-partial question" : "panel-partial"}>
            <span className="panel-inline-loading" />
            {partial}
            <span className="panel-partial-label">{partialLoadingLabel}</span>
          </p>
        ) : null}
        {visibleLines.length > 0 ? (
          <div className="panel-text">
            {visibleLines.map((line, idx) => {
              const originalIndex = newestOnTop ? visibleLinesBase.length - 1 - idx : idx;
              const rowIndex = originalIndex;
              const loading = loadingRowSet.has(rowIndex);
              const text = line.text || (loading ? loadingLabel : "");
              const qa = parseQA(text);
              const isNewestEntry = rowIndex === lines.length - 1;
              const rowClass = loading
                ? "panel-line loading"
                : line.isQuestion
                  ? "panel-line question"
                  : qa
                    ? "panel-line qa-card"
                    : "panel-line";
              const animateClass = animatedRows.has(rowIndex) ? "qa-card-enter" : "";
              const newestClass = isNewestEntry ? "newest-entry" : "";
              return (
                <p key={rowIndex} className={`${rowClass} ${animateClass} ${newestClass}`.trim()}>
                  {text ? renderFormattedLine(text) : "No entries yet."}
                </p>
              );
            })}
          </div>
        ) : (
          <p className="panel-text panel-empty">Waiting for input...</p>
        )}
        {partial && !newestOnTop ? (
          <p className={partialIsQuestion ? "panel-partial question" : "panel-partial"}>
            <span className="panel-inline-loading" />
            {partial}
            <span className="panel-partial-label">{partialLoadingLabel}</span>
          </p>
        ) : null}
          </>
        )}
      </div>
    </section>
  );
}

function renderFormattedLine(text: string): React.ReactNode {
  const qa = parseQA(text);
  if (!qa) {
    return text;
  }
  const q = qa.q;
  const a = qa.a;
  return (
    <>
      <span className="qa-question-label">Q:</span>{" "}
      <span className="qa-question-text">{q}</span>
      {"\n"}
      <span className="qa-answer-label">A:</span>{" "}
      <span className="qa-answer-text">{a}</span>
    </>
  );
}

function parseQA(text: string): { q: string; a: string } | null {
  const match = text.match(/^Q:\s*([\s\S]*?)\nA:\s*([\s\S]*)$/);
  if (!match) {
    return null;
  }
  return { q: match[1].trim(), a: match[2].trim() };
}
