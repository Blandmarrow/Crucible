import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { trainingSampleFileUrl } from "../../api/training";
import { useModalBehavior } from "../../hooks/useModalBehavior";
import type {
  CheckpointVerdict,
  TrainingCheckpoint,
  TrainingSample,
} from "../../types/training";
import { isTextEntryTarget } from "../../utils/keyboard";
import { formatSampleMetaLine } from "../../utils/trainingSampleGroups";
import CheckpointVerdictPills from "./CheckpointVerdictPills";
import InlineNoteEditor, { type InlineNoteEditorHandle } from "./InlineNoteEditor";
import SampleZoomStage from "./SampleZoomStage";

const INTERACTIVE_SPACE_SELECTOR =
  'button, a, [role="button"], [role="tab"], [role="menuitem"], summary';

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
  onUpdateCheckpointVerdict: (
    runId: string,
    checkpointId: string,
    verdict: CheckpointVerdict | null,
  ) => Promise<boolean>;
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
  const [savingVerdictId, setSavingVerdictId] = useState<string | null>(null);

  const hasPaired = p.pairedSample != null;
  const hasCulprit = Boolean(p.sample.nn_image_id);
  const activeCulpritSplit = showCulpritSplit && hasCulprit;
  const canPeek = hasPaired && !activeCulpritSplit && !p.pairedDeleting;
  const isPeeking = peekingSampleId === p.sample.id && canPeek;
  const startPeek = useCallback(() => setPeekingSampleId(p.sample.id), [p.sample.id]);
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

  const handleNavigate = useCallback(
    async (nextIdx: number, fromPointer = false) => {
      if (!(await flushNotes())) return;
      if (!fromPointer) {
        const active = document.activeElement;
        if (nextIdx === total - 1 && active === nextBtnRef.current) {
          const target =
            prevBtnRef.current && !prevBtnRef.current.disabled
              ? prevBtnRef.current
              : closeBtnRef.current;
          target?.focus();
        } else if (nextIdx === 0 && active === prevBtnRef.current) {
          const target =
            nextBtnRef.current && !nextBtnRef.current.disabled
              ? nextBtnRef.current
              : closeBtnRef.current;
          target?.focus();
        }
      }
      setPeekingSampleId(null);
      onNavigate(nextIdx);
    },
    [flushNotes, onNavigate, total],
  );

  const handleArrowClick = (nextIdx: number, fromPointer: boolean) => {
    void (async () => {
      await handleNavigate(nextIdx, fromPointer);
      if (fromPointer) panelProps.ref.current?.focus();
    })();
  };

  const handleToggleCulpritSplit = (fromPointer: boolean) => {
    setShowCulpritSplit((prev) => {
      if (!prev) setPeekingSampleId(null);
      return !prev;
    });
    if (fromPointer) {
      panelProps.ref.current?.focus();
    }
  };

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
      if (e.key === "ArrowLeft" && canPrev) {
        e.preventDefault();
        void handleNavigate(index - 1);
      } else if (e.key === "ArrowRight" && canNext) {
        e.preventDefault();
        void handleNavigate(index + 1);
      } else if (e.key === "Home" && index !== 0) {
        e.preventDefault();
        void handleNavigate(0);
      } else if (e.key === "End" && index !== total - 1) {
        e.preventDefault();
        void handleNavigate(total - 1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canNext, canPrev, handleNavigate, index, total]);

  const ckMeta = p.checkpoint
    ? [
        p.checkpoint.epoch != null ? `ep ${p.checkpoint.epoch}` : null,
        p.checkpoint.loss_mean != null ? `loss ${p.checkpoint.loss_mean.toFixed(4)}` : null,
        p.checkpoint.filename,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

  const primarySrc = trainingSampleFileUrl(p.sample.id, p.sample.rel_path);
  const primaryAlt = p.sample.prompt_text || p.label;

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
                  ref={prevBtnRef}
                  type="button"
                  className="icon-btn"
                  aria-label="Previous sample"
                  title="Previous sample (←)"
                  disabled={!canPrev}
                  onClick={(e) => handleArrowClick(index - 1, e.detail > 0)}
                >
                  <ChevronLeft size={16} />
                </button>
                <span
                  className="font-mono training-tnum text-xs text-fg-mute px-1 select-none"
                  data-testid="sample-zoom-counter"
                >
                  {index + 1} / {total}
                </span>
                <button
                  ref={nextBtnRef}
                  type="button"
                  className="icon-btn"
                  aria-label="Next sample"
                  title="Next sample (→)"
                  disabled={!canNext}
                  onClick={(e) => handleArrowClick(index + 1, e.detail > 0)}
                >
                  <ChevronRight size={16} />
                </button>
              </>
            )}
            <button
              ref={closeBtnRef}
              type="button"
              className="icon-btn"
              aria-label="Close zoom"
              onClick={handleClose}
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <SampleZoomStage
          sample={p.sample}
          primarySrc={primarySrc}
          primaryAlt={primaryAlt}
          badge={p.badge}
          pairedSample={p.pairedSample}
          pairedBadge={p.pairedBadge}
          pairedDeleting={p.pairedDeleting}
          deleting={p.deleting}
          hasPaired={hasPaired}
          hasCulprit={hasCulprit}
          canPeek={canPeek}
          isPeeking={isPeeking}
          activeCulpritSplit={activeCulpritSplit}
          onStartPeek={startPeek}
          onStopPeek={stopPeek}
          onToggleCulpritSplit={handleToggleCulpritSplit}
        />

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
          <div className="mt-3 pt-3 border-t border-line flex flex-col gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-fg-mute">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-fg">
                  Checkpoint <span className="font-mono">@{p.checkpoint.step.toLocaleString()}</span>
                </span>
                <CheckpointVerdictPills
                  verdict={p.checkpoint.verdict}
                  disabled={savingVerdictId === p.checkpoint.id}
                  step={p.checkpoint.step}
                  testIdPrefix="sample-zoom-verdict"
                  onChange={(next) => {
                    const ck = p.checkpoint!;
                    setSavingVerdictId(ck.id);
                    void p.onUpdateCheckpointVerdict(ck.run_id, ck.id, next).finally(() => {
                      setSavingVerdictId((cur) => (cur === ck.id ? null : cur));
                    });
                  }}
                  onPointerSelect={() => panelProps.ref.current?.focus()}
                />
              </div>
              {ckMeta && (
                <span className="font-mono training-tnum text-[11px] truncate max-w-[45%]" title={ckMeta}>
                  {ckMeta}
                </span>
              )}
            </div>
            <InlineNoteEditor
              ref={noteEditorRef}
              key={p.checkpoint.id}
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
