import { useState, type KeyboardEvent, type PointerEvent } from "react";
import { AlertTriangle, Columns2, Eye } from "lucide-react";
import { imagesApi } from "../../api/images";
import { trainingSampleFileUrl } from "../../api/training";
import type { TrainingSample } from "../../types/training";

const STAGE_IMG_CLASS = "training-zoom-stage-img max-w-full max-h-[68vh] object-contain";
const STAGE_IMG_HIDDEN_CLASS = `${STAGE_IMG_CLASS} invisible pointer-events-none`;

export interface SampleZoomStageProps {
  sample: TrainingSample;
  primarySrc: string;
  primaryAlt: string;
  badge?: string;
  pairedSample?: TrainingSample | null;
  pairedBadge?: string;
  pairedDeleting?: boolean;
  deleting: boolean;
  hasPaired: boolean;
  hasCulprit: boolean;
  canPeek: boolean;
  isPeeking: boolean;
  activeCulpritSplit: boolean;
  onStartPeek: () => void;
  onStopPeek: () => void;
  onToggleCulpritSplit: (fromPointer: boolean) => void;
}

export default function SampleZoomStage({
  sample,
  primarySrc,
  primaryAlt,
  badge,
  pairedSample,
  pairedBadge,
  pairedDeleting,
  deleting,
  hasPaired,
  hasCulprit,
  canPeek,
  isPeeking,
  activeCulpritSplit,
  onStartPeek,
  onStopPeek,
  onToggleCulpritSplit,
}: SampleZoomStageProps) {
  const [failedCulpritId, setFailedCulpritId] = useState<string | null>(null);

  const culpritLoadError = hasCulprit && failedCulpritId === sample.nn_image_id;
  const pairedSide = pairedBadge?.split(/\s+/)[0] || "paired";
  const activeStageBadge = isPeeking ? pairedBadge : badge;
  const culpritBadge =
    sample.nn_cosine != null
      ? `Training culprit · cos ${sample.nn_cosine.toFixed(3)}`
      : "Training culprit";

  const handlePeekPointerDown = (e: PointerEvent<HTMLButtonElement>) => {
    if (!canPeek) return;
    e.preventDefault();
    try {
      e.currentTarget.setPointerCapture?.(e.pointerId);
    } catch {
      // Synthetic pointer events without an active pointer id
    }
    onStartPeek();
  };

  const handlePeekPointerUp = (e: PointerEvent<HTMLButtonElement>) => {
    try {
      if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId);
      }
    } catch {
      // Ignore if pointer capture was already released
    }
    onStopPeek();
  };

  const handlePeekKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if ((e.code === "Space" || e.key === " " || e.key === "Enter") && canPeek) {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) onStartPeek();
    }
  };

  const handlePeekKeyUp = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.code === "Space" || e.key === " " || e.key === "Enter") {
      e.preventDefault();
      onStopPeek();
    }
  };

  return (
    <>
      {(hasPaired || hasCulprit) && (
        <div className="flex flex-wrap items-center gap-2 mb-2.5">
          {hasPaired && (
            <button
              type="button"
              data-testid="sample-zoom-peek-btn"
              className={isPeeking ? "chip training-zoom-chip on" : "chip training-zoom-chip"}
              aria-pressed={isPeeking}
              disabled={activeCulpritSplit || Boolean(pairedDeleting)}
              title={
                activeCulpritSplit
                  ? "Exit culprit split to peek paired sample"
                  : `Hold Space or press and hold to peek ${pairedBadge ?? pairedSide}`
              }
              onPointerDown={handlePeekPointerDown}
              onPointerUp={handlePeekPointerUp}
              onPointerCancel={onStopPeek}
              onKeyDown={handlePeekKeyDown}
              onKeyUp={handlePeekKeyUp}
              onBlur={onStopPeek}
            >
              <Eye size={12} /> Hold Space: Peek {pairedSide}
            </button>
          )}
          {hasCulprit && (
            <button
              type="button"
              data-testid="sample-zoom-culprit-toggle"
              className={activeCulpritSplit ? "chip training-zoom-chip on" : "chip training-zoom-chip"}
              aria-pressed={activeCulpritSplit}
              onClick={(e) => onToggleCulpritSplit(e.detail > 0)}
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
              {deleting ? (
                <div className="py-16 text-sm text-fg-mute">Removing…</div>
              ) : (
                <img
                  key={sample.id}
                  src={primarySrc}
                  alt={primaryAlt}
                  className="max-w-full max-h-[68vh] object-contain"
                />
              )}
              <span className="on-media training-zoom-badge" data-testid="sample-zoom-stage-badge">
                {badge ?? `@${sample.step}`}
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
                  key={sample.nn_image_id}
                  src={imagesApi.fileUrl(sample.nn_image_id!)}
                  alt="Nearest training image culprit"
                  className="max-w-full max-h-[68vh] object-contain"
                  data-testid="sample-zoom-culprit-img"
                  onError={() => setFailedCulpritId(sample.nn_image_id)}
                />
              )}
              <span className="on-media training-zoom-badge" data-testid="sample-zoom-culprit-badge">
                {sample.nn_flagged && <AlertTriangle size={11} className="text-warn" />}
                {culpritBadge}
              </span>
            </div>
          </div>
        </div>
      ) : (
        <div className="training-zoom-stage relative bg-bg rounded border border-line overflow-hidden mb-3">
          {deleting && !isPeeking && (
            <div className="training-zoom-stage-img py-16 text-sm text-fg-mute">Removing…</div>
          )}
          {!deleting && (
            <img
              key={sample.id}
              src={primarySrc}
              alt={primaryAlt}
              className={isPeeking ? STAGE_IMG_HIDDEN_CLASS : STAGE_IMG_CLASS}
              aria-hidden={isPeeking}
              data-testid="sample-zoom-primary-img"
            />
          )}
          {pairedSample && !pairedDeleting && (
            <img
              key={pairedSample.id}
              src={trainingSampleFileUrl(pairedSample.id, pairedSample.rel_path)}
              alt={pairedSample.prompt_text || pairedBadge || "Paired sample"}
              className={isPeeking ? STAGE_IMG_CLASS : STAGE_IMG_HIDDEN_CLASS}
              aria-hidden={!isPeeking}
              data-testid="sample-zoom-paired-img"
            />
          )}
          {activeStageBadge && (
            <span className="on-media training-zoom-badge" data-testid="sample-zoom-stage-badge">
              {activeStageBadge}
            </span>
          )}
        </div>
      )}
    </>
  );
}
