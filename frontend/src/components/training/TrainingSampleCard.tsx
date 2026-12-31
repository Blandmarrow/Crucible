import type { ReactNode } from "react";
import { AlertTriangle, Maximize2, X } from "lucide-react";
import { trainingSampleFileUrl } from "../../api/training";
import type { TrainingSample } from "../../types/training";
import ModalShell from "../common/ModalShell";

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
        className="relative flex items-center justify-center bg-bg overflow-hidden"
        style={{ aspectRatio: p.compact ? "1 / 1" : "4 / 3", maxHeight: p.compact ? 240 : 340 }}
      >
        {p.deleting ? (
          <div className="flex items-center justify-center w-full h-full text-xs text-fg-mute">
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
              loading="lazy"
              className="max-w-full max-h-full object-contain"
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
  label: string;
  deleting: boolean;
  onClose: () => void;
  onInspectCulprit: (imageId: string) => void;
}) {
  return (
    <ModalShell
      label={p.label}
      onClose={p.onClose}
      closeOnBackdrop
      style={{ maxWidth: 920, width: "92vw" }}
    >
      <div className="flex items-center justify-between gap-3 mb-3">
        <h3 className="m-0 truncate">{p.label}</h3>
        <button type="button" className="icon-btn" aria-label="Close zoom" onClick={p.onClose}>
          <X size={16} />
        </button>
      </div>
      <div className="flex items-center justify-center bg-bg rounded border border-line overflow-hidden mb-3 min-h-[240px]">
        {p.deleting ? (
          <div className="py-16 text-sm text-fg-mute">Removing…</div>
        ) : (
          <img
            src={trainingSampleFileUrl(p.sample.id, p.sample.rel_path)}
            alt={p.sample.prompt_text || p.label}
            className="max-w-full max-h-[70vh] object-contain"
          />
        )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-fg-mute">
        <div className="min-w-0 flex-1">
          {p.sample.prompt_text && <div className="text-fg mb-1">{p.sample.prompt_text}</div>}
          <div className="font-mono">{sampleMetaLine(p.sample, true)}</div>
        </div>
        {p.sample.nn_image_id && (
          <button
            type="button"
            className="btn sm"
            onClick={() => {
              const id = p.sample.nn_image_id!;
              p.onClose();
              p.onInspectCulprit(id);
            }}
          >
            Inspect culprit
          </button>
        )}
      </div>
    </ModalShell>
  );
}
