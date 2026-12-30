import { memo, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { CheckSquare, Columns2, Cpu, ExternalLink, Square } from "lucide-react";
import toast from "react-hot-toast";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ImageListItem } from "../../types";
import { attributeKeys, attributesApi } from "../../api/attributes";
import { imagesApi } from "../../api/images";
import { captionsApi } from "../../api/captions";
import { useSelectionStore } from "../../store/selectionStore";
import ContextMenu, { type ContextMenuAction } from "../common/ContextMenu";
import LicenseBadge from "../common/LicenseBadge";
import { useLabels } from "../../hooks/useLabels";
import { useOpenBeside } from "../../hooks/useOpenBeside";
import { useUiPrefsStore } from "../../store/uiPrefsStore";
import GalleryCheckbox from "./GalleryCheckbox";
import { usePaneDatasetId } from "../../hooks/usePaneDatasetId";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useStyleDistribution } from "../../hooks/useStyleDistribution";
import { percentileOf, styleMatchTitle } from "../../utils/percentile";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";

/** Invisible padding around the checkbox that widens its click target. */
const CB_PAD = 4;

function scoreClass(score: number | null) {
  if (score === null) return "";
  if (score >= 6) return "good";
  if (score >= 4) return "warn";
  return "bad";
}

interface Props {
  image: ImageListItem;
  onShowGenMeta?: (image: ImageListItem) => void;
  onSelect?: (id: string, shiftKey: boolean, isCheckbox: boolean) => void;
  isDraggable?: boolean;
  isActiveDrag?: boolean;
  /** Whether the card participates in sort-reordering. When false it stays draggable
   *  (so it can be dropped on a subfolder row) but is not itself a drop target. */
  sortable?: boolean;
  /** Roving-tabindex props supplied by GalleryPage's grid keyboard navigation. */
  index?: number;
  isFocusedTile?: boolean;
  onTileFocus?: (index: number) => void;
  registerTileRef?: (id: string, el: HTMLDivElement | null) => void;
}

