import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, ChevronLeft, ChevronRight, Columns2, Eye, X } from "lucide-react";
import { imagesApi } from "../../api/images";
import { trainingSampleFileUrl } from "../../api/training";
import { useModalBehavior } from "../../hooks/useModalBehavior";
import type { TrainingCheckpoint, TrainingSample } from "../../types/training";
import { isTextEntryTarget } from "../../utils/keyboard";
import { formatSampleMetaLine } from "../../utils/trainingSampleGroups";
import InlineNoteEditor, { type InlineNoteEditorHandle } from "./InlineNoteEditor";

export type { ZoomSampleItem } from "../../utils/trainingSampleGroups";

const INTERACTIVE_SPACE_SELECTOR =
  'button, a, [role="button"], [role="tab"], [role="menuitem"], summary';
const STAGE_IMG_CLASS = "max-w-full max-h-[68vh] object-contain";
const STAGE_IMG_HIDDEN_CLASS =
  "max-w-full max-h-[68vh] object-contain invisible absolute pointer-events-none";

interface SampleZoomModalProps {
  sample: TrainingSample;
  checkpoint: TrainingCheckpoint | null;
  label: string;
  badge?: string;
  pairedSample?: TrainingSample | null;
  pairedBadge?: string;
  pairedDeleting?: boolean;
  deleting: boolean;
  index: number;
  total: number;
  onNavigate: (index: number) => void;
  onSaveCheckpointNotes: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
  onClose: () => void;
  onInspectCulprit: (imageId: string) => void;
}

