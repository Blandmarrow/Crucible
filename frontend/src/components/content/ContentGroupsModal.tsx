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
const STRICTNESS_ORDER: ContentStrictness[] = ["off", "loose", "balanced", "strict"];

interface DraftGroup {
  key: string;
  name: string;
  phrasesText: string;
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
    exampleIds: [...(spec?.example_image_ids ?? [])],
  };
}

function toSpecs(drafts: DraftGroup[]): CustomGroupSpec[] {
  return drafts
    .map((d) => ({
      name: d.name.trim(),
      phrases: parsePhrases(d.phrasesText),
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
  const { data: customCfg, isLoading: loadingCustom } = useQuery({
    queryKey: contentGroupKeys.customConfig(datasetId),
    queryFn: () => contentGroupsApi.getCustomConfig(datasetId),
  });

  const resolvedInitialMode: ContentGroupingMode =
    initialMode ?? summary?.grouping?.mode ?? (summary?.has_custom_config ? "custom" : "auto");

  const [mode, setMode] = useState<ContentGroupingMode>(resolvedInitialMode);
  const [seeded, setSeeded] = useState(false);
  const [drafts, setDrafts] = useState<DraftGroup[]>(() => [makeDraft()]);
  const [strictness, setStrictness] = useState<ContentStrictness>("loose");
  const [pickingKey, setPickingKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Sync draft rows once customCfg arrives.
  useEffect(() => {
    if (!customCfg || seeded) return;
    setDrafts(customCfg.groups.length > 0 ? customCfg.groups.map(makeDraft) : [makeDraft()]);
    setStrictness(customCfg.strictness);
    setSeeded(true);
  }, [customCfg, seeded]);

  const activeNonEmptyCount = drafts.filter((d) => d.name.trim().length > 0).length;
  const effectiveStrictness: ContentStrictness =
    activeNonEmptyCount === 1 && strictness === "off" ? "balanced" : strictness;

  const finishGrouping = (next: ContentSummary) => {
    qc.setQueryData(contentGroupKeys.summary(datasetId), next);
    qc.invalidateQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
    qc.invalidateQueries({ queryKey: contentGroupKeys.groups() });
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
      toast.success("Custom group settings saved");
      setFormError(null);
    },
    onError: (err) => setFormError(apiErrorDetail(err, "Could not save custom groups")),
  });

  const customMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness }) =>
      contentGroupsApi.regroupCustom({ dataset_id: datasetId, ...payload }),
    onSuccess: finishGrouping,
    onError: (err) => setFormError(apiErrorDetail(err, "Could not group images")),
  });

  const pending = autoMutation.isPending || customMutation.isPending || saveDraftMutation.isPending;

  const validateCustom = (allowEmpty: boolean): { groups: CustomGroupSpec[]; strictness: ContentStrictness } | null => {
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
    const str: ContentStrictness = specs.length === 1 && strictness === "off" ? "balanced" : strictness;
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
    setDrafts((prev) => prev.map((d) => (d.key === key ? { ...d, ...patch } : d)));
  };

  const moveDraft = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= drafts.length) return;
    setDrafts((prev) => {
      const next = [...prev];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const removeDraft = (key: string) => {
    setDrafts((prev) => (prev.length <= 1 ? [makeDraft()] : prev.filter((d) => d.key !== key)));
  };

  const openQuality = () => {
    onClose();
    go(`/datasets/${datasetId}/quality`, { page: "quality", datasetId });
  };

  const pickingDraft = pickingKey ? drafts.find((d) => d.key === pickingKey) ?? null : null;
  const withVector = summary?.with_vector ?? 0;
  const imageTotal = summary?.image_total ?? 0;
  const minAuto = summary?.min_vectors ?? 30;
  const clipAvailable = summary?.clip_text_available ?? true;
  const exampleStates = customCfg?.example_states ?? {};

  const specsNeedClipText = toSpecs(drafts).some(
    (s) => s.phrases.length > 0 || s.example_image_ids.length === 0,
  );

  return (
    <ModalShell
      label="Content groups"
      onClose={onClose}
      closeOnBackdrop={!pending}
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
        <button type="button" className="icon-btn" aria-label="Close" onClick={onClose} disabled={pending}>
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
                onClick={() => { setMode("auto"); setFormError(null); }}
              >
                Auto
              </button>
              <button
                type="button"
                data-testid="content-mode-custom"
                aria-pressed={mode === "custom"}
                onClick={() => { setMode("custom"); setFormError(null); }}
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
                  Add example images to every group to group without text encoding.
                </div>
              )}

              <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 8, minHeight: 140, paddingRight: 2 }}>
                {loadingCustom && !seeded ? (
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
                  disabled={drafts.length >= MAX_GROUPS}
                  onClick={() => setDrafts((prev) => [...prev, makeDraft()])}
                >
                  <Plus size={13} /> Add group ({drafts.length}/{MAX_GROUPS})
                </button>

                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Other / Unmatched:</span>
                  <div className="seg" role="group" aria-label="Other bucket strictness">
                    {STRICTNESS_ORDER.map((s) => {
                      const disabled = s === "off" && activeNonEmptyCount === 1;
                      return (
                        <button
                          key={s}
                          type="button"
                          data-testid={`strictness-${s}`}
                          aria-pressed={effectiveStrictness === s}
                          disabled={disabled}
                          title={disabled ? "A single group needs a cutoff for Other / Unmatched" : undefined}
                          onClick={() => setStrictness(s)}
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
                  disabled={pending}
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
                    disabled={pending || withVector < 1 || activeNonEmptyCount === 0}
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