// Memoized, with a selector per card: a page holds 100 to 200 of these, and
// subscribing to the whole selection store re-rendered every one of them on
// each selection change (M9 stage 11). The boolean selector re-renders only the
// card whose own state flipped. Keep the props stable for the memo to hold:
// `useGalleryGridNav`'s `handleSelect` reads `images` through a ref for that reason.
function ImageCardInner({
  image, onShowGenMeta, onSelect, isDraggable, isActiveDrag,
  index, isFocusedTile, onTileFocus, registerTileRef,
}: Props) {
  const datasetId = usePaneDatasetId();
  const qc = useQueryClient();
  const { go } = usePaneNavigate();
  const openBeside = useOpenBeside();
  const selected = useSelectionStore((s) => s.selectedIds.has(image.id));
  const toggle = useSelectionStore((s) => s.toggle);
  const cbSize = useUiPrefsStore((s) => s.galleryCheckboxSize);
  const showCardAttrs = useUiPrefsStore((s) => s.galleryCardAttributes);
  const [captionDragOver, setCaptionDragOver] = useState(false);
  const [menuPos, setMenuPos] = useState<{ x: number; y: number } | null>(null);

  // Drag a .txt file onto a card to apply it as that image's caption.
  // Only intervenes when the drag carries a text file — image drops still bubble
  // up to the gallery grid's upload drop zone.
  const handleCaptionDragOver = (e: React.DragEvent) => {
    const items = e.dataTransfer.items;
    // `.txt` files often report an empty `type` (Windows / some browsers), so accept
    // both. Images always report a concrete `image/*` type and still pass through to
    // the grid uploader; the drop handler's `.endsWith(".txt")` guard is the real filter.
    const hasTxt = items && Array.from(items).some((it) => it.kind === "file" && (it.type === "text/plain" || it.type === ""));
    if (!hasTxt) return;
    e.preventDefault();
    e.stopPropagation();
    if (!captionDragOver) setCaptionDragOver(true);
  };
  const handleCaptionDragLeave = (e: React.DragEvent) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setCaptionDragOver(false);
  };
  const handleCaptionDrop = (e: React.DragEvent) => {
    const files = Array.from(e.dataTransfer.files || []);
    const txt = files.find((f) => f.name.toLowerCase().endsWith(".txt"));
    if (!txt) return; // not a caption drop — let it bubble to the image uploader
    e.preventDefault();
    e.stopPropagation();
    setCaptionDragOver(false);
    txt.text()
      .then((text) => captionsApi.update(image.id, { caption_text: text.trim() }))
      .then(() => {
        toast.success("Caption applied");
        // Invalidate every cache the caption feeds, so the detail view (and stats) don't
        // show a stale caption. Mirrors ImageDetailPage's own save-caption invalidations.
        qc.invalidateQueries({ queryKey: ["images", datasetId] });
        qc.invalidateQueries({ queryKey: ["caption", image.id] });
        qc.invalidateQueries({ queryKey: ["image", image.id] });
        qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
        qc.invalidateQueries({ queryKey: ["dataset-stats", datasetId] });
        qc.invalidateQueries({ queryKey: ["tag-stats", datasetId] });
        qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
        qc.invalidateQueries({ queryKey: ["tag-cooccurrence", datasetId] });
      })
      .catch(() => toast.error("Failed to apply caption"));
  };
  const isDuplicate = image.quality_flags?.is_duplicate as boolean | undefined;
  const isBlurry = image.quality_flags?.is_blurry as boolean | undefined;
  const hasWatermark = image.quality_flags?.has_watermark as boolean | undefined;
  const isUniform = image.quality_flags?.is_uniform as boolean | undefined;
  const isNsfw = image.quality_flags?.is_nsfw as boolean | undefined;
  const hasAiArtifacts = image.quality_flags?.has_ai_artifacts as boolean | undefined;
  const gateRejected = image.quality_flags?.gate_rejected as boolean | undefined;
  // Off by default (Settings → Gallery): most datasets are single-source, where
  // a badge on every card is noise. `license` here is already the effective value;
  // an empty one renders the muted "No license" badge, which is the whole point of
  // switching the preference on. Read from the store, not localStorage, so toggling
  // it in a Settings pane updates a gallery pane that is already mounted.
  const showLicense = useUiPrefsStore((s) => s.galleryLicenseBadge);

  // The vocabulary is global and fetched once, so resolving ids to colours here
  // costs nothing per card. An id with no row (a label deleted between this
  // page's fetch and the vocabulary's) is dropped rather than rendered grey.
  const { byId: labelsById } = useLabels();
  const labelDots = (image.label_ids ?? [])
    .map((id) => labelsById.get(id))
    .filter((l) => l !== undefined);
  const sc = image.aesthetic_score ?? null;
  const cls = scoreClass(sc);

  // Style-match meter. On by default, and the pref gates the *request* as well as
  // the render — TanStack dedupes the per-card call down to one per dataset.
  const showStyleMeter = useUiPrefsStore((s) => s.galleryStyleMeter);
  const styleDist = useStyleDistribution(datasetId, showStyleMeter);
  const stylePct = showStyleMeter ? percentileOf(image.style_similarity_score, styleDist?.quantiles) : null;

  // Compact 1-line attribute summary (hidden on 0-axis datasets or when toggled off in Settings).
  // Shares `attributeKeys.axes(datasetId)` with `GalleryPage` so TanStack dedupes it to 0 extra requests.
  const hasAttrSummary = showCardAttrs && !!image.attr_summary && Object.keys(image.attr_summary).length > 0;
  const { data: axesData } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId!),
    enabled: !!datasetId && hasAttrSummary,
    staleTime: 30_000,
  });

  const attrTags = useMemo(() => {
    if (!hasAttrSummary || !image.attr_summary) return null;
    const summary = image.attr_summary;
    const orderedAxes = axesData?.axes ?? [];
    const seenAxes = new Set<string>();
    const flatTags: { key: string; label: string }[] = [];
    const titleParts: string[] = [];

    for (const axis of orderedAxes) {
      const vals = summary[axis.key];
      if (!vals || vals.length === 0) continue;
      seenAxes.add(axis.key);
      const labels = vals.map((vk) => axis.allowed_values.find((v) => v.key === vk)?.label || vk);
      titleParts.push(`${axis.display_name}: ${labels.join(", ")}`);
      for (let i = 0; i < vals.length; i++) {
        flatTags.push({ key: `${axis.key}:${vals[i]}`, label: labels[i] });
      }
    }
    for (const [axisKey, vals] of Object.entries(summary)) {
      if (seenAxes.has(axisKey) || !vals || vals.length === 0) continue;
      titleParts.push(`${axisKey}: ${vals.join(", ")}`);
      for (const vk of vals) {
        flatTags.push({ key: `${axisKey}:${vk}`, label: vk });
      }
    }
    if (flatTags.length === 0) return null;
    return {
      visible: flatTags.slice(0, 3),
      overflow: Math.max(0, flatTags.length - 3),
      title: titleParts.join(" · "),
    };
  }, [hasAttrSummary, image.attr_summary, axesData]);

  const cardMenuActions: ContextMenuAction[] = menuPos
    ? [
        {
          label: "Open",
          icon: <ExternalLink size={13} />,
          onClick: () =>
            go(`/datasets/${datasetId}/image/${image.id}`, {
              page: "image-detail",
              datasetId,
              imageId: image.id,
            }),
        },
        {
          label: "Open beside",
          icon: <Columns2 size={13} />,
          onClick: () =>
            openBeside(
              `/datasets/${datasetId}/image/${image.id}`,
              { page: "image-detail", datasetId, imageId: image.id },
              { split: true },
            ),
        },
        {
          label: selected ? "Deselect" : "Select",
          icon: selected ? <Square size={13} /> : <CheckSquare size={13} />,
          onClick: () => {
            if (onSelect) onSelect(image.id, false, true);
            else toggle(image.id, datasetId ?? "");
          },
        },
      ]
    : [];

  return (
    <>
    <div
      ref={registerTileRef ? (el) => registerTileRef(image.id, el) : undefined}
      data-testid="gallery-tile"
      // Selection is otherwise only a border and a glow, which no e2e assertion
      // can read — and the thing worth asserting is that a page's selection
      // survives paging away and back.
      data-selected={selected ? "true" : "false"}
      // `role="group"` (not "button"): tiles with generation metadata nest a real
      // `<button>` inside, and ARIA button roles hide descendants from screen readers.
      role="group"
      tabIndex={isFocusedTile === undefined ? undefined : (isFocusedTile ? 0 : -1)}
      aria-label={image.filename}
      onFocus={onTileFocus && index !== undefined ? () => onTileFocus(index) : undefined}
      style={{
        border: captionDragOver ? "1px solid var(--accent)" : selected ? "1px solid var(--accent)" : "1px solid var(--line)",
        boxShadow: selected ? "0 0 0 1px var(--accent), 0 0 24px -8px var(--accent-glow)" : "none",
        borderRadius: "var(--r-lg)",
        overflow: "hidden",
        background: "var(--surface-1)",
        cursor: isActiveDrag ? "grabbing" : isDraggable ? "grab" : "pointer",
        transition: "border-color .12s",
        position: "relative",
      }}
      onDragOver={handleCaptionDragOver}
      onDragLeave={handleCaptionDragLeave}
      onDrop={handleCaptionDrop}
      onContextMenu={(e) => {
        e.preventDefault();
        e.stopPropagation();
        setMenuPos({ x: e.clientX, y: e.clientY });
      }}
      onClick={(e) => {
        if (e.shiftKey && onSelect) { onSelect(image.id, true, false); }
        else if (e.altKey) {
          openBeside(
            `/datasets/${datasetId}/image/${image.id}`,
            { page: "image-detail", datasetId, imageId: image.id },
            { split: true },
          );
        }
        else { go(`/datasets/${datasetId}/image/${image.id}`, { page: "image-detail", datasetId, imageId: image.id }); }
      }}
      onMouseDown={(e) => { if (e.shiftKey) e.preventDefault(); }}
      onMouseEnter={(e) => { if (!selected) (e.currentTarget as HTMLElement).style.borderColor = "var(--line-2)"; }}
      onMouseLeave={(e) => { if (!selected) (e.currentTarget as HTMLElement).style.borderColor = "var(--line)"; }}
    >
      {/* Thumbnail */}
      <div style={{ aspectRatio: "1/1", background: "var(--surface-2)", position: "relative", overflow: "hidden" }}>
        {captionDragOver && (
          <div style={{
            position: "absolute", inset: 0, zIndex: 4, pointerEvents: "none",
            background: "rgba(7,9,11,.6)", display: "grid", placeContent: "center",
            border: "2px dashed var(--accent)", borderRadius: "var(--r-lg)",
            color: "var(--accent)", fontSize: 11.5, fontWeight: 600, textAlign: "center", padding: 8,
          }}>
            Drop .txt to set caption
          </div>
        )}
        <img
          src={imagesApi.thumbnailUrlVersioned(image.id, image.updated_at)}
          alt={image.filename}
          style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
          loading="lazy"
        />

        {/* Checkbox — size is user-configurable (Settings → Gallery). The 4px pad
            extends the click target past the visual box; the matching negative
            offset keeps the box itself pinned at the card's 8px corner inset.
            Non-tabbable so the roving-tabindex grid stays one Tab stop (Space on
            the focused tile toggles selection directly). */}
        <div
          data-testid={`select-${image.filename}`}
          tabIndex={-1}
          aria-hidden="true"
          style={{ position: "absolute", top: 8 - CB_PAD, left: 8 - CB_PAD, padding: CB_PAD, zIndex: 3 }}
          onClick={(e) => { e.stopPropagation(); onSelect ? onSelect(image.id, e.shiftKey, true) : toggle(image.id, datasetId ?? ""); }}
        >
          <GalleryCheckbox size={cbSize} selected={selected} />
        </div>

        {/* Quality flags. `scores_stale` is not a quality_flags key — it sits
            beside them because it qualifies every one of them, and it must be in
            this condition or a card whose only marker is the stale bit renders
            an empty cluster. */}
        {(isDuplicate || isBlurry || hasWatermark || isUniform || isNsfw || hasAiArtifacts || gateRejected || image.scores_stale) && (
          <div className="on-media" style={{ position: "absolute", top: 8, right: 8, zIndex: 3, display: "flex", gap: 4 }}>
            {isNsfw && (
              <span title="NSFW" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--bad)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M2 2l12 12M6.5 6.5A3.5 3.5 0 0 0 4.5 9.5M9.5 9.5A3.5 3.5 0 0 0 11.5 6.5M3 4C1.5 5.5 1 7 1 8s.5 2.5 2 4M13 4c1.5 1.5 2 3 2 4s-.5 2.5-2 4"/></svg>
              </span>
            )}
            {gateRejected && (
              <span title="Rejected by a run's gate" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--bad)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><circle cx="8" cy="8" r="5.5"/><path d="M4.5 11.5l7-7"/></svg>
              </span>
            )}
            {hasAiArtifacts && (
              <span title="AI artifacts" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--warn)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><circle cx="8" cy="8" r="5.5"/><path d="M5.5 7.5C5.5 6.4 6.4 5.5 7.5 5.5h1C9.6 5.5 10.5 6.4 10.5 7.5c0 .8-.5 1.5-1.2 1.8L9 9.5V11"/><circle cx="9" cy="12.5" r=".5" fill="currentColor" stroke="none"/></svg>
              </span>
            )}
            {isDuplicate && (
              <span title="Duplicate" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--info)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><rect x="2.5" y="2.5" width="9" height="9" rx="1"/><rect x="5.5" y="5.5" width="8" height="8" rx="1"/></svg>
              </span>
            )}
            {isBlurry && (
              <span title="Blurry" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--warn)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.5"/></svg>
              </span>
            )}
            {hasWatermark && (
              <span title="Watermark" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--info)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M3 6h10M3 9h7"/></svg>
              </span>
            )}
            {isUniform && (
              <span title="Near-uniform" style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--warn)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><rect x="3" y="3" width="10" height="10"/></svg>
              </span>
            )}
            {image.scores_stale && (
              <span title="Scores are stale — this image was edited in place after it was scored. Re-run quality scoring to refresh them." style={{ width: 18, height: 18, borderRadius: 4, background: "rgba(7,9,11,.7)", backdropFilter: "blur(4px)", display: "grid", placeContent: "center", border: "1px solid var(--line-2)", color: "var(--warn)" }}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><circle cx="8" cy="8" r="5.5"/><path d="M8 4.8V8l2.2 1.6"/></svg>
              </span>
            )}
          </div>
        )}

        {/* Stale-attributes indicator (bottom-left, clears the 4px style meter). */}
        {image.attr_stale && (
          <div
            className="on-media"
            data-testid="card-attr-stale-dot"
            title="Stale attributes — pixels or rubric changed"
            style={{ position: "absolute", bottom: 8, left: 8, zIndex: 3 }}
          >
            <span style={{
              display: "inline-flex", alignItems: "center", gap: 4,
              padding: "2px 6px", borderRadius: 4,
              fontSize: 10, fontWeight: 600, lineHeight: 1.2,
              background: "rgba(7,9,11,.75)", backdropFilter: "blur(4px)",
              border: "1px solid rgba(210,154,58,.45)",
              color: "var(--warn)",
            }}>
              <span aria-hidden="true" style={{ width: 5, height: 5, borderRadius: "50%", background: "var(--warn)", flexShrink: 0 }} />
              Stale
            </span>
          </div>
        )}

        {/* Aesthetic score badge */}
        <div className="on-media" style={{ position: "absolute", bottom: 8, right: 8, zIndex: 3 }}>
          <span style={{
            padding: "2px 7px", borderRadius: 4,
            font: '600 11px "Geist Mono", monospace',
            background: "rgba(7,9,11,.75)", backdropFilter: "blur(4px)",
            border: `1px solid ${cls === "good" ? "rgba(16,185,129,.4)" : cls === "warn" ? "rgba(210,154,58,.4)" : cls === "bad" ? "rgba(214,98,74,.4)" : "var(--line-2)"}`,
            color: cls === "good" ? "var(--good)" : cls === "warn" ? "var(--warn)" : cls === "bad" ? "var(--bad)" : "var(--fg-dim)",
          }}>
            {sc !== null ? sc.toFixed(1) : "—"}
          </span>
        </div>

        {/* Style-match meter — a 4px strip along the bottom edge of the thumbnail.
            Length is the image's percentile within this dataset's own style scores;
            the fill is a single `--accent` and never bands by colour, because a low
            style match means *different*, not *defective*, and the card already
            spends red/amber on NSFW, blurry, near-uniform and aesthetic.

            z-index 2 sits under the flag cluster, checkbox and aesthetic badge (all
            z 3, all inset 8px so the strip clears them anyway) and under the
            caption-drop overlay at z 4, which must cover everything. No
            `pointerEvents: "none"` — that would kill the `title`, which carries the
            mode, the reference count and the mixed-scope caveat.

            Null percentile renders *nothing*: an unscored image, an unloaded
            payload and an all-identical distribution are all "not measured", and a
            zero-length bar would read as "0th percentile" instead. */}
        {stylePct !== null && (
          <div
            data-testid="style-meter"
            data-style-percentile={String(Math.round(stylePct))}
            title={styleMatchTitle({ percentile: stylePct, score: image.style_similarity_score, distribution: styleDist, stale: image.scores_stale })}
            className="on-media"
            style={{ position: "absolute", left: 0, right: 0, bottom: 0, height: 4, zIndex: 2, background: "rgba(7,9,11,.55)" }}
          >
            <div style={{
              height: "100%",
              // Never zero: a bottom-percentile image still shows a sliver, so
              // "worst match in the dataset" is distinguishable from "switched off".
              width: `${Math.max(2, stylePct)}%`,
              background: image.scores_stale ? "var(--fg-mute)" : "var(--accent)",
              opacity: image.scores_stale ? 0.5 : 1,
              transition: "width .2s",
            }} />
          </div>
        )}
      </div>

      {/* Footer */}
      <div style={{ padding: "8px 10px", display: "flex", flexDirection: "column", gap: 2 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          <div style={{ fontSize: 11.5, color: "var(--fg)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", flex: 1 }} title={image.filename}>
            {image.filename}
          </div>
          {/* Bounded: an `other:<free text>` license is arbitrarily long and was
              pushing the filename out of the card. The title carries the full text. */}
          {showLicense && (
            <LicenseBadge value={image.license} className="shrink-0 max-w-[45%] truncate" />
          )}
          {/* Label dots. Hidden entirely when the vocabulary is empty, so a card
              gains no dead space for a feature nobody has set up. Names live in
              the title — a dot is a glance, not a legend. */}
          {labelDots.length > 0 && (
            <span
              style={{ display: "inline-flex", gap: 3, flexShrink: 0 }}
              title={labelDots.map((l) => l.name).join(", ")}
              aria-label={`Labels: ${labelDots.map((l) => l.name).join(", ")}`}
            >
              {labelDots.map((l) => (
                <span
                  key={l.id}
                  style={{ width: 7, height: 7, borderRadius: "50%", background: l.color }}
                />
              ))}
            </span>
          )}
          {image.has_generation_metadata && onShowGenMeta && (
            <button
              type="button"
              className="icon-btn"
              title="View generation info"
              aria-label="View generation info"
              // Only the active roving-tabindex tile keeps its metadata button in
              // Tab order; otherwise Tab hops across every tile's metadata icon.
              tabIndex={isFocusedTile === false ? -1 : undefined}
              style={{ width: 18, height: 18, flexShrink: 0, color: "var(--accent-text)" }}
              onClick={(e) => { e.stopPropagation(); onShowGenMeta(image); }}
            >
              <Cpu size={11} />
            </button>
          )}
        </div>
        {image.width && image.height && (
          <div style={{ fontSize: 10.5, color: "var(--fg-dim)", fontFamily: "Geist Mono, monospace" }}>{image.width}×{image.height}</div>
        )}
        {attrTags && (
          <div className="attr-tag-row" data-testid="card-attr-tags" title={attrTags.title}>
            {attrTags.visible.map((t) => (
              <span key={t.key} className="attr-tag">{t.label}</span>
            ))}
            {attrTags.overflow > 0 && (
              <span className="attr-tag-more">+{attrTags.overflow}</span>
            )}
          </div>
        )}
        {image.caption_text ? (
          <div style={{ fontSize: 11, color: "var(--fg-mute)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", paddingTop: 4, borderTop: "1px dashed var(--line)", marginTop: 4 }}>
            {image.caption_text}
          </div>
        ) : (
          <div style={{ fontSize: 11, color: "var(--fg-soft)", paddingTop: 4, borderTop: "1px dashed var(--line)", marginTop: 4 }}>No caption</div>
        )}
      </div>
    </div>
    {menuPos && createPortal(
      <ContextMenu
        x={menuPos.x}
        y={menuPos.y}
        actions={cardMenuActions}
        onClose={() => setMenuPos(null)}
      />,
      document.body,
    )}
    </>
  );
}

const ImageCard = memo(ImageCardInner);
export default ImageCard;

export const SortableImageCard = memo(function SortableImageCard({
  image, onShowGenMeta, onSelect, sortable = true,
  index, isFocusedTile, onTileFocus, registerTileRef,
}: Props) {
  // Outside custom-order mode the card must still be draggable (to drop onto a subfolder
  // row) but must not be a drop target itself, so `over.id` can only ever be a subfolder.
  const { listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: image.id,
    disabled: { draggable: false, droppable: !sortable },
  });
  // GalleryPage uses PointerSensor only (no KeyboardSensor), so omit @dnd-kit's
  // `attributes` (which would add tabIndex/role/aria-roledescription on a generic wrapper).
  return (
    <div
      ref={setNodeRef}
      {...listeners}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        opacity: isDragging ? 0.45 : 1,
        touchAction: "none",
      }}
    >
      <ImageCard
        image={image}
        onShowGenMeta={onShowGenMeta}
        onSelect={onSelect}
        isDraggable
        isActiveDrag={isDragging}
        index={index}
        isFocusedTile={isFocusedTile}
        onTileFocus={onTileFocus}
        registerTileRef={registerTileRef}
      />
    </div>
  );
});