export function SampleZoomModal(p: SampleZoomModalProps) {
  const { index, total, onNavigate, onClose, onInspectCulprit } = p;
  const canPrev = index > 0;
  const canNext = index >= 0 && index < total - 1;
  const prevBtnRef = useRef<HTMLButtonElement | null>(null);
  const nextBtnRef = useRef<HTMLButtonElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const noteEditorRef = useRef<InlineNoteEditorHandle | null>(null);

  const [peekingSampleId, setPeekingSampleId] = useState<string | null>(null);
  const [showCulpritSplit, setShowCulpritSplit] = useState(false);
  const [failedCulpritId, setFailedCulpritId] = useState<string | null>(null);

  const hasPaired = p.pairedSample != null;
  const hasCulprit = Boolean(p.sample.nn_image_id);
  const activeCulpritSplit = showCulpritSplit && hasCulprit;
  const canPeek = hasPaired && !activeCulpritSplit && !p.pairedDeleting;
  const isPeeking = peekingSampleId === p.sample.id && canPeek;
  const culpritLoadError = hasCulprit && failedCulpritId === p.sample.nn_image_id;
  const stopPeek = useCallback(() => setPeekingSampleId(null), []);

  useEffect(() => {
    if (!hasPaired) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.code !== "Space" && e.key !== " ") return;
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (!canPeek || isTextEntryTarget(e)) return;
      const target = e.target as HTMLElement | null;
      if (target?.closest(INTERACTIVE_SPACE_SELECTOR)) return;
      e.preventDefault();
      if (e.repeat) return;
      setPeekingSampleId(p.sample.id);
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === "Space" || e.key === " ") setPeekingSampleId(null);
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", stopPeek);
    document.addEventListener("visibilitychange", stopPeek);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", stopPeek);
      document.removeEventListener("visibilitychange", stopPeek);
      setPeekingSampleId(null);
    };
  }, [hasPaired, canPeek, p.sample.id, stopPeek]);

  const flushNotes = useCallback(async () => {
    if (!noteEditorRef.current) return true;
    return noteEditorRef.current.flush();
  }, []);

  const handleNavigate = useCallback(
    async (nextIdx: number) => {
      if (!(await flushNotes())) return;
      const active = document.activeElement;
      if (nextIdx === total - 1 && active === nextBtnRef.current) {
        const target = prevBtnRef.current && !prevBtnRef.current.disabled ? prevBtnRef.current : closeBtnRef.current;
        target?.focus();
      } else if (nextIdx === 0 && active === prevBtnRef.current) {
        const target = nextBtnRef.current && !nextBtnRef.current.disabled ? nextBtnRef.current : closeBtnRef.current;
        target?.focus();
      }
      setPeekingSampleId(null);
      onNavigate(nextIdx);
    },
    [flushNotes, onNavigate, total],
  );

  const handleClose = useCallback(() => {
    void (async () => {
      if (!(await flushNotes())) return;
      onClose();
    })();
  }, [flushNotes, onClose]);

  const { overlayProps, panelProps } = useModalBehavior({
    onClose: handleClose,
    label: p.label,
    closeOnBackdrop: true,
    autoFocus: false,
  });

  useEffect(() => {
    panelProps.ref.current?.focus();
  }, [panelProps.ref]);

  const handleInspectCulprit = () => {
    const id = p.sample.nn_image_id;
    if (!id) return;
    void (async () => {
      if (!(await flushNotes())) return;
      onClose();
      onInspectCulprit(id);
    })();
  };

  useEffect(() => {
    if (total <= 1) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || isTextEntryTarget(e)) return;
      const nextIdx =
        e.key === "ArrowLeft" && canPrev ? index - 1
        : e.key === "ArrowRight" && canNext ? index + 1
        : e.key === "Home" && index !== 0 ? 0
        : e.key === "End" && index !== total - 1 ? total - 1
        : null;
      if (nextIdx === null) return;
      e.preventDefault();
      void handleNavigate(nextIdx);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canNext, canPrev, handleNavigate, index, total]);

  const ckMeta = p.checkpoint
    ? [
        p.checkpoint.epoch != null ? `ep ${p.checkpoint.epoch}` : null,
        p.checkpoint.loss_mean != null ? `loss ${p.checkpoint.loss_mean.toFixed(4)}` : null,
        p.checkpoint.filename,
      ].filter(Boolean).join(" · ")
    : "";

  const primarySrc = trainingSampleFileUrl(p.sample.id, p.sample.rel_path);
  const primaryAlt = p.sample.prompt_text || p.label;
  const pairedSide = p.pairedBadge?.split(/\s+/)[0] || "paired";
  const activeStageBadge = isPeeking ? p.pairedBadge : p.badge;
  const culpritBadge =
    p.sample.nn_cosine != null
      ? `Training culprit · cos ${p.sample.nn_cosine.toFixed(3)}`
      : "Training culprit";

  return (
    <div className="dialog-bg" {...overlayProps}>
      <div
        className="dialog"
        style={{ maxWidth: "min(1400px, 94vw)", width: "94vw", maxHeight: "94vh", overflowY: "auto" }}
        {...panelProps}
      >
      <div className="flex items-center justify-between gap-3 mb-2.5">
        <h3 className="m-0 truncate min-w-0 flex-1">{p.label}</h3>
        <div className="flex items-center gap-1.5 shrink-0">
          {total > 1 && (
            <>
              <button
                ref={prevBtnRef} type="button" className="icon-btn"
                aria-label="Previous sample" title="Previous sample (←)"
                disabled={!canPrev} onClick={() => void handleNavigate(index - 1)}
              >
                <ChevronLeft size={16} />
              </button>
              <span className="font-mono training-tnum text-xs text-fg-mute px-1 select-none" data-testid="sample-zoom-counter">
                {index + 1} / {total}
              </span>
              <button
                ref={nextBtnRef} type="button" className="icon-btn"
                aria-label="Next sample" title="Next sample (→)"
                disabled={!canNext} onClick={() => void handleNavigate(index + 1)}
              >
                <ChevronRight size={16} />
              </button>
            </>
          )}
          <button ref={closeBtnRef} type="button" className="icon-btn" aria-label="Close zoom" onClick={handleClose}>
            <X size={16} />
          </button>
        </div>
      </div>

      {(hasPaired || hasCulprit) && (
        <div className="flex flex-wrap items-center gap-2 mb-2.5">
          {hasPaired && (
            <button
              type="button" data-testid="sample-zoom-peek-btn"
              className={isPeeking ? "chip on" : "chip"} aria-pressed={isPeeking}
              disabled={activeCulpritSplit || Boolean(p.pairedDeleting)}
              title={
                activeCulpritSplit
                  ? "Exit culprit split to peek paired sample"
                  : `Hold Space or press and hold to peek ${p.pairedBadge ?? pairedSide}`
              }
              onPointerDown={(e) => {
                if (!canPeek) return;
                e.preventDefault();
                setPeekingSampleId(p.sample.id);
              }}
              onPointerUp={stopPeek} onPointerLeave={stopPeek}
              onPointerCancel={stopPeek} onBlur={stopPeek}
            >
              <Eye size={12} /> Hold Space: Peek {pairedSide}
            </button>
          )}
          {hasCulprit && (
            <button
              type="button" data-testid="sample-zoom-culprit-toggle"
              className={activeCulpritSplit ? "chip on" : "chip"} aria-pressed={activeCulpritSplit}
              onClick={() => {
                setShowCulpritSplit((prev) => {
                  if (!prev) setPeekingSampleId(null);
                  return !prev;
                });
              }}
            >
              <Columns2 size={12} /> Compare culprit
            </button>
          )}
        </div>
      )}

      {activeCulpritSplit ? (
        <div className="training-zoom-stage-wrap mb-3">
          <div className="training-zoom-split" data-testid="sample-zoom-culprit-split">
            <div className="training-zoom-pane">
              {p.deleting ? (
                <div className="py-16 text-sm text-fg-mute">Removing…</div>
              ) : (
                <img src={primarySrc} alt={primaryAlt} className={STAGE_IMG_CLASS} />
              )}
              <span className="on-media training-zoom-badge" data-testid="sample-zoom-stage-badge">
                {p.badge ?? `@${p.sample.step}`}
              </span>
            </div>
            <div className="training-zoom-pane">
              {culpritLoadError ? (
                <div
                  data-testid="sample-zoom-culprit-deleted"
                  className="flex flex-col items-center justify-center gap-1.5 px-6 py-16 text-center text-xs text-fg-mute"
                >
                  <AlertTriangle size={18} className="text-warn" />
                  <span>Training image deleted from dataset</span>
                </div>
              ) : (
                <img
                  src={imagesApi.fileUrl(p.sample.nn_image_id!)}
                  alt="Nearest training image culprit"
                  className={STAGE_IMG_CLASS}
                  data-testid="sample-zoom-culprit-img"
                  onError={() => setFailedCulpritId(p.sample.nn_image_id)}
                />
              )}
              <span className="on-media training-zoom-badge" data-testid="sample-zoom-culprit-badge">
                {p.sample.nn_flagged && <AlertTriangle size={11} className="text-warn" />}
                {culpritBadge}
              </span>
            </div>
          </div>
        </div>
      ) : (
        <div className="training-zoom-stage relative flex items-center justify-center bg-bg rounded border border-line overflow-hidden mb-3 min-h-[240px]">
          {p.deleting && !isPeeking && <div className="py-16 text-sm text-fg-mute">Removing…</div>}
          {!p.deleting && (
            <img
              src={primarySrc} alt={primaryAlt}
              className={isPeeking ? STAGE_IMG_HIDDEN_CLASS : STAGE_IMG_CLASS}
              aria-hidden={isPeeking} data-testid="sample-zoom-primary-img"
            />
          )}
          {p.pairedSample && !p.pairedDeleting && (
            <img
              src={trainingSampleFileUrl(p.pairedSample.id, p.pairedSample.rel_path)}
              alt={p.pairedSample.prompt_text || p.pairedBadge || "Paired sample"}
              className={isPeeking ? STAGE_IMG_CLASS : STAGE_IMG_HIDDEN_CLASS}
              aria-hidden={!isPeeking} data-testid="sample-zoom-paired-img"
            />
          )}
          {activeStageBadge && (
            <span className="on-media training-zoom-badge" data-testid="sample-zoom-stage-badge">
              {activeStageBadge}
            </span>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-fg-mute">
        <div className="min-w-0 flex-1">
          {p.sample.prompt_text && <div className="text-fg mb-1">{p.sample.prompt_text}</div>}
          <div className="font-mono flex flex-wrap items-center gap-x-3 gap-y-0.5">
            <span>{formatSampleMetaLine(p.sample, true)}</span>
            {total > 1 && <span className="text-fg-dim">← / → to navigate</span>}
          </div>
        </div>
        {p.sample.nn_image_id && (
          <button type="button" className="btn sm" onClick={handleInspectCulprit}>
            Inspect culprit
          </button>
        )}
      </div>

      {p.checkpoint && (
        <div className="mt-3 pt-3 border-t border-line flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-fg-mute">
            <span className="font-medium text-fg">
              Checkpoint <span className="font-mono">@{p.checkpoint.step.toLocaleString()}</span> notes
            </span>
            {ckMeta && (
              <span className="font-mono training-tnum text-[11px] truncate max-w-[60%]" title={ckMeta}>
                {ckMeta}
              </span>
            )}
          </div>
          <InlineNoteEditor
            ref={noteEditorRef} key={p.checkpoint.id}
            className="training-ck-note-input text-xs"
            testId="sample-zoom-checkpoint-note"
            ariaLabel={`Checkpoint notes for step ${p.checkpoint.step}`}
            placeholder="Notes for this checkpoint… (Enter to save, Shift+Enter for new line)"
            notes={p.checkpoint.notes}
            onSave={(val) => p.onSaveCheckpointNotes(p.checkpoint!.run_id, p.checkpoint!.id, val)}
          />
        </div>
      )}
      </div>
    </div>
  );
}
