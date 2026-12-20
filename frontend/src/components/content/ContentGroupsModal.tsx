import { useEffect, useState } from "react";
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

const MAX_GROUPS = 20;
const MAX_PHRASES = 20;
const MAX_PHRASE_LEN = 200;
const STRICTNESS_ORDER: ContentStrictness[] = ["off", "loose", "balanced", "strict"];

interface DraftGroup {
  key: string;
  name: string;
  phrasesText: string;
  excludeText: string;
  exampleIds: string[];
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
  };
}

function toSpecs(drafts: DraftGroup[]): CustomGroupSpec[] {
  return drafts
    .map((d) => ({
      name: d.name.trim(),
      phrases: parsePhrases(d.phrasesText),
      exclude_phrases: parsePhrases(d.excludeText),
      example_image_ids: d.exampleIds,
    }))
    .filter((g) => g.name.length > 0);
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
  });

  const derivedMode: ContentGroupingMode =
    initialMode ?? summary?.grouping?.mode ?? (summary?.has_custom_config ? "custom" : "auto");

  const [mode, setMode] = useState<ContentGroupingMode>(derivedMode);
  const [modeTouched, setModeTouched] = useState(initialMode !== undefined);
  const [isDirty, setIsDirty] = useState(false);
  const [strictnessTouched, setStrictnessTouched] = useState(false);
  const [drafts, setDrafts] = useState<DraftGroup[]>(() => [makeDraft()]);
  const [strictness, setStrictness] = useState<ContentStrictness>("loose");
  const [pickingKey, setPickingKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Sync mode if `summary` arrived after mount and the user has not switched tabs.
  useEffect(() => {
    if (!summary || modeTouched) return;
    setMode(summary.grouping?.mode ?? (summary.has_custom_config ? "custom" : "auto"));
  }, [summary, modeTouched]);

  // Always seed from fresh server data (never latch onto stale pre-refetch cache) until
  // the user actually edits a field.
  useEffect(() => {
    if (!customCfg || fetchingCustom || isDirty) return;
    setDrafts(customCfg.groups.length > 0 ? customCfg.groups.map(makeDraft) : [makeDraft()]);
    setStrictness(customCfg.strictness);
    setStrictnessTouched(customCfg.updated_at !== null);
  }, [customCfg, fetchingCustom, isDirty]);

  const activeNonEmptyCount = drafts.filter((d) => d.name.trim().length > 0).length;
  const effectiveStrictness: ContentStrictness = !strictnessTouched
    ? activeNonEmptyCount === 1
      ? "balanced"
      : "loose"
    : activeNonEmptyCount === 1 && strictness === "off"
      ? "balanced"
      : strictness;

  const finishGrouping = (next: ContentSummary) => {
    qc.setQueryData(contentGroupKeys.summary(datasetId), next);
    qc.setQueryData(contentGroupKeys.summaryLite(datasetId), next);
    // Drop cached customConfig instead of only marking stale while unmounting so the next
    // modal open never briefly renders a pre-save copy.
    qc.removeQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
    qc.invalidateQueries({ queryKey: ["images", datasetId] });
    onGrouped?.(next);
    onClose();
  };

  const autoMutation = useMutation({
    mutationFn: () => contentGroupsApi.regroup(datasetId),
    onSuccess: finishGrouping,
    onError: (err) => setFormError(apiErrorDetail(err, "Could not auto-group the images")),
  });

  const saveDraftMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness }) =>
      contentGroupsApi.saveCustomConfig({ dataset_id: datasetId, ...payload }),
    onSuccess: (cfg) => {
      qc.setQueryData(contentGroupKeys.customConfig(datasetId), cfg);
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      setIsDirty(false);
      setStrictnessTouched(true);
      toast.success("Custom group settings saved");
      setFormError(null);
    },
    onError: (err) => setFormError(apiErrorDetail(err, "Could not save custom groups")),
  });

  const customMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness }) =>
      contentGroupsApi.regroupCustom({ dataset_id: datasetId, ...payload }),
    onSuccess: finishGrouping,
    onError: (err) => {
      // The server saves the groups before it groups, so a 409/503 may still have saved
      // them (its message says so). Edited drafts are not reseeded by the refetch (`isDirty`).
      qc.invalidateQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      setFormError(apiErrorDetail(err, "Could not group images"));
    },
  });

  const pending = autoMutation.isPending || customMutation.isPending || saveDraftMutation.isPending;
  const customReady = fetchedCustomAfterMount && !fetchingCustom;

  const validateCustom = (allowEmpty: boolean): { groups: CustomGroupSpec[]; strictness: ContentStrictness } | null => {
    for (let i = 0; i < drafts.length; i++) {
      const d = drafts[i];
      const name = d.name.trim();
      const phrases = parsePhrases(d.phrasesText);
      const excludePhrases = parsePhrases(d.excludeText);
      if (!name && (phrases.length > 0 || excludePhrases.length > 0 || d.exampleIds.length > 0)) {
        setFormError(`Group ${i + 1} has phrases or examples but no name.`);
        return null;
      }
      if (phrases.length > MAX_PHRASES) {
        setFormError(`"${name || `Group ${i + 1}`}" can have at most ${MAX_PHRASES} match phrases.`);
        return null;
      }
      const tooLong = phrases.find((p) => p.length > MAX_PHRASE_LEN);
      if (tooLong) {
        setFormError(`A match phrase in "${name || `Group ${i + 1}`}" exceeds ${MAX_PHRASE_LEN} characters.`);
        return null;
      }
      if (excludePhrases.length > MAX_PHRASES) {
        setFormError(`"${name || `Group ${i + 1}`}" can have at most ${MAX_PHRASES} exclude phrases.`);
        return null;
      }
      const excludeTooLong = excludePhrases.find((p) => p.length > MAX_PHRASE_LEN);
      if (excludeTooLong) {
        setFormError(`An exclude phrase in "${name || `Group ${i + 1}`}" exceeds ${MAX_PHRASE_LEN} characters.`);
        return null;
      }
    }

    const specs = toSpecs(drafts);
    if (!allowEmpty && specs.length === 0) {
      setFormError("Add at least one group with a name.");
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
        ? specs.length === 1
          ? "balanced"
          : "loose"
        : specs.length === 1 && strictness === "off"
          ? "balanced"
          : strictness;
    setFormError(null);
    return { groups: specs, strictness: str };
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

  const removeDraft = (key: string) => {
    setIsDirty(true);
    setDrafts((prev) => (prev.length <= 1 ? [makeDraft()] : prev.filter((d) => d.key !== key)));
  };

  const openQuality = () => {
    onClose();
    go(`/datasets/${datasetId}/quality`, { page: "quality", datasetId });
  };

  const handleModalClose = () => {
    if (pending) return;
    if (pickingKey) {
      setPickingKey(null);
      return;
    }
    onClose();
  };

  const pickingDraft = pickingKey ? drafts.find((d) => d.key === pickingKey) ?? null : null;
  const withVector = summary?.with_vector ?? 0;
  const imageTotal = summary?.image_total ?? 0;
  const minAuto = summary?.min_vectors ?? 30;
  const clipAvailable = summary?.clip_text_available ?? true;
  const exampleStates = customCfg?.example_states ?? {};

  const specsNeedClipText = toSpecs(drafts).some((s) => {
    if (s.phrases.length > 0 || (s.exclude_phrases?.length ?? 0) > 0) return true;
    const usableExamples = s.example_image_ids.filter(
      (id) => exampleStates[id] !== "missing" && exampleStates[id] !== "no_vector",
    );
    return usableExamples.length === 0;
  });

  return (
    <ModalShell
      label="Content groups"
      onClose={handleModalClose}
      closeOnBackdrop={!pending && !pickingKey}
      style={{
        width: "min(760px, 94vw)",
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
          onDone={() => setPickingKey(null)}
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
                : "Define 1–20 groups by CLIP phrases, example images, or both (blended 50/50)."}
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
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, paddingTop: 8, borderTop: "1px solid var(--line)" }}>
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
                  Clear match and exclude phrases and add valid example images to every group to group without text encoding.
                </div>
              )}

              <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 8, minHeight: 140, paddingRight: 2 }}>
                {!customReady ? (
                  <div style={{ fontSize: 13, color: "var(--fg-mute)", padding: 12 }}>Loading saved groups…</div>
                ) : (
                  drafts.map((d, idx) => (
                    <div
                      key={d.key}
                      className="card"
                      data-testid="custom-group-row"
                      style={{ padding: 10, display: "flex", flexDirection: "column", gap: 8 }}
                    >
                      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                        <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-mute)", width: 20 }}>
                          {idx + 1}.
                        </span>
                        <input
                          className="input"
                          placeholder="Group name (e.g. Characters, 3D render)"
                          aria-label={`Group ${idx + 1} name`}
                          value={d.name}
                          onChange={(e) => updateDraft(d.key, { name: e.target.value })}
                          style={{ flex: 1 }}
                          maxLength={120}
                        />
                        <button
                          type="button"
                          className="icon-btn"
                          title="Move up"
                          aria-label={`Move group ${idx + 1} up`}
                          disabled={idx === 0}
                          onClick={() => moveDraft(idx, -1)}
                        >
                          <ArrowUp size={13} />
                        </button>
                        <button
                          type="button"
                          className="icon-btn"
                          title="Move down"
                          aria-label={`Move group ${idx + 1} down`}
                          disabled={idx === drafts.length - 1}
                          onClick={() => moveDraft(idx, 1)}
                        >
                          <ArrowDown size={13} />
                        </button>
                        <button
                          type="button"
                          className="icon-btn"
                          title="Remove group"
                          aria-label={`Remove group ${idx + 1}`}
                          onClick={() => removeDraft(d.key)}
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>

                      <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 8, alignItems: "start" }}>
                        <textarea
                          className="input"
                          rows={2}
                          placeholder="CLIP match phrases (optional, one per line or comma-separated). Leave blank to match by examples, or by group name if no examples."
                          aria-label={`Group ${idx + 1} match phrases`}
                          value={d.phrasesText}
                          onChange={(e) => updateDraft(d.key, { phrasesText: e.target.value })}
                          style={{ resize: "vertical", fontSize: 12.5, lineHeight: 1.4 }}
                        />
                        <button
                          type="button"
                          className="btn sm"
                          data-testid={`pick-examples-${idx}`}
                          onClick={() => setPickingKey(d.key)}
                          style={{ whiteSpace: "nowrap" }}
                        >
                          <ImagePlus size={13} /> Examples ({d.exampleIds.length})
                        </button>
                      </div>

                      <input
                        className="input"
                        data-testid={`exclude-phrases-${idx}`}
                        placeholder="Exclude phrases (optional, comma-separated — describe what to push away, e.g. character portrait, glasses)"
                        aria-label={`Group ${idx + 1} exclude phrases`}
                        value={d.excludeText}
                        onChange={(e) => updateDraft(d.key, { excludeText: e.target.value })}
                        style={{ fontSize: 12.5 }}
                      />

                      {d.exampleIds.length > 0 && (
                        <div style={{ display: "flex", gap: 5, flexWrap: "wrap", alignItems: "center" }}>
                          {d.exampleIds.map((eid) => {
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
                                  width: 40,
                                  height: 40,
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
                                    updateDraft(d.key, { exampleIds: d.exampleIds.filter((x) => x !== eid) })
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
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn sm"
                  data-testid="add-custom-group"
                  disabled={!customReady || drafts.length >= MAX_GROUPS}
                  onClick={() => { setIsDirty(true); setDrafts((prev) => [...prev, makeDraft()]); }}
                >
                  <Plus size={13} /> Add group ({drafts.length}/{MAX_GROUPS})
                </button>

                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Other / Unmatched:</span>
                  <div className="seg" role="group" aria-label="Other bucket strictness">
                    {STRICTNESS_ORDER.map((s) => {
                      const disabled = !customReady || (s === "off" && activeNonEmptyCount === 1);
                      return (
                        <button
                          key={s}
                          type="button"
                          data-testid={`strictness-${s}`}
                          aria-pressed={effectiveStrictness === s}
                          disabled={disabled}
                          title={s === "off" && activeNonEmptyCount === 1 ? "A single group needs a cutoff for Other / Unmatched" : undefined}
                          onClick={() => { setIsDirty(true); setStrictnessTouched(true); setStrictness(s); }}
                        >
                          {STRICTNESS_LABELS[s]}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, paddingTop: 8, borderTop: "1px solid var(--line)", flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="btn sm ghost"
                  disabled={pending || !customReady}
                  onClick={handleSaveDraft}
                >
                  {saveDraftMutation.isPending ? "Saving…" : "Save draft"}
                </button>
                <div style={{ display: "flex", gap: 8 }}>
                  <button type="button" className="btn sm" onClick={onClose} disabled={pending}>Cancel</button>
                  <button
                    type="button"
                    className="btn sm primary"
                    data-testid="content-custom-submit"
                    disabled={pending || !customReady || withVector < 1 || activeNonEmptyCount === 0}
                    onClick={handleRunCustom}
                  >
                    {customMutation.isPending ? "Grouping…" : "Group images"}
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
