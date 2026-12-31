import { useCallback, useEffect, useRef, type ReactNode } from "react";
import { AlertTriangle, ChevronLeft, ChevronRight, Maximize2, X } from "lucide-react";
import { trainingSampleFileUrl } from "../../api/training";
import type { TrainingCheckpoint, TrainingSample } from "../../types/training";
import { isTextEntryTarget } from "../../utils/keyboard";
import ModalShell from "../common/ModalShell";
import InlineNoteEditor, { type InlineNoteEditorHandle } from "./InlineNoteEditor";

export interface ZoomSampleItem {
  key: string;
  sample: TrainingSample;
  checkpoint: TrainingCheckpoint | null;
  label: string;
}

const SCRIM_BG = { background: "rgba(0, 0, 0, 0.72)" };

function sampleMetaLine(s: TrainingSample, includeCosine = false): string {
  return [
    s.seed != null ? `seed ${s.seed}` : "no seed",
    s.width && s.height ? `${s.width}×${s.height}` : null,
    includeCosine ? (s.nn_cosine != null ? `cos ${s.nn_cosine.toFixed(3)}` : "unchecked") : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function PromptGroupCard(p: {
  index: number;
  text: string;
  seed: number | null;
  promptsDiffer?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="rounded-lg border border-line bg-surface p-3 flex flex-col gap-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
        <span className="font-medium text-fg">
          <span className="font-mono text-fg-dim mr-2">#{p.index}</span>
          {p.promptsDiffer ? (
            <span className="badge warn text-[10.5px]">Prompts differ between A and B</span>
          ) : (
            p.text || "(no prompt text)"
          )}
        </span>
        {!p.promptsDiffer && p.seed != null && (
          <span className="font-mono text-fg-dim shrink-0">seed {p.seed}</span>
        )}
      </div>
      {p.children}
    </div>
  );
}

export function SampleCard(p: {
  sample: TrainingSample | null;
  badgeText: string;
  deleting: boolean;
  promptCaption?: string;
  onZoom: (s: TrainingSample) => void;
  onInspectCulprit: (imageId: string) => void;
  compact?: boolean;
}) {
  const { sample } = p;
  if (!sample) {
    return (
      <div
        className="flex items-center justify-center rounded border border-dashed border-line bg-surface-2 text-fg-dim text-xs"
        style={{ minHeight: p.compact ? 160 : 220 }}
      >
        No sample for {p.badgeText}
      </div>
    );
  }

  const cosLabel = sample.nn_cosine != null ? `cos ${sample.nn_cosine.toFixed(2)}` : "unchecked";
  const cosColor = sample.nn_flagged
    ? "var(--warn)"
    : sample.nn_cosine != null
      ? "var(--fg)"
      : "var(--fg-mute)";

  return (
    <div className="flex flex-col rounded border border-line bg-surface-2 overflow-hidden">
      {p.promptCaption !== undefined && (
        <div className="px-2.5 py-1.5 border-b border-line text-[11.5px] text-fg bg-surface">
          <span className="font-mono text-fg-dim mr-1.5">{p.badgeText}:</span>
          {p.promptCaption || "(no prompt text)"}
        </div>
      )}
      <div
        className={`relative flex items-center justify-center bg-bg overflow-hidden ${
          p.compact ? "training-sample-stage-compact" : "training-sample-stage"
        }`}
      >
        {p.deleting ? (
          <div
            className="flex items-center justify-center w-full h-full text-xs text-fg-mute"
            style={{ minHeight: p.compact ? 160 : 220 }}
          >
            Removing…
          </div>
        ) : (
          <button
            type="button"
            onClick={() => p.onZoom(sample)}
            className="w-full h-full flex items-center justify-center bg-transparent border-0 p-0 cursor-zoom-in group"
            title="Click to zoom"
          >
            <img
              src={trainingSampleFileUrl(sample.id, sample.rel_path)}
              alt={sample.prompt_text || `Step ${sample.step} prompt ${sample.prompt_index}`}
              width={sample.width ?? undefined}
              height={sample.height ?? undefined}
              loading="lazy"
            />
            <span
              className="on-media absolute bottom-2 right-2 opacity-0 group-hover:opacity-100 transition-opacity rounded px-1.5 py-1 text-fg"
              style={SCRIM_BG}
            >
              <Maximize2 size={12} />
            </span>
          </button>
        )}

        <div className="on-media pointer-events-none absolute top-2 left-2 right-2 flex items-center justify-between gap-1.5">
          <span className="rounded px-1.5 py-0.5 text-[11px] font-mono font-medium text-fg" style={SCRIM_BG}>
            {p.badgeText}
          </span>
          <span
            className="rounded px-1.5 py-0.5 text-[11px] font-mono font-medium flex items-center gap-1"
            style={{ ...SCRIM_BG, color: cosColor }}
          >
            {sample.nn_flagged && <AlertTriangle size={11} />}
            {cosLabel}
          </span>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 border-t border-line text-[11.5px] text-fg-mute">
        <span className="font-mono truncate">{sampleMetaLine(sample)}</span>
        {sample.nn_image_id && (
          <button
            type="button"
            className="link-btn text-[11.5px] shrink-0"
            onClick={() => p.onInspectCulprit(sample.nn_image_id!)}
          >
            Inspect culprit
          </button>
        )}
      </div>
    </div>
  );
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
            <span>{sampleMetaLine(p.sample, true)}</span>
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
