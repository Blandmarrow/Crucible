import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ArrowDown, ArrowUp, ImagePlus, Plus, Trash2, X } from "lucide-react";
import {
  STRICTNESS_LABELS,
  contentGroupKeys,
  contentGroupsApi,
  type ContentGroupingMode,
  type ContentStrictness,
  type ContentSummary,
  type CustomGroupSpec,
} from "../../api/contentGroups";
import { imagesApi } from "../../api/images";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { apiErrorDetail } from "../../utils/apiError";
import ModalShell from "../common/ModalShell";
import ExamplePickerPanel from "./ExamplePickerPanel";

const MAX_GROUPS = 100;
const MAX_PHRASES = 20;
const MAX_PHRASE_LEN = 200;
const STRICTNESS_ORDER: ContentStrictness[] = ["off", "loose", "balanced", "strict"];

interface DraftGroup {
  key: string;
  name: string;
  phrasesText: string;
  excludeText: string;
  exampleIds: string[];
  enabled: boolean;
}

function parsePhrases(raw: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const part of raw.split(/[\n,]/)) {
    const s = part.trim();
    if (!s || seen.has(s)) continue;
    seen.add(s);
    out.push(s);
  }
  return out;
}

function makeDraft(spec?: CustomGroupSpec): DraftGroup {
  return {
    key: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    name: spec?.name ?? "",
    phrasesText: (spec?.phrases ?? []).join("\n"),
    excludeText: (spec?.exclude_phrases ?? []).join(", "),
    exampleIds: [...(spec?.example_image_ids ?? [])],
    enabled: spec?.enabled ?? true,
  };
}

function toSpecs(drafts: DraftGroup[]): CustomGroupSpec[] {
  return drafts
    .map((d) => ({
      name: d.name.trim(),
      phrases: parsePhrases(d.phrasesText),
      exclude_phrases: parsePhrases(d.excludeText),
      example_image_ids: d.exampleIds,
      enabled: d.enabled,
    }))
    .filter((g) => g.name.length > 0);
}

function draftMeta(d: DraftGroup): string {
  if (!d.enabled) return "Paused";
  const parts: string[] = [];
  const p = parsePhrases(d.phrasesText).length;
  const x = parsePhrases(d.excludeText).length;
  const e = d.exampleIds.length;
  if (p > 0) parts.push(`${p} ${p === 1 ? "phrase" : "phrases"}`);
  if (e > 0) parts.push(`${e} ex.`);
  if (x > 0) parts.push(`${x} excl.`);
  return parts.length > 0 ? parts.join(" · ") : "By name";
}

interface Props {
  datasetId: string;
  initialMode?: ContentGroupingMode;
  onClose: () => void;
  onGrouped?: (summary: ContentSummary) => void;
}

/**
 * Shared Auto / Custom content-groups modal opened from both the Gallery's Content group
 * filter and the Health page's Content section (Decision 22).
 */
