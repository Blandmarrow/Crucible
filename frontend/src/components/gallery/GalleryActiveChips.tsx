import { MessageSquarePlus, Undo2 } from "lucide-react";
import type { AttributeAxis } from "../../api/attributes";
import type { ImageSetInfo } from "../../api/chats";
import type { ContentGroup, ContentTypical } from "../../api/contentGroups";
import type { FilterSpec } from "../../api/health";
import { FILTER_KEYS, type FilterKey } from "../../constants/galleryOptions";
import { useOpenChatBeside } from "../../hooks/useOpenChatBeside";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useChatStore } from "../../store/chatStore";
import { buildAnalystFilterLabel, formatAttrClauseChip, type GalleryFilterDef } from "../../utils/galleryFilterSummary";
import type { GalleryViewState } from "../../utils/galleryState";
import { FilterChip } from "./FilterControls";
import SetScopePill, { type SetPart } from "./SetScopePill";

export interface GalleryActiveChipsProps {
  datasetId: string | undefined;
  viewState: GalleryViewState;
  filterDefs: Record<FilterKey, GalleryFilterDef>;
  activeGalleryFilterSpec: FilterSpec;
  onClearChip: (key: FilterKey, index: number) => void;
  datasetAxes: AttributeAxis[];
  staleImageCount: number;
  onRemoveAttrClause: (index: number) => void;
  onToggleAttrStale: () => void;
  activeContentGroup: ContentGroup | undefined;
  onContentTypicalChange: (typical: "" | ContentTypical) => void;
  activeImageSetId: string | undefined;
  activeImageSetPart: SetPart | undefined;
  imageSetInfo: ImageSetInfo | undefined;
  hasExtraNonSetKeys: boolean;
  resolvedImageSetLabel: string | undefined;
  previousFiltersTooltip: string;
  saveLabelPending: boolean;
  onSwitchSetPart: (part: SetPart) => void;
  onSaveSetAsLabel: (name: string) => Promise<void>;
  onRestorePreviousFilters: () => void;
  onDismissPreviousFilters: () => void;
  onClearLinkFilter: () => void;
  canClearFilters: boolean;
  onClearAllFilters: () => void;
}

