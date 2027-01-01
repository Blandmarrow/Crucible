/** Compact 16×16 stroke icons for image quality flags (and `scores_stale`),
 *  shared by StatsPage's Quality flags panel and ImageCard's corner badge cluster. */
export default function QualityFlagIcon({ flag, size = 12 }: { flag: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6">
      {flag === "is_blurry" && (
        <><circle cx="8" cy="8" r="5.5" /><path d="M8 5v3.5" /></>
      )}
      {flag === "is_noisy" && (
        <path d="M3 8h1.5M5.5 5v1M8 4v1M10.5 5v1M12.5 8h-1.5M10.5 11v-1M8 12v-1M5.5 11v-1" />
      )}
      {flag === "is_uniform" && (
        <rect x="3" y="3" width="10" height="10" rx="1" />
      )}
      {flag === "has_watermark" && (
        <path d="M3 6h10M3 9h7" />
      )}
      {flag === "is_duplicate" && (
        <><rect x="2.5" y="2.5" width="9" height="9" rx="1" /><rect x="5.5" y="5.5" width="8" height="8" rx="1" /></>
      )}
      {flag === "is_nsfw" && (
        <path d="M2 2l12 12M6.5 6.5A3.5 3.5 0 0 0 4.5 9.5M9.5 9.5A3.5 3.5 0 0 0 11.5 6.5M3 4C1.5 5.5 1 7 1 8s.5 2.5 2 4M13 4c1.5 1.5 2 3 2 4s-.5 2.5-2 4" />
      )}
      {flag === "has_ai_artifacts" && (
        <>
          <circle cx="8" cy="8" r="5.5" />
          <path d="M5.5 7.5C5.5 6.4 6.4 5.5 7.5 5.5h1C9.6 5.5 10.5 6.4 10.5 7.5c0 .8-.5 1.5-1.2 1.8L9 9.5V11" />
          <circle cx="9" cy="12.5" r=".5" fill="currentColor" stroke="none" />
        </>
      )}
      {flag === "has_negations" && (
        <><path d="M3 4.5h10M3 8h6.5M3 11.5h4.5" /><path d="M10.5 10.5l3 3M13.5 10.5l-3 3" /></>
      )}
      {flag === "gate_rejected" && (
        <><circle cx="8" cy="8" r="5.5" /><path d="M4.5 11.5l7-7" /></>
      )}
      {flag === "scores_stale" && (
        <><circle cx="8" cy="8" r="5.5" /><path d="M8 4.8V8l2.2 1.6" /></>
      )}
    </svg>
  );
}
