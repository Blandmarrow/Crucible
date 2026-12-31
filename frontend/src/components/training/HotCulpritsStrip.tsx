import { useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, ImageOff } from "lucide-react";
import { imagesApi } from "../../api/images";
import type { HotCulpritEntry } from "../../utils/trainingDiff";

interface Props {
  culprits: HotCulpritEntry[];
  onInspectCulprit: (imageId: string) => void;
}

export default function HotCulpritsStrip({ culprits, onInspectCulprit }: Props) {
  const [open, setOpen] = useState(false);
  const [failedIds, setFailedIds] = useState<ReadonlySet<string>>(() => new Set());

  if (culprits.length === 0) return null;

  const flaggedCount = culprits.filter((c) => c.flagged).length;
  const peakCosine = Math.max(...culprits.map((c) => c.maxCosine));

  const markFailed = (imageId: string) => {
    setFailedIds((prev) => {
      if (prev.has(imageId)) return prev;
      const next = new Set(prev);
      next.add(imageId);
      return next;
    });
  };

  return (
    <div className="training-culprits-strip" data-testid="training-hot-culprits">
      <div className="training-culprits-header">
        <button
          type="button"
          className="training-panel-toggle training-culprits-toggle"
          data-testid="training-hot-culprits-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? (
            <ChevronDown className="w-3.5 h-3.5 text-fg-dim shrink-0" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-fg-dim shrink-0" />
          )}
          <AlertTriangle
            size={13}
            className={flaggedCount > 0 ? "text-bad shrink-0" : "text-warn shrink-0"}
            aria-hidden="true"
          />
          <span className="training-culprits-title">Hot Culprits</span>
          <span className={`badge ${flaggedCount > 0 ? "bad" : "warn"} mono training-tnum`}>
            {culprits.length > 8 ? `8 of ${culprits.length}` : culprits.length}
          </span>
          <span className="mono text-[11px] text-fg-mute training-tnum">
            peak cos {peakCosine.toFixed(2)}
          </span>
        </button>

        <span className="text-[11px] text-fg-dim">
          Click an image to inspect it
        </span>
      </div>

      {open && (
        <div className="training-culprits-list" data-testid="training-hot-culprits-list">
          {culprits.slice(0, 8).map((entry) => {
            const isDeleted = failedIds.has(entry.imageId);
            const stepsSummary =
              entry.steps.length <= 3
                ? entry.steps.map((s) => `@${s.toLocaleString()}`).join(", ")
                : `@${entry.steps[0].toLocaleString()}…@${entry.steps[entry.steps.length - 1].toLocaleString()}`;
            return (
              <button
                key={entry.imageId}
                type="button"
                className={`training-culprits-card${entry.flagged ? " is-flagged" : ""}`}
                onClick={() => onInspectCulprit(entry.imageId)}
                title={`Peak cos ${entry.maxCosine.toFixed(3)} at @${entry.worstStep.toLocaleString()} (${entry.worstRunName}) · ${entry.hitCount} ${entry.hitCount === 1 ? "hit" : "hits"} (${stepsSummary})`}
              >
                <div className="training-culprits-thumb">
                  {isDeleted ? (
                    <div
                      className="training-culprits-deleted"
                      data-testid="hot-culprit-deleted"
                    >
                      <ImageOff size={16} aria-hidden="true" />
                      <span>Deleted from dataset</span>
                    </div>
                  ) : (
                    <img
                      src={imagesApi.thumbnailUrl(entry.imageId)}
                      alt={`Training image culprit (cos ${entry.maxCosine.toFixed(2)})`}
                      loading="lazy"
                      onError={() => markFailed(entry.imageId)}
                    />
                  )}
                  <span
                    className={`on-media training-culprits-cos mono training-tnum${entry.flagged ? " is-flagged" : ""}`}
                  >
                    {entry.flagged && <AlertTriangle size={10} aria-hidden="true" />}
                    cos {entry.maxCosine.toFixed(2)}
                  </span>
                </div>
                <div className="training-culprits-meta">
                  <div className="training-culprits-meta-top mono training-tnum">
                    <span>
                      {entry.hitCount} {entry.hitCount === 1 ? "hit" : "hits"}
                    </span>
                    <span className="text-fg-dim">@{entry.worstStep.toLocaleString()}</span>
                  </div>
                  <div className="training-culprits-run truncate">{entry.worstRunName}</div>
                </div>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