export default function ContentGroupsModal({
  datasetId,
  initialMode,
  onClose,
  onGrouped,
}: Props) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();

  const { data: summary } = useQuery({
    queryKey: contentGroupKeys.summary(datasetId),
    queryFn: () => contentGroupsApi.summary(datasetId),
  });
  const {
    data: customCfg,
    isFetching: fetchingCustom,
    isFetchedAfterMount: fetchedCustomAfterMount,
  } = useQuery({
    queryKey: contentGroupKeys.customConfig(datasetId),
    queryFn: () => contentGroupsApi.getCustomConfig(datasetId),
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });

  const derivedMode: ContentGroupingMode =
    initialMode ?? summary?.grouping?.mode ?? (summary?.has_custom_config ? "custom" : "auto");

  const [mode, setMode] = useState<ContentGroupingMode>(derivedMode);
  const [modeTouched, setModeTouched] = useState(initialMode !== undefined);
  const [isDirty, setIsDirty] = useState(false);
  const [hasSeeded, setHasSeeded] = useState(false);
  const [strictnessTouched, setStrictnessTouched] = useState(false);
  const [drafts, setDrafts] = useState<DraftGroup[]>(() => []);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [strictness, setStrictness] = useState<ContentStrictness>("loose");
  const [independent, setIndependent] = useState(false);
  const [pickingKey, setPickingKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const addBtnRef = useRef<HTMLButtonElement>(null);
  const nameInputRef = useRef<HTMLInputElement>(null);
  const pickBtnRef = useRef<HTMLButtonElement>(null);

  // Sync mode if `summary` arrived after mount and the user has not switched tabs.
  useEffect(() => {
    if (!summary || modeTouched) return;
    setMode(summary.grouping?.mode ?? (summary.has_custom_config ? "custom" : "auto"));
  }, [summary, modeTouched]);

  // Seed once from fresh server data (never latch onto stale pre-refetch cache, and never
  // re-seed/reset selection or resurrect an empty row after saving a draft).
  useEffect(() => {
    if (!customCfg || fetchingCustom || isDirty || hasSeeded) return;
    const seeded = customCfg.groups.length > 0 ? customCfg.groups.map(makeDraft) : [makeDraft()];
    setDrafts(seeded);
    setSelectedKey(seeded[0]?.key ?? null);
    setStrictness(customCfg.strictness);
    setIndependent(Boolean(customCfg.independent));
    setStrictnessTouched(customCfg.updated_at !== null);
    setHasSeeded(true);
  }, [customCfg, fetchingCustom, isDirty, hasSeeded]);

  const namedCount = drafts.filter((d) => d.name.trim().length > 0).length;
  const enabledCount = drafts.filter((d) => d.enabled).length;
  const enabledNonEmptyCount = drafts.filter((d) => d.enabled && d.name.trim().length > 0).length;
  const offDisallowed = independent || enabledNonEmptyCount === 1;
  const effectiveStrictness: ContentStrictness = !strictnessTouched
    ? (independent || enabledNonEmptyCount === 1)
      ? "balanced"
      : "loose"
    : offDisallowed && strictness === "off"
      ? "balanced"
      : strictness;

  const finishGrouping = (next: ContentSummary) => {
    qc.setQueryData(contentGroupKeys.summary(datasetId), next);
    qc.setQueryData(contentGroupKeys.summaryLite(datasetId), next);
    // Drop cached customConfig instead of only marking stale while unmounting so the next
    // modal open never briefly renders a pre-save copy.
    qc.removeQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
    qc.invalidateQueries({ queryKey: ["images", datasetId] });
    qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
    qc.invalidateQueries({ queryKey: ["chat-preview"] });
    onGrouped?.(next);
    onClose();
  };

  const autoMutation = useMutation({
    mutationFn: () => contentGroupsApi.regroup(datasetId),
    onSuccess: finishGrouping,
    onError: (err) => setFormError(apiErrorDetail(err, "Could not auto-group the images")),
  });

  const clearMutation = useMutation({
    mutationFn: () => contentGroupsApi.clear(datasetId),
    onSuccess: (next) => {
      qc.setQueryData(contentGroupKeys.summary(datasetId), next);
      qc.setQueryData(contentGroupKeys.summaryLite(datasetId), next);
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      onGrouped?.(next);
      toast.success("Active content groups cleared");
      setFormError(null);
    },
    onError: (err) => setFormError(apiErrorDetail(err, "Could not clear content groups")),
  });

  const saveDraftMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness; independent: boolean }) =>
      contentGroupsApi.saveCustomConfig({ dataset_id: datasetId, ...payload }),
    onSuccess: (cfg) => {
      qc.setQueryData(contentGroupKeys.customConfig(datasetId), cfg);
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId), exact: true });
      qc.invalidateQueries({ queryKey: contentGroupKeys.summaryLite(datasetId), exact: true });
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      if (cfg.groups.length === 0) {
        const curSummary = summary ?? qc.getQueryData<ContentSummary>(contentGroupKeys.summaryLite(datasetId));
        if (!curSummary || curSummary.grouping?.mode === "custom") {
          const cleared: ContentSummary = curSummary
            ? {
                ...curSummary,
                grouping: null,
                changed: null,
                groups: [],
                live_grouped: 0,
                has_custom_config: false,
              }
            : {
                dataset_id: datasetId,
                image_total: 0,
                with_vector: 0,
                min_vectors: 30,
                min_custom_vectors: 1,
                has_custom_config: false,
                clip_text_available: true,
                grouping: null,
                changed: null,
                groups: [],
                live_grouped: 0,
              };
          if (curSummary) {
            qc.setQueryData(contentGroupKeys.summary(datasetId), cleared);
            qc.setQueryData(contentGroupKeys.summaryLite(datasetId), cleared);
          }
          qc.invalidateQueries({ queryKey: ["images", datasetId] });
          onGrouped?.(cleared);
        }
      }
      setIsDirty(false);
      setStrictnessTouched(true);
      toast.success(cfg.groups.length === 0 ? "Custom groups cleared" : "Custom group settings saved");
      setFormError(null);
    },
    onError: (err) => setFormError(apiErrorDetail(err, "Could not save custom groups")),
  });

  const customMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness; independent: boolean }) =>
      contentGroupsApi.regroupCustom({ dataset_id: datasetId, ...payload }),
    onSuccess: finishGrouping,
    onError: (err) => {
      // The server saves the groups before it groups, so a 409/503 may still have saved
      // them (its message says so). Edited drafts are not reseeded by the refetch (`isDirty`).
      qc.invalidateQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      setFormError(apiErrorDetail(err, "Could not group images"));
    },
  });

  const pending =
    autoMutation.isPending ||
    customMutation.isPending ||
    saveDraftMutation.isPending ||
    clearMutation.isPending;
  const customReady = fetchedCustomAfterMount && !fetchingCustom;

  const validateCustom = (
    allowEmpty: boolean,
  ): { groups: CustomGroupSpec[]; strictness: ContentStrictness; independent: boolean } | null => {
    for (let i = 0; i < drafts.length; i++) {
      const d = drafts[i];
      const name = d.name.trim();
      const phrases = parsePhrases(d.phrasesText);
      const excludePhrases = parsePhrases(d.excludeText);
      if (!name && (phrases.length > 0 || excludePhrases.length > 0 || d.exampleIds.length > 0)) {
        setSelectedKey(d.key);
        setFormError(`Group ${i + 1} has phrases or examples but no name.`);
        return null;
      }
      if (phrases.length > MAX_PHRASES) {
        setSelectedKey(d.key);
        setFormError(`"${name || `Group ${i + 1}`}" can have at most ${MAX_PHRASES} match phrases.`);
        return null;
      }
      const tooLong = phrases.find((p) => p.length > MAX_PHRASE_LEN);
      if (tooLong) {
        setSelectedKey(d.key);
        setFormError(`A match phrase in "${name || `Group ${i + 1}`}" exceeds ${MAX_PHRASE_LEN} characters.`);
        return null;
      }
      if (excludePhrases.length > MAX_PHRASES) {
        setSelectedKey(d.key);
        setFormError(`"${name || `Group ${i + 1}`}" can have at most ${MAX_PHRASES} exclude phrases.`);
        return null;
      }
      const excludeTooLong = excludePhrases.find((p) => p.length > MAX_PHRASE_LEN);
      if (excludeTooLong) {
        setSelectedKey(d.key);
        setFormError(`An exclude phrase in "${name || `Group ${i + 1}`}" exceeds ${MAX_PHRASE_LEN} characters.`);
        return null;
      }
    }

    const specs = toSpecs(drafts);
    const activeSpecs = specs.filter((s) => s.enabled !== false);
    if (!allowEmpty && activeSpecs.length === 0) {
      setFormError(
        specs.length === 0
          ? "Add at least one group with a name."
          : "Enable at least one group with a name.",
      );
      return null;
    }
    const seen = new Set<string>();
    for (const s of specs) {
      const k = s.name.toLowerCase();
      if (seen.has(k)) {
        setFormError(`Duplicate group name: "${s.name}".`);
        return null;
      }
      seen.add(k);
    }
    const str: ContentStrictness =
      !strictnessTouched
        ? (independent || activeSpecs.length === 1)
          ? "balanced"
          : "loose"
        : (independent || activeSpecs.length === 1) && strictness === "off"
          ? "balanced"
          : strictness;
    setFormError(null);
    return { groups: specs, strictness: str, independent };
  };

  const handleSaveDraft = () => {
    const validated = validateCustom(true);
    if (validated) saveDraftMutation.mutate(validated);
  };

  const handleRunCustom = () => {
    const validated = validateCustom(false);
    if (validated) customMutation.mutate(validated);
  };

  const updateDraft = (key: string, patch: Partial<DraftGroup>) => {
    setIsDirty(true);
    setDrafts((prev) => prev.map((d) => (d.key === key ? { ...d, ...patch } : d)));
  };

  const moveDraft = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= drafts.length) return;
    setIsDirty(true);
    setDrafts((prev) => {
      const next = [...prev];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const closePicker = () => {
    setPickingKey(null);
    requestAnimationFrame(() => pickBtnRef.current?.focus());
  };

  const removeDraft = (key: string) => {
    const removedIdx = drafts.findIndex((d) => d.key === key);
    if (removedIdx === -1) return;
    const next = drafts.filter((d) => d.key !== key);
    setIsDirty(true);
    setDrafts(next);
    if (selectedKey === key) {
      setSelectedKey(next[Math.min(removedIdx, next.length - 1)]?.key ?? null);
    }
    if (pickingKey === key) setPickingKey(null);
    setFormError(null);
    requestAnimationFrame(() => {
      (next.length > 0 ? nameInputRef.current : addBtnRef.current)?.focus();
    });
  };

  const addDraft = () => {
    if (drafts.length >= MAX_GROUPS) return;
    const next = makeDraft();
    setIsDirty(true);
    setDrafts((prev) => [...prev, next]);
    setSelectedKey(next.key);
    setFormError(null);
  };

  const enableAllDrafts = () => {
    setIsDirty(true);
    setDrafts((prev) => prev.map((d) => ({ ...d, enabled: true })));
  };

  const onlySelectedDraft = (key: string) => {
    setIsDirty(true);
    setDrafts((prev) => prev.map((d) => ({ ...d, enabled: d.key === key })));
  };

  const openQuality = () => {
    onClose();
    go(`/datasets/${datasetId}/quality`, { page: "quality", datasetId });
  };

  const handleModalClose = () => {
    if (pending) return;
    if (pickingKey) {
      closePicker();
      return;
    }
    onClose();
  };

  const selectedIdx = selectedKey ? drafts.findIndex((d) => d.key === selectedKey) : -1;
  const effectiveIdx = selectedIdx >= 0 ? selectedIdx : drafts.length > 0 ? 0 : -1;
  const selectedDraft = effectiveIdx >= 0 ? drafts[effectiveIdx] : null;
  const pickingDraft = pickingKey ? drafts.find((d) => d.key === pickingKey) ?? null : null;
  const withVector = summary?.with_vector ?? 0;
  const imageTotal = summary?.image_total ?? 0;
  const minAuto = summary?.min_vectors ?? 30;
  const clipAvailable = summary?.clip_text_available ?? true;
  const exampleStates = customCfg?.example_states ?? {};
  const hasActiveGrouping = summary?.grouping != null;

  const specsNeedClipText = toSpecs(drafts)
    .filter((s) => s.enabled !== false)
    .some((s) => {
      if (s.phrases.length > 0 || (s.exclude_phrases?.length ?? 0) > 0) return true;
      const usableExamples = s.example_image_ids.filter(
        (id) => exampleStates[id] !== "missing" && exampleStates[id] !== "no_vector",
      );
      return usableExamples.length === 0;
    });

  const submitLabel = customMutation.isPending
    ? "Grouping…"
    : namedCount > 0 && enabledNonEmptyCount < namedCount
      ? `Group images (${enabledNonEmptyCount} of ${namedCount})`
      : "Group images";

  return (
    <ModalShell
      label="Content groups"
      onClose={handleModalClose}
      closeOnBackdrop={!pending && !pickingKey}
      style={{
        width: "min(800px, 94vw)",
        maxWidth: "94vw",
        maxHeight: "88vh",
        display: "flex",
        flexDirection: "column",
        gap: 12,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Content groups</h2>
          <p style={{ margin: "2px 0 0", fontSize: 12, color: "var(--fg-mute)" }}>
            <span className="mono" style={{ color: "var(--fg)" }}>{withVector.toLocaleString()}</span> of{" "}
            {imageTotal.toLocaleString()} images have a CLIP vector.
          </p>
        </div>
        <button type="button" className="icon-btn" aria-label="Close" onClick={handleModalClose} disabled={pending}>
          <X size={16} />
        </button>
      </div>

      {pickingDraft ? (
        <ExamplePickerPanel
          datasetId={datasetId}
          groupName={pickingDraft.name}
          selectedIds={pickingDraft.exampleIds}
          onChange={(ids) => updateDraft(pickingDraft.key, { exampleIds: ids })}
          onDone={closePicker}
        />
      ) : (
        <>
          <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <div className="seg" role="group" aria-label="Grouping mode">
              <button
                type="button"
                data-testid="content-mode-auto"
                aria-pressed={mode === "auto"}
                onClick={() => { setMode("auto"); setModeTouched(true); setFormError(null); }}
              >
                Auto
              </button>
              <button
                type="button"
                data-testid="content-mode-custom"
                aria-pressed={mode === "custom"}
                onClick={() => { setMode("custom"); setModeTouched(true); setFormError(null); }}
              >
                Custom
              </button>
            </div>
            <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>
              {mode === "auto"
                ? "Automatic CLIP clustering (spherical k-means). Your custom groups stay saved."
                : "Define 1–100 groups by CLIP phrases, example images, or both (blended 50/50)."}
            </span>
          </div>

          {formError && (
            <div
              role="alert"
              style={{
                padding: "8px 10px",
                borderRadius: "var(--r)",
                background: "var(--surface-2)",
                border: "1px solid var(--bad)",
                color: "var(--bad)",
                fontSize: 12.5,
              }}
            >
              {formError}
            </div>
          )}

          {mode === "auto" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 12, padding: "6px 0" }}>
              <p style={{ margin: 0, fontSize: 13, color: "var(--fg-mute)", lineHeight: 1.5 }}>
                Auto mode groups images by similarity using their stored CLIP vectors, picks the group count
                from dataset size (2 to 12), and labels each group from its most distinctive caption terms.
                Groups can be loose, so always judge them by their thumbnails.
              </p>
              {withVector < minAuto && (
                <div className="card" style={{ padding: 12, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
                    Auto grouping needs at least <strong style={{ color: "var(--fg)" }}>{minAuto}</strong> images
                    with a CLIP vector (you have {withVector}). Custom mode works from 1 vector upwards.
                  </span>
                  <button type="button" className="btn sm" onClick={openQuality}>
                    Add CLIP vectors on Quality
                  </button>
                </div>
              )}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingTop: 8, borderTop: "1px solid var(--line)", flexWrap: "wrap" }}>
                <div>
                  {hasActiveGrouping && (
                    <button
                      type="button"
                      className="btn sm ghost"
                      data-testid="content-clear-groups"
                      title="Removes active groups from Gallery and Health (your saved custom groups stay saved)"
                      disabled={pending}
                      onClick={() => clearMutation.mutate()}
                    >
                      {clearMutation.isPending ? "Clearing…" : "Clear active groups"}
                    </button>
                  )}
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn sm" onClick={onClose} disabled={pending}>Cancel</button>
                  <button
                    type="button"
                    className="btn sm primary"
                    data-testid="content-auto-submit"
                    disabled={pending || withVector < minAuto}
                    onClick={() => autoMutation.mutate()}
                  >
                    {autoMutation.isPending ? "Grouping…" : summary?.grouping?.mode === "auto" ? "Regroup (Auto)" : "Group images (Auto)"}
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <>
              {withVector < 1 && (
                <div className="card" style={{ padding: 12, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
                    No images in this dataset have a CLIP vector yet. Run <strong>Style embeddings · CLIP</strong> on the Quality page first.
                  </span>
                  <button type="button" className="btn sm" onClick={openQuality}>
                    Add CLIP vectors on Quality
                  </button>
                </div>
              )}

              {!clipAvailable && specsNeedClipText && (
                <div className="card" style={{ padding: "8px 10px", fontSize: 12, color: "var(--warn)", borderColor: "var(--warn)" }}>
                  PyTorch / open_clip is not available on this server, so CLIP text phrases cannot be encoded.
                  Clear match and exclude phrases and add valid example images to every enabled group to group without text encoding.
                </div>
              )}

              {!customReady ? (
                <div style={{ fontSize: 13, color: "var(--fg-mute)", padding: 12 }}>Loading saved groups…</div>
              ) : (
                <div style={{ display: "flex", gap: 12, minHeight: 260, flex: 1, overflowY: "auto", flexWrap: "wrap" }}>
                  {/* Left: compact selectable group list with per-group include checkboxes */}
                  <div
                    style={{
                      flex: "0 0 230px",
                      maxWidth: "100%",
                      display: "flex",
                      flexDirection: "column",
                      gap: 6,
                      minHeight: 0,
                      maxHeight: 360,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                      <span style={{ fontSize: 12, fontWeight: 600, color: "var(--fg-mute)" }}>
                        Groups ({enabledCount}/{drafts.length})
                      </span>
                      <button
                        ref={addBtnRef}
                        type="button"
                        className="btn sm"
                        data-testid="add-custom-group"
                        disabled={!customReady || drafts.length >= MAX_GROUPS}
                        onClick={addDraft}
                      >
                        <Plus size={12} /> Add
                      </button>
                    </div>

                    {drafts.length > 1 && (
                      <div style={{ display: "flex", gap: 10, fontSize: 11.5 }}>
                        {enabledCount < drafts.length && (
                          <button type="button" className="link-btn" onClick={enableAllDrafts}>
                            Enable all
                          </button>
                        )}
                        {selectedDraft && enabledCount > 1 && (
                          <button type="button" className="link-btn" onClick={() => onlySelectedDraft(selectedDraft.key)}>
                            Only selected
                          </button>
                        )}
                      </div>
                    )}

                    <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 4, paddingRight: 2 }}>
                      {drafts.length === 0 ? (
                        <div style={{ fontSize: 12, color: "var(--fg-mute)", padding: "8px 4px" }}>
                          No groups yet.
                        </div>
                      ) : (
                        drafts.map((d, idx) => {
                          const isSelected = selectedDraft?.key === d.key;
                          const label = d.name.trim() || `Group ${idx + 1}`;
                          return (
                            <div
                              key={d.key}
                              data-testid="custom-group-row"
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 7,
                                padding: "6px 8px",
                                borderRadius: "var(--r)",
                                border: isSelected ? "1px solid var(--accent)" : "1px solid var(--line)",
                                background: isSelected ? "color-mix(in srgb, var(--accent) 10%, var(--surface-2))" : "var(--surface-2)",
                                opacity: d.enabled ? 1 : 0.6,
                              }}
                            >
                              <input
                                type="checkbox"
                                className="checkbox"
                                data-testid={`toggle-custom-group-${idx}`}
                                aria-label={`Include ${label}`}
                                checked={d.enabled}
                                onChange={(e) => updateDraft(d.key, { enabled: e.target.checked })}
                              />
                              <button
                                type="button"
                                aria-current={isSelected ? "true" : undefined}
                                onClick={() => { setSelectedKey(d.key); setFormError(null); }}
                                style={{
                                  flex: 1,
                                  minWidth: 0,
                                  background: "none",
                                  border: "none",
                                  padding: 0,
                                  textAlign: "left",
                                  cursor: "pointer",
                                  color: "var(--fg)",
                                  display: "flex",
                                  flexDirection: "column",
                                  gap: 1,
                                }}
                              >
                                <span
                                  style={{
                                    fontSize: 12.5,
                                    fontWeight: isSelected ? 600 : 500,
                                    whiteSpace: "nowrap",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    color: d.name.trim() ? "var(--fg)" : "var(--fg-mute)",
                                  }}
                                >
                                  <span className="mono" style={{ fontSize: 11, color: "var(--fg-mute)", marginRight: 4 }}>
                                    {idx + 1}.
                                  </span>
                                  {d.name.trim() || "Untitled group"}
                                </span>
                                <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
                                  {draftMeta(d)}
                                </span>
                              </button>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>

                  {/* Right: editor for the currently selected group */}
                  <div
                    className="card"
                    style={{
                      flex: "1 1 320px",
                      minWidth: 0,
                      minHeight: 0,
                      maxHeight: 360,
                      overflowY: "auto",
                      padding: 12,
                      display: "flex",
                      flexDirection: "column",
                      gap: 10,
                    }}
                  >
                    {!selectedDraft ? (
                      <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 8, textAlign: "center", padding: 16 }}>
                        <p style={{ margin: 0, fontSize: 13, color: "var(--fg-mute)", maxWidth: 320 }}>
                          No custom groups yet. Click <strong>Add</strong> to create one, or <strong>Save draft</strong> to clear saved groups.
                        </p>
                      </div>
                    ) : (
                      <>
                        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                          <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-mute)", width: 20 }}>
                            {effectiveIdx + 1}.
                          </span>
                          <input
                            ref={nameInputRef}
                            className="input"
                            data-testid="custom-group-name"
                            placeholder="Group name (e.g. Characters, 3D render)"
                            aria-label={`Group ${effectiveIdx + 1} name`}
                            value={selectedDraft.name}
                            onChange={(e) => updateDraft(selectedDraft.key, { name: e.target.value })}
                            style={{ flex: 1, minWidth: 0 }}
                            maxLength={120}
                          />
                          <button
                            type="button"
                            className="icon-btn"
                            title="Move up"
                            aria-label={`Move group ${effectiveIdx + 1} up`}
                            disabled={effectiveIdx === 0}
                            onClick={() => moveDraft(effectiveIdx, -1)}
                          >
                            <ArrowUp size={13} />
                          </button>
                          <button
                            type="button"
                            className="icon-btn"
                            title="Move down"
                            aria-label={`Move group ${effectiveIdx + 1} down`}
                            disabled={effectiveIdx === drafts.length - 1}
                            onClick={() => moveDraft(effectiveIdx, 1)}
                          >
                            <ArrowDown size={13} />
                          </button>
                          <button
                            type="button"
                            className="icon-btn danger"
                            data-testid="delete-custom-group"
                            title="Delete group"
                            aria-label={`Remove group ${effectiveIdx + 1}`}
                            onClick={() => removeDraft(selectedDraft.key)}
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>

                        {!selectedDraft.enabled && (
                          <div
                            style={{
                              display: "flex",
                              alignItems: "center",
                              justifyContent: "space-between",
                              gap: 8,
                              padding: "6px 10px",
                              borderRadius: "var(--r)",
                              background: "var(--surface-2)",
                              border: "1px dashed var(--line-2)",
                              fontSize: 12,
                              color: "var(--fg-mute)",
                            }}
                          >
                            <span>This group is paused and will be skipped when grouping.</span>
                            <button
                              type="button"
                              className="btn sm"
                              onClick={() => updateDraft(selectedDraft.key, { enabled: true })}
                            >
                              Enable
                            </button>
                          </div>
                        )}

                        <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 8, alignItems: "start" }}>
                          <textarea
                            className="input"
                            rows={3}
                            placeholder="CLIP match phrases (optional, one per line or comma-separated). Leave blank to match by examples, or by group name if no examples."
                            aria-label={`Group ${effectiveIdx + 1} match phrases`}
                            value={selectedDraft.phrasesText}
                            onChange={(e) => updateDraft(selectedDraft.key, { phrasesText: e.target.value })}
                            style={{ resize: "vertical", fontSize: 12.5, lineHeight: 1.4 }}
                          />
                          <button
                            ref={pickBtnRef}
                            type="button"
                            className="btn sm"
                            data-testid={`pick-examples-${effectiveIdx}`}
                            onClick={() => setPickingKey(selectedDraft.key)}
                            style={{ whiteSpace: "nowrap" }}
                          >
                            <ImagePlus size={13} /> Examples ({selectedDraft.exampleIds.length})
                          </button>
                        </div>

                        <input
                          className="input"
                          data-testid={`exclude-phrases-${effectiveIdx}`}
                          placeholder="Exclude phrases (optional, comma-separated — describe what to push away, e.g. character portrait, glasses)"
                          aria-label={`Group ${effectiveIdx + 1} exclude phrases`}
                          value={selectedDraft.excludeText}
                          onChange={(e) => updateDraft(selectedDraft.key, { excludeText: e.target.value })}
                          style={{ fontSize: 12.5 }}
                        />

                        {selectedDraft.exampleIds.length > 0 && (
                          <div style={{ display: "flex", gap: 5, flexWrap: "wrap", alignItems: "center" }}>
                            {selectedDraft.exampleIds.map((eid) => {
                              const st = exampleStates[eid];
                              const bad = st === "missing" || st === "no_vector";
                              return (
                                <div
                                  key={eid}
                                  title={
                                    st === "missing"
                                      ? "Image was deleted or moved (will be skipped)"
                                      : st === "no_vector"
                                        ? "Image has no CLIP vector (will be skipped)"
                                        : "Example image"
                                  }
                                  style={{
                                    position: "relative",
                                    width: 44,
                                    height: 44,
                                    borderRadius: 4,
                                    overflow: "hidden",
                                    border: bad ? "1px solid var(--warn)" : "1px solid var(--line)",
                                    opacity: bad ? 0.5 : 1,
                                    background: "var(--surface-2)",
                                  }}
                                >
                                  {st !== "missing" && (
                                    <img
                                      src={imagesApi.thumbnailUrl(eid)}
                                      alt=""
                                      loading="lazy"
                                      style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                                    />
                                  )}
                                  <button
                                    type="button"
                                    aria-label="Remove example"
                                    onClick={() =>
                                      updateDraft(selectedDraft.key, {
                                        exampleIds: selectedDraft.exampleIds.filter((x) => x !== eid),
                                      })
                                    }
                                    style={{
                                      position: "absolute",
                                      top: 1,
                                      right: 1,
                                      width: 15,
                                      height: 15,
                                      borderRadius: "50%",
                                      border: "none",
                                      background: "var(--surface)",
                                      color: "var(--fg)",
                                      fontSize: 10,
                                      lineHeight: 1,
                                      cursor: "pointer",
                                      padding: 0,
                                      display: "flex",
                                      alignItems: "center",
                                      justifyContent: "center",
                                    }}
                                  >
                                    ×
                                  </button>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </div>
              )}

              <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 4 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Matching:</span>
                    <div className="seg" role="group" aria-label="Matching mode">
                      <button
                        type="button"
                        data-testid="custom-mode-linked"
                        aria-pressed={!independent}
                        disabled={!customReady}
                        title="1 group per image (best for separating similar groups)"
                        onClick={() => { setIsDirty(true); setIndependent(false); }}
                      >
                        Linked
                      </button>
                      <button
                        type="button"
                        data-testid="custom-mode-independent"
                        aria-pressed={independent}
                        disabled={!customReady}
                        title="Separate CLIP searches (images can match multiple groups)"
                        onClick={() => { setIsDirty(true); setIndependent(true); }}
                      >
                        Independent
                      </button>
                    </div>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>
                      {independent ? "Match cutoff:" : "Other / Unmatched:"}
                    </span>
                    <div className="seg" role="group" aria-label={independent ? "Match cutoff" : "Other bucket strictness"}>
                      {STRICTNESS_ORDER.map((s) => {
                        const disabled = !customReady || (s === "off" && offDisallowed);
                        return (
                          <button
                            key={s}
                            type="button"
                            data-testid={`strictness-${s}`}
                            aria-pressed={effectiveStrictness === s}
                            disabled={disabled}
                            title={
                              s === "off" && offDisallowed
                                ? independent
                                  ? "Independent searches need a match cutoff"
                                  : "A single group needs a cutoff for Other / Unmatched"
                                : undefined
                            }
                            onClick={() => { setIsDirty(true); setStrictnessTouched(true); setStrictness(s); }}
                          >
                            {STRICTNESS_LABELS[s]}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
                <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
                  {independent
                    ? "Separate CLIP searches: images can match multiple groups, and pausing or editing one group never affects the others."
                    : "1 group per image (best for separating similar groups and keeping uneven group sizes balanced)."}
                </span>
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingTop: 8, borderTop: "1px solid var(--line)", flexWrap: "wrap" }}>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <button type="button" className="btn sm" onClick={onClose} disabled={pending}>Cancel</button>
                  {hasActiveGrouping && (
                    <button
                      type="button"
                      className="btn sm ghost"
                      data-testid="content-clear-groups"
                      title="Removes active groups from Gallery and Health (your saved custom groups stay saved)"
                      disabled={pending}
                      onClick={() => clearMutation.mutate()}
                    >
                      {clearMutation.isPending ? "Clearing…" : "Clear active groups"}
                    </button>
                  )}
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={pending || !customReady}
                    onClick={handleSaveDraft}
                  >
                    {saveDraftMutation.isPending ? "Saving…" : "Save draft"}
                  </button>
                  <button
                    type="button"
                    className="btn sm primary"
                    data-testid="content-custom-submit"
                    disabled={pending || !customReady || withVector < 1 || enabledNonEmptyCount === 0}
                    onClick={handleRunCustom}
                  >
                    {submitLabel}
                  </button>
                </div>
              </div>
            </>
          )}
        </>
      )}
    </ModalShell>
  );
}
