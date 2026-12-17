import type { ImageDetail } from "../../types";
import { formatTimeAgo } from "../../utils/duration";

/** The caption check's answer for one image (M12 5b-3), under the caption editor:
 *  "Caption check: no (−2.31) · <model> · 3 hours ago", and "stale" once the saved
 *  caption or the pixels changed since it was made. Nothing when the image has never been
 *  checked. See docs/dev/analyst/caption-check-panel.md § The panel. */
export default function CaptionCheckLine({ image }: { image: ImageDetail }) {
  if (!image.caption_match_verdict) return null;
  const no = image.caption_match_verdict === "no";
  const odds = image.caption_match_logodds;
  return (
    <div className="text-xs" data-testid="caption-check-line" style={{ color: "var(--fg-mute)", overflowWrap: "anywhere" }}
      title="Log-odds of yes against no: below zero the model leaned no. Run on the Captioning page's Check captions panel.">
      Caption check:{" "}
      <span style={{ color: no && !image.caption_match_stale ? "var(--warn)" : "var(--fg)", fontWeight: 500 }}>
        {image.caption_match_verdict}
      </span>
      {odds !== null && ` (${odds < 0 ? "−" : "+"}${Math.abs(odds).toFixed(2)})`}
      {image.caption_match_model && ` · ${image.caption_match_model}`}
      {image.caption_match_at && ` · ${formatTimeAgo(image.caption_match_at)}`}
      {image.caption_match_stale && (
        <span style={{ color: "var(--fg-dim)" }}> · stale (the caption or the pixels changed since)</span>
      )}
    </div>
  );
}