export default function GalleryActiveChips(props: GalleryActiveChipsProps) {
  const { go: paneGo } = usePaneNavigate();
  const openChatBeside = useOpenChatBeside();
  const attachFilterToChat = useChatStore((s) => s.attachFilter);
  const { datasetId, viewState, filterDefs, activeGalleryFilterSpec, datasetAxes, imageSetInfo, activeImageSetId, activeImageSetPart } = props;
  const { pins, attrClauses, attrStale, contentGroupId, contentTypical, linkFilter, previousFilters } = viewState;
  const hasPreviousFilters = previousFilters !== null;
  const hasActiveFilterForAnalyst = Object.keys(activeGalleryFilterSpec).length > 0;
  const isOnRow = (k: FilterKey) => pins.includes(k) && filterDefs[k].available;

  return (
    <>
      {/* Every engaged filter that is not on the row, one removable chip each. */}
      {FILTER_KEYS.filter((k) => filterDefs[k].active && !isOnRow(k)).flatMap((k) =>
        filterDefs[k].chips.map((c, i) => (
          <FilterChip
            key={`${k}-${i}`}
            label={c.label}
            prefix={k === "content" ? "CLIP est." : undefined}
            dashed={k === "content"}
            title={c.title}
            onRemove={() => props.onClearChip(k, i)}
          />
        )),
      )}

      {/* Removable active attribute filter chips (hidden on 0-axis datasets). */}
      {datasetAxes.length > 0 && attrClauses.map((clause, i) => (
        <FilterChip
          key={`attr-${clause.axis}-${i}`}
          testId={`attr-filter-chip-${clause.axis}`}
          label={formatAttrClauseChip(clause, datasetAxes)}
          onRemove={() => props.onRemoveAttrClause(i)}
        />
      ))}

      {/* Conditional amber Stale (N) toggle chip (hidden when 0 axes, or when 0 stale images and the stale filter is off). */}
      {datasetAxes.length > 0 && (props.staleImageCount > 0 || attrStale === true) && (
        <button
          type="button"
          className="chip"
          data-testid="gallery-attr-stale-chip"
          aria-pressed={attrStale === true}
          title={
            attrStale === true
              ? "Showing only images with stale attributes — click to show all"
              : "Show only images whose attributes are stale (pixels or rubric changed)"
          }
          onClick={props.onToggleAttrStale}
          style={
            attrStale === true
              ? {
                  borderColor: "var(--warn)",
                  background: "var(--warn-bg)",
                  color: "var(--warn)",
                  padding: "2px 10px",
                }
              : { padding: "2px 10px" }
          }
        >
          <span
            aria-hidden="true"
            style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--warn)", flexShrink: 0 }}
          />
          Stale ({props.staleImageCount.toLocaleString()})
        </button>
      )}

      {/* Inline Typical selector when Content group is active as an unpinned chip, so
          one-click quarter narrowing works without pinning the full control to the row. */}
      {contentGroupId && !isOnRow("content") && (
        <select
          className="select clip-est-dashed"
          data-testid="content-typical"
          aria-label="Typical"
          value={contentTypical || "all"}
          onChange={(e) => {
            const v = e.target.value;
            props.onContentTypicalChange(v === "all" ? "" : (v as ContentTypical));
          }}
          style={{ width: "auto" }}
        >
          <option value="all">All of the group</option>
          <option value="most">{props.activeContentGroup?.kind === "other" ? "Clearest 25%" : "Most typical 25%"}</option>
          <option value="least">{props.activeContentGroup?.kind === "other" ? "Borderline 25%" : "Least typical 25%"}</option>
        </select>
      )}

      {/* A deep link's filter that no toolbar control can show (utils/filterLink.ts). */}
      {linkFilter && (() => {
        const isImageSet = !!linkFilter.spec.image_set;
        const setGone = isImageSet && imageSetInfo?.exists === false;
        const chipLabel = setGone
          ? "Fixed set · gone (matches nothing)"
          : props.resolvedImageSetLabel ?? linkFilter.label;
        const chipTitle = setGone
          ? "This fixed image set was deleted (for example, when its chat was deleted) and matches nothing. Remove it to see the rest."
          : isImageSet
            ? props.hasExtraNonSetKeys
              ? "Live filter over a fixed image set (the set stays fixed; extra conditions update live). Normal gallery filters narrow it further; remove it to see the rest."
              : "Fixed image set (does not update when images change). Normal gallery filters narrow it further; remove it to see the rest."
            : "Opened from a link; remove it to see the rest";
        if (isImageSet && activeImageSetId) {
          return (
            <SetScopePill
              label={chipLabel}
              title={chipTitle}
              gone={setGone}
              imageSetInfo={imageSetInfo}
              activePart={activeImageSetPart}
              hasPreviousFilters={hasPreviousFilters}
              previousFiltersTooltip={props.previousFiltersTooltip}
              saveLabelPending={props.saveLabelPending}
              onSwitchPart={props.onSwitchSetPart}
              onExportSet={() => {
                if (!datasetId) return;
                const qs = new URLSearchParams({
                  image_set: activeImageSetId,
                  ...(activeImageSetPart ? { image_set_part: activeImageSetPart } : {}),
                }).toString();
                paneGo(`/datasets/${datasetId}/export?${qs}`, {
                  page: "export",
                  datasetId,
                  exportSetId: activeImageSetId,
                  ...(activeImageSetPart ? { exportSetPart: activeImageSetPart } : {}),
                });
              }}
              onSaveAsLabel={props.onSaveSetAsLabel}
              onRestorePreviousFilters={props.onRestorePreviousFilters}
              onExitSet={props.onClearLinkFilter}
            />
          );
        }
        return (
          <span
            className="badge info"
            data-testid="link-filter"
            title={chipTitle}
          >
            {chipLabel}
            <button
              type="button"
              className="icon-btn"
              aria-label={`Remove filter: ${chipLabel}`}
              onClick={props.onClearLinkFilter}
              style={{ marginLeft: 4, width: 16, height: 16, fontSize: 13 }}
            >×</button>
          </span>
        );
      })()}

      {hasPreviousFilters && (!activeImageSetId || imageSetInfo?.exists === false) && (
        <span style={{ display: "inline-flex", alignItems: "center", gap: 2 }}>
          <button
            type="button"
            className="btn sm"
            data-testid="restore-previous-filters"
            title={props.previousFiltersTooltip}
            onClick={props.onRestorePreviousFilters}
            style={{ whiteSpace: "nowrap" }}
          >
            <Undo2 size={12} /> Back to my filters
          </button>
          <button
            type="button"
            className="icon-btn"
            data-testid="dismiss-previous-filters"
            aria-label="Dismiss saved filters"
            title="Discard saved pre-link filters"
            onClick={props.onDismissPreviousFilters}
            style={{ width: 20, height: 20, fontSize: 13 }}
          >×</button>
        </span>
      )}

      {props.canClearFilters && (
        <button
          className="btn ghost sm"
          aria-label="Clear all filters"
          title="Clear every filter except search, sort and captions"
          onClick={props.onClearAllFilters}
          style={{ whiteSpace: "nowrap" }}
        >
          Clear all
        </button>
      )}

      {hasActiveFilterForAnalyst && datasetId && (
        <button
          className="btn ghost sm"
          data-testid="ask-analyst-filter"
          title="Attach the current gallery filter to the analyst chat"
          onClick={() => {
            const label = buildAnalystFilterLabel({
              ...viewState,
              filterDefs,
              activeContentGroup: props.activeContentGroup,
              resolvedImageSetLabel: props.resolvedImageSetLabel,
            });
            attachFilterToChat(datasetId, activeGalleryFilterSpec, label);
            openChatBeside(datasetId);
          }}
          style={{ whiteSpace: "nowrap" }}
        >
          <MessageSquarePlus size={13} /> Ask the analyst
        </button>
      )}
    </>
  );
}
