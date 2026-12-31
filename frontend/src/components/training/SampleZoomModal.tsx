import { useCallback, useEffect, useRef } from "react";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { trainingSampleFileUrl } from "../../api/training";
import type { TrainingCheckpoint, TrainingSample } from "../../types/training";
import { isTextEntryTarget } from "../../utils/keyboard";
import { formatSampleMetaLine } from "../../utils/trainingFormat";
import ModalShell from "../common/ModalShell";
import InlineNoteEditor, { type InlineNoteEditorHandle } from "./InlineNoteEditor";

export interface ZoomSampleItem {
  key: string;
  sample: TrainingSample;
  checkpoint: TrainingCheckpoint | null;
  label: string;
}

export function SampleZoomModal(p: {
  sample: TrainingSample;
  checkpoint: TrainingCheckpoint | null;
  label: string;
  deleting: boolean;
  index: number;
  total: number;
  onNavigate: (index: number) => void;
  onSaveCheckpointNotes: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
  onClose: () => void;
  onInspectCulprit: (imageId: string) => void;
}) {
  const { index, total, onNavigate, onClose, onInspectCulprit } = p;
  const canPrev = index > 0;
  const canNext = index >= 0 && index < total - 1;
  const prevBtnRef = useRef<HTMLButtonElement | null>(null);
  const nextBtnRef = useRef<HTMLButtonElement | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const noteEditorRef = useRef<InlineNoteEditorHandle | null>(null);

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

  const ckMeta = p.checkpoint
    ? [
        p.checkpoint.epoch != null ? `ep ${p.checkpoint.epoch}` : null,
        p.checkpoint.loss_mean != null ? `loss ${p.checkpoint.loss_mean.toFixed(4)}` : null,
        p.checkpoint.filename,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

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

  return (
    <ModalShell
      label={p.label}
      onClose={handleClose}
      closeOnBackdrop
      style={{ maxWidth: "min(1400px, 94vw)", width: "94vw", maxHeight: "94vh", overflowY: "auto" }}
    >
      <div className="flex items-center justify-between gap-3 mb-3">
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
                onClick={() => void handleNavigate(index - 1)}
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
                onClick={() => void handleNavigate(index + 1)}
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
      <div className="flex items-center justify-center bg-bg rounded border border-line overflow-hidden mb-3 min-h-[240px]">
        {p.deleting ? (
          <div className="py-16 text-sm text-fg-mute">Removing…</div>
        ) : (
          <img
            src={trainingSampleFileUrl(p.sample.id, p.sample.rel_path)}
            alt={p.sample.prompt_text || p.label}
            className="max-w-full max-h-[68vh] object-contain"
          />
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-fg-mute">
        <div className="min-w-0 flex-1">
          {p.sample.prompt_text && <div className="text-fg mb-1">{p.sample.prompt_text}</div>}
          <div className="font-mono flex flex-wrap items-center gap-x-3 gap-y-0.5">
            <span>{formatSampleMetaLine(p.sample, true)}</span>
            {total > 1 && <span className="text-fg-dim">← / → to navigate</span>}
          </div>
        </div>
        {p.sample.nn_image_id && (
          <button
            type="button"
            className="btn sm"
            onClick={() => {
              const id = p.sample.nn_image_id!;
              void (async () => {
                if (!(await flushNotes())) return;
                onClose();
                onInspectCulprit(id);
              })();
            }}
          >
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
    </ModalShell>
  );
}
