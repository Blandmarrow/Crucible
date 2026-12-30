import { useMemo, useState, type ReactNode } from "react";
import type { AttrFilterClause, AttributeAxis } from "../../api/attributes";
import type { ContentGroup, ContentSort, ContentTypical } from "../../api/contentGroups";
import type { Label } from "../../api/labels";
import {
  FILTER_KEYS, FILTER_TITLES, SCORE_FIELDS, SORT_OPTIONS,
  type FilterKey, type QualityFilter, type ScoreFilter,
} from "../../constants/galleryOptions";
import type { GalleryFilterDef } from "../../utils/galleryFilterSummary";
import type { GalleryViewState } from "../../utils/galleryState";
import AttributesFilterPopover from "./AttributesFilterPopover";
import {
  ContentGroupControl, FramesControl, LabelsControl, LicenseControl,
  ObjectsControl, QualityControl, ScoreAddForm, ScoreChips,
} from "./FilterControls";
import FiltersPanel, { type FilterSection } from "./FiltersPanel";

export interface GalleryFilterBarProps {
  viewState: GalleryViewState;
  searchInput: string;
  onSearchInputChange: (value: string) => void;
  onClearSearch: () => void;
  detectionLabelInput: string;
  onDetectionLabelInputChange: (value: string) => void;
  contentGroups: ContentGroup[];
  activeContentGroup: ContentGroup | undefined;
  onSelectSortIdx: (idx: number) => void;
  onSelectContentSort: (sort: ContentSort) => void;
  onCaptionedFilterChange: (value: boolean | undefined) => void;
  filterDefs: Record<FilterKey, GalleryFilterDef>;
  activeFilterCount: number;
  canClearFilters: boolean;
  onTogglePin: (key: FilterKey) => void;
  onClearAllFilters: () => void;
  onResetFilters: () => void;
  onQualityChange: (value: QualityFilter) => void;
  licenseFilterOptions: string[];
  onLicenseChange: (value: string) => void;
  videos: { id: string; filename: string }[];
  onFrameVideoChange: (value: string | undefined) => void;
  onClearChip: (key: FilterKey, index: number) => void;
  allLabels: Label[];
  labelsById: Map<string, Label>;
  labelCounts: Record<string, number> | undefined;
  onToggleLabel: (id: string) => void;
  onSetLabelMatch: (match: "any" | "all") => void;
  onToggleLabelMissing: () => void;
  onAddScoreFilter: (filter: ScoreFilter) => void;
  onContentGroupChange: (id: string) => void;
  onContentTypicalChange: (typical: "" | ContentTypical) => void;
  onOpenContentModal: () => void;
  datasetAxes: AttributeAxis[];
  onAttrChange: (clauses: AttrFilterClause[], stale: boolean | null) => void;
  children?: ReactNode;
}

export default function GalleryFilterBar(props: GalleryFilterBarProps) {
  const { viewState, labelsById, filterDefs } = props;
  const {
    sortIdx, contentGroupId, contentTypical, contentSort, captionedFilter, pins,
    qualityFilter, licenseFilter, frameVideoId, labelFilter, labelMatch, labelMissing,
    scoreFilters, attrClauses, attrStale,
  } = viewState;
  const [showAddScore, setShowAddScore] = useState(false);
  const [draftField, setDraftField] = useState(SCORE_FIELDS[0].value);
  const [draftMin, setDraftMin] = useState("");
  const [draftMax, setDraftMax] = useState("");

  const applyScoreFilter = () => {
    if (!draftMin && !draftMax) return;
    props.onAddScoreFilter({ field: draftField, min: draftMin, max: draftMax });
    setDraftMin("");
    setDraftMax("");
    setShowAddScore(false);
  };
  const cancelScoreDraft = () => { setShowAddScore(false); setDraftMin(""); setDraftMax(""); };

  // What the collapsed picker reads. The whole point of the dropdown is that an
  // engaged label filter is no longer visible as a lit chip, so the trigger has
  // to say what it is narrowing to.
  const labelFilterSummary = useMemo(() => {
    if (labelMissing) return <span>Unlabeled</span>;
    if (labelFilter.length === 0) return <span style={{ color: "var(--fg-mute)" }}>Label</span>;
    const first = labelsById.get(labelFilter[0]);
    return (
      <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
        {first && <span aria-hidden style={{ width: 7, height: 7, borderRadius: "50%", background: first.color }} />}
        {first?.name ?? "Label"}
        {labelFilter.length > 1 && (
          <span style={{ color: "var(--fg-mute)", fontSize: 11 }}>
            +{labelFilter.length - 1}{labelMatch === "all" ? " ·All" : ""}
          </span>
        )}
      </span>
    );
  }, [labelFilter, labelMatch, labelMissing, labelsById]);

  const isOnRow = (k: FilterKey) => pins.includes(k) && filterDefs[k].available;

  /** The real control for `k`, drawn on the row when pinned and in the panel when not. */
  const renderFilterControl = (k: FilterKey, where: "row" | "panel"): ReactNode => {
    const fill = where === "panel";
    switch (k) {
      case "quality":
        return <QualityControl fill={fill} value={qualityFilter} onChange={props.onQualityChange} />;
      case "license":
        return (
          <LicenseControl
            fill={fill}
            value={licenseFilter}
            customOptions={props.licenseFilterOptions}
            onChange={props.onLicenseChange}
          />
        );
      case "frames":
        return (
          <FramesControl
            fill={fill}
            videos={props.videos}
            value={frameVideoId}
            onChange={props.onFrameVideoChange}
          />
        );
      case "objects":
        return (
          <ObjectsControl
            fill={fill}
            value={props.detectionLabelInput}
            onChange={props.onDetectionLabelInputChange}
            onClear={() => props.onClearChip("objects", 0)}
          />
        );
      case "labels":
        return (
          <LabelsControl
            variant={where}
            labels={props.allLabels}
            counts={props.labelCounts}
            selected={labelFilter}
            match={labelMatch}
            missing={labelMissing}
            summary={labelFilterSummary}
            onToggle={props.onToggleLabel}
            onSetMatch={props.onSetLabelMatch}
            onToggleMissing={props.onToggleLabelMissing}
          />
        );
      case "scores": {
        const form = (
          <ScoreAddForm
            open={showAddScore} field={draftField} min={draftMin} max={draftMax}
            onOpen={() => setShowAddScore(true)} onCancel={cancelScoreDraft}
            onField={setDraftField} onMin={setDraftMin} onMax={setDraftMax} onApply={applyScoreFilter}
          />
        );
        // Pinned, the score chips and the form sit together as they always have. In the
        // panel only the form does: the chips stay on the row either way.
        if (where === "panel") return form;
        return (
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <ScoreChips filters={scoreFilters} onRemove={(i) => props.onClearChip("scores", i)} />
            {form}
          </div>
        );
      }
      case "content":
        return (
          <ContentGroupControl
            variant={where}
            groups={props.contentGroups}
            groupId={contentGroupId}
            typical={contentTypical}
            onChangeGroup={props.onContentGroupChange}
            onChangeTypical={props.onContentTypicalChange}
            onOpenEditor={props.onOpenContentModal}
          />
        );
    }
  };

  const filterSections: FilterSection[] = FILTER_KEYS
    .filter((k) => filterDefs[k].available)
    .map((k) => ({
      key: k,
      title: FILTER_TITLES[k],
      badge: k === "content" ? "CLIP est." : undefined,
      pinned: pins.includes(k),
      control: renderFilterControl(k, "panel"),
    }));

  return (
    <>
      {/* The wrapper carries the sizing, not the input: `.search-wrap` is
          `inline-flex`, so a percentage width on the input would resolve
          against its own content. Shrinkable down to 160 so the group can
          actually give ground before it wraps. */}
      <div className="search-wrap" style={{ flex: "1 1 200px", minWidth: 160, maxWidth: 280 }}>
        <svg className="search-ico" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
          <circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5l3 3"/>
        </svg>
        <input
          className="input"
          placeholder="Search filename or caption…"
          // `.search-wrap .input` pads only the left, for the magnifier; the × sits at
          // `right: 6` and a long query runs under it without this.
          style={{ width: "100%", paddingRight: 24 }}
          value={props.searchInput}
          onChange={(e) => props.onSearchInputChange(e.target.value)}
        />
        {/* The one-click way out of a filter that now survives a restart. Clears both
            halves of the pair synchronously — bypassing the debounce, and keeping them
            equal — exactly like the detection-label input's × below. */}
        {props.searchInput && (
          <button
            onClick={props.onClearSearch}
            style={{ position: "absolute", right: 6, background: "none", border: "none", cursor: "pointer", color: "var(--fg-mute)", fontSize: 14, lineHeight: 1, padding: 0 }}
            title="Clear"
          >×</button>
        )}
      </div>

      <select
        className="select"
        style={{ width: "auto" }}
        value={
          contentGroupId && contentSort === "most"
            ? "__content_most__"
            : contentGroupId && contentSort === "least"
              ? "__content_least__"
              : String(sortIdx)
        }
        aria-label="Sort"
        onChange={(e) => {
          const v = e.target.value;
          if (v === "__content_most__") {
            props.onSelectContentSort("most");
          } else if (v === "__content_least__") {
            props.onSelectContentSort("least");
          } else {
            const next = Number(v);
            if (Number.isNaN(next)) return;
            props.onSelectSortIdx(next);
          }
        }}
      >
        {contentGroupId && (
          <>
            <option value="__content_most__">
              {props.activeContentGroup?.kind === "other" ? "Clearest first" : "Most typical first"}
            </option>
            <option value="__content_least__">
              {props.activeContentGroup?.kind === "other" ? "Borderline first" : "Least typical first"}
            </option>
          </>
        )}
        {SORT_OPTIONS.map((o, i) => <option key={i} value={String(i)}>{o.label}</option>)}
      </select>

      <select
        className="select"
        style={{ width: "auto" }}
        aria-label="Captions"
        value={captionedFilter === undefined ? "" : String(captionedFilter)}
        onChange={(e) => {
          const v = e.target.value;
          props.onCaptionedFilterChange(v === "" ? undefined : v === "true");
        }}
      >
        <option value="">All images</option>
        <option value="true">Captioned only</option>
        <option value="false">Uncaptioned</option>
      </select>

      <FiltersPanel
        sections={filterSections}
        activeCount={props.activeFilterCount}
        canClear={props.canClearFilters}
        onTogglePin={props.onTogglePin}
        onClearAll={props.onClearAllFilters}
        onReset={props.onResetFilters}
      />

      <AttributesFilterPopover
        axes={props.datasetAxes}
        clauses={attrClauses}
        attrStale={attrStale}
        onChange={props.onAttrChange}
      />

      {/* Pinned filters show their real control on the row, in the panel's order. */}
      {FILTER_KEYS.filter(isOnRow).map((k) => (
        <div key={k} style={{ display: "flex", alignItems: "center" }}>{renderFilterControl(k, "row")}</div>
      ))}

      {props.children}
    </>
  );
}
