import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { Sparkles } from "lucide-react";

import {
  attributeKeys,
  attributesApi,
  type AttributeAxis,
  type AttributeTagEstimateOut,
  type BatchMode,
  type TagRunMode,
} from "../../api/attributes";
import ModalShell from "../common/ModalShell";
import {
  BATCH_MODE_LABELS,
  isTagModelSelectable,
  pickInitialTagChoice,
  pickTagModelForProvider,
  VISION_REGIME_LABELS,
  VISION_REGIME_TOOLTIPS,
} from "../providers/probeVerdicts";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  axes: AttributeAxis[];
  scopeSpec?: Record<string, unknown> | null;
  scopeLabel?: string;
  initialAxisIds?: string[];
  initialMode?: TagRunMode;
  onClose: () => void;
  onStarted?: (runId: string | null) => void;
}

export default function BatchTaggerModal({
  datasetId,
  axes,
  scopeSpec = null,
  scopeLabel,
  initialAxisIds,
  initialMode = "calibration",
  onClose,
  onStarted,
}: Props) {
  const qc = useQueryClient();
  const { data: options, isLoading } = useQuery({
    queryKey: attributeKeys.tagOptions(datasetId),
    queryFn: () => attributesApi.tagOptions(datasetId),
  });

  const providers = options?.providers ?? [];
  const [providerId, setProviderId] = useState("");
  const [model, setModel] = useState("");
  const [selectedAxes, setSelectedAxes] = useState<string[]>(() => {
    if (initialAxisIds && initialAxisIds.length > 0) {
      const validIds = initialAxisIds.filter((id) => axes.some((a) => a.id === id));
      if (validIds.length > 0) return validIds;
    }
    return axes.map((a) => a.id);
  });
  const [activeScopeSpec, setActiveScopeSpec] = useState<Record<string, unknown> | null>(
    () => scopeSpec ?? null,
  );
  const [mode, setMode] = useState<TagRunMode>(initialMode);
  const [batchMode, setBatchMode] = useState<BatchMode>("auto");
  const [calibrationSize, setCalibrationSize] = useState(30);
  const [overwriteManual, setOverwriteManual] = useState(false);
  const [overwriteFresh, setOverwriteFresh] = useState(false);
  const [includeUncertain, setIncludeUncertain] = useState(false);
  const [imagePxInput, setImagePxInput] = useState("");
  const [maxBudget, setMaxBudget] = useState("");
  const [estimate, setEstimate] = useState<AttributeTagEstimateOut | null>(null);
  const [estError, setEstError] = useState<string | null>(null);

  const freshEmptyMultiAxes =
    estimate && !overwriteFresh && !activeScopeSpec
      ? axes.filter(
          (ax) =>
            ax.kind === "multi" &&
            selectedAxes.includes(ax.id) &&
            ax.untagged_count > (estimate.per_axis_needed?.[ax.key] ?? 0),
        )
      : [];
  const estSeqRef = useRef(0);

  // Auto-select first eligible provider & vision-checked (or unchecked) model when loaded.
  useEffect(() => {
    if (!providerId) {
      const picked = pickInitialTagChoice(providers);
      if (picked) {
        setProviderId(picked.providerId);
        setModel(picked.model);
      }
    }
  }, [providerId, providers]);

  const activeProvider = providers.find((p) => p.id === providerId);
  const eligibleModels = (activeProvider?.models ?? []).filter(isTagModelSelectable);
  const activeModelObj = eligibleModels.find((m) => m.model === model);
  const provMaxPx = Math.max(128, activeProvider?.max_image_px ?? 1024);

  const trimmedImagePx = imagePxInput.trim();
  const parsedImagePx = trimmedImagePx !== "" ? Number(trimmedImagePx) : null;
  const validImagePx =
    parsedImagePx !== null &&
    Number.isInteger(parsedImagePx) &&
    parsedImagePx >= 128 &&
    parsedImagePx <= provMaxPx
      ? parsedImagePx
      : null;
  const invalidImagePx = trimmedImagePx !== "" && validImagePx === null;

  const effective1x1Px = validImagePx != null ? Math.min(validImagePx, provMaxPx) : provMaxPx;
  const effectiveCellPx = Math.min(validImagePx ?? 512, provMaxPx);
  const effectiveSheetPx = Math.min(validImagePx ?? 1024, provMaxPx);

  const formatSentResolution = (est: AttributeTagEstimateOut): string | null => {
    if (est.effective_image_px == null) return null;
    if (est.resolved_batch_mode === "multi_part") return `4 × ${est.effective_image_px} px`;
    if (est.resolved_batch_mode === "sheet_2x2" || est.resolved_batch_mode === "sheet_3x3") {
      return `${est.effective_image_px} px sheet`;
    }
    return `${est.effective_image_px} px`;
  };

  const trimmedBudget = maxBudget.trim();
  const parsedBudget = trimmedBudget !== "" ? Number(trimmedBudget) : null;
  const validBudget =
    parsedBudget !== null && Number.isInteger(parsedBudget) && parsedBudget > 0
      ? parsedBudget
      : null;
  const invalidBudget = trimmedBudget !== "" && validBudget === null;

  const estMutation = useMutation({
    mutationFn: async (seq: number) => {
      const data = await attributesApi.estimateTagRun(datasetId, {
        provider_id: providerId,
        model,
        axis_ids: selectedAxes,
        mode,
        batch_mode: batchMode,
        calibration_size: calibrationSize,
        overwrite_manual: overwriteManual,
        overwrite_fresh: overwriteFresh,
        include_uncertain: includeUncertain,
        image_px: validImagePx,
        max_tokens_budget: validBudget,
        scope_spec: activeScopeSpec ?? undefined,
      });
      return { seq, data };
    },
    onSuccess: ({ seq, data }) => {
      if (seq !== estSeqRef.current) return;
      setEstimate(data);
      setEstError(null);
    },
    onError: (err, seq) => {
      if (seq !== estSeqRef.current) return;
      setEstimate(null);
      setEstError(apiErrorDetail(err, "Could not estimate tag run"));
    },
  });

  // Refresh estimate whenever inputs settle.
  useEffect(() => {
    estSeqRef.current += 1;
    const seq = estSeqRef.current;
    setEstimate(null);
    setEstError(null);
    if (!providerId || !model || selectedAxes.length === 0 || invalidBudget || invalidImagePx) {
      return;
    }
    const t = setTimeout(() => {
      estMutation.mutate(seq);
    }, 200);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [providerId, model, selectedAxes, mode, batchMode, calibrationSize, overwriteManual, overwriteFresh, includeUncertain, validImagePx, invalidImagePx, validBudget, invalidBudget, activeScopeSpec]);

  const startMutation = useMutation({
    mutationFn: () =>
      attributesApi.startTagRun(datasetId, {
        provider_id: providerId,
        model,
        axis_ids: selectedAxes,
        mode,
        batch_mode: batchMode,
        calibration_size: calibrationSize,
        overwrite_manual: overwriteManual,
        overwrite_fresh: overwriteFresh,
        include_uncertain: includeUncertain,
        image_px: validImagePx,
        max_tokens_budget: validBudget,
        scope_spec: activeScopeSpec ?? undefined,
      }),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: attributeKeys.tagRuns(datasetId) });
      if (res.job_id) {
        toast.success(`Started ${mode} attribute tagging (${res.total} images)`);
      } else {
        toast(res.message || "Nothing to tag — all selected axes are already fresh.");
      }
      onStarted?.(res.run_id ?? null);
      onClose();
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not start attribute tagging")),
  });

  const toggleAxis = (id: string) => {
    setSelectedAxes((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  return (
    <ModalShell
      onClose={onClose}
      label="Batch tag attributes"
      className="card"
      style={{ width: 580, maxWidth: "95vw", maxHeight: "90vh", overflowY: "auto", padding: 20, display: "flex", flexDirection: "column", gap: 14 }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Sparkles size={16} />
        <h3 style={{ margin: 0, fontSize: 15 }}>Batch tag attributes with vision LLM</h3>
      </div>

      {activeScopeSpec && (
        <div
          data-testid="batch-tagger-scope-banner"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 10,
            flexWrap: "wrap",
            padding: "8px 12px",
            borderRadius: "var(--r)",
            border: "1px solid var(--line-2)",
            background: "var(--surface-2)",
            fontSize: 12,
            color: "var(--fg)",
          }}
        >
          <span>
            <strong style={{ color: "var(--fg-mute)", fontWeight: 500 }}>Scope:</strong>{" "}
            {scopeLabel || "Filtered subset"}
          </span>
          <button
            type="button"
            className="btn sm ghost"
            onClick={() => setActiveScopeSpec(null)}
            data-testid="batch-tagger-clear-scope"
          >
            Clear scope
          </button>
        </div>
      )}

      {isLoading ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading vision providers…</div>
      ) : providers.length === 0 ? (
        <div className="card" style={{ padding: 12, fontSize: 12.5, color: "var(--fg-dim)" }}>
          No vision-capable LLM providers available. Enable <strong>Send images</strong> (and set a default model) under Settings → LLM Providers first.
          {options && options.images_off > 0 && (
            <div style={{ marginTop: 4, color: "var(--fg-mute)" }}>
              ({options.images_off} provider{options.images_off !== 1 ? "s have" : " has"} Send images turned off.)
            </div>
          )}
        </div>
      ) : (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label className="label" style={{ marginBottom: 0 }}>
              Provider
              <select
                className="input"
                value={providerId}
                onChange={(e) => {
                  const nextId = e.target.value;
                  setProviderId(nextId);
                  setModel(pickTagModelForProvider(providers.find((p) => p.id === nextId)));
                }}
                style={{ marginTop: 4 }}
                data-testid="tagger-provider-select"
              >
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} ({p.is_billed ? "billed" : p.is_remote ? "remote" : "local"})
                  </option>
                ))}
              </select>
            </label>

            <label className="label" style={{ marginBottom: 0 }}>
              Vision model
              <select
                className="input"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                style={{ marginTop: 4 }}
                data-testid="tagger-model-select"
              >
                {eligibleModels.length === 0 && (
                  <option value="">No eligible vision models</option>
                )}
                {eligibleModels.map((m) => (
                  <option key={m.model} value={m.model}>
                    {m.ok ? m.model : `${m.model} (will check vision on start)`}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {activeProvider?.warning && (
            <p style={{ margin: 0, fontSize: 12, color: "var(--warn)" }} data-testid="tagger-provider-warning">
              {activeProvider.warning}
            </p>
          )}

          {activeModelObj?.vision_regime && (
            <div style={{ fontSize: 11.5, color: "var(--fg-dim)", display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <span
                className="badge info"
                style={{
                  fontSize: 10.5,
                  cursor: VISION_REGIME_TOOLTIPS[activeModelObj.vision_regime] ? "help" : undefined,
                }}
                title={VISION_REGIME_TOOLTIPS[activeModelObj.vision_regime]}
              >
                {VISION_REGIME_LABELS[activeModelObj.vision_regime] ?? activeModelObj.vision_regime}
              </span>
              {activeModelObj.recommended_batch_mode && (
                <span>
                  Auto batching:{" "}
                  <strong>
                    {BATCH_MODE_LABELS[activeModelObj.recommended_batch_mode] ?? activeModelObj.recommended_batch_mode}
                  </strong>
                </span>
              )}
              {activeModelObj.image_tokens_512 != null && activeModelObj.image_tokens != null && (
                <span
                  className="mono"
                  style={{ color: "var(--fg-mute)", cursor: "help" }}
                  title="Image tokens measured by Check vision at 512 px vs. the provider's max image size"
                >
                  ({activeModelObj.image_tokens_512.toLocaleString()} → {activeModelObj.image_tokens.toLocaleString()} tok)
                </span>
              )}
            </div>
          )}

          <div>
            <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>Axes to tag</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {axes.map((ax) => {
                const on = selectedAxes.includes(ax.id);
                return (
                  <button
                    key={ax.id}
                    type="button"
                    className={on ? "btn sm primary" : "btn sm"}
                    onClick={() => toggleAxis(ax.id)}
                    data-testid={`tagger-axis-${ax.key}`}
                  >
                    {ax.display_name} ({ax.untagged_count} untagged{ax.stale_count ? `, ${ax.stale_count} stale` : ""})
                  </button>
                );
              })}
            </div>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>Run mode</div>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  type="button"
                  className={mode === "calibration" ? "btn sm primary" : "btn sm"}
                  onClick={() => setMode("calibration")}
                  data-testid="tagger-mode-calibration"
                >
                  Calibration ({calibrationSize})
                </button>
                <button
                  type="button"
                  className={mode === "full" ? "btn sm primary" : "btn sm"}
                  onClick={() => setMode("full")}
                  data-testid="tagger-mode-full"
                >
                  Full dataset
                </button>
              </div>
              {mode === "calibration" && (
                <label style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 6, fontSize: 11.5, color: "var(--fg-dim)" }}>
                  Sample size:
                  <input
                    type="number"
                    className="input"
                    min={1}
                    max={200}
                    value={calibrationSize}
                    onChange={(e) => setCalibrationSize(Math.max(1, Math.min(200, Number(e.target.value) || 30)))}
                    style={{ width: 72, padding: "2px 6px", height: 26 }}
                  />
                </label>
              )}
            </div>

            <label className="label" style={{ marginBottom: 0 }}>
              Batch layout
              <select
                className="input"
                value={batchMode}
                onChange={(e) => setBatchMode(e.target.value as BatchMode)}
                style={{ marginTop: 4 }}
                data-testid="tagger-batch-mode"
              >
                <option value="auto">Auto (recommended for model)</option>
                <option value="1x1">1×1 (single image, {effective1x1Px} px)</option>
                <option value="multi_part">4×1 multi-part (4 × {effectiveCellPx} px)</option>
                <option value="sheet_2x2">2×2 contact sheet ({effectiveSheetPx} px sheet)</option>
                <option value="sheet_3x3">3×3 contact sheet ({effectiveSheetPx} px sheet, manual only)</option>
              </select>
            </label>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label className="label" style={{ marginBottom: 0 }}>
              Optional resolution override (px)
              <input
                type="number"
                className="input"
                min={128}
                max={provMaxPx}
                placeholder={`Mode default (max ${provMaxPx} px)`}
                value={imagePxInput}
                onChange={(e) => setImagePxInput(e.target.value)}
                style={{ marginTop: 4 }}
                data-testid="tagger-image-px-input"
              />
              {invalidImagePx && (
                <div style={{ fontSize: 11.5, color: "var(--bad)", marginTop: 4 }} data-testid="tagger-image-px-error">
                  Enter an integer between 128 and {provMaxPx} px, or leave blank.
                </div>
              )}
            </label>

            <label className="label" style={{ marginBottom: 0 }}>
              Optional per-run token cap
              <input
                type="number"
                className="input"
                min={1}
                placeholder="Leave blank for no per-run cap"
                value={maxBudget}
                onChange={(e) => setMaxBudget(e.target.value)}
                style={{ marginTop: 4 }}
                data-testid="tagger-budget-input"
              />
              {invalidBudget && (
                <div style={{ fontSize: 11.5, color: "var(--bad)", marginTop: 4 }} data-testid="tagger-budget-error">
                  Enter a positive token count, or leave blank.
                </div>
              )}
            </label>
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 14, fontSize: 12 }}>
            <label className="row-flex" style={{ gap: 6 }}>
              <input type="checkbox" className="checkbox" checked={overwriteFresh} onChange={(e) => setOverwriteFresh(e.target.checked)} />
              Re-tag fresh model tags
            </label>
            <label className="row-flex" style={{ gap: 6 }}>
              <input type="checkbox" className="checkbox" checked={overwriteManual} onChange={(e) => setOverwriteManual(e.target.checked)} />
              Overwrite manual tags
            </label>
            <label className="row-flex" style={{ gap: 6 }}>
              <input type="checkbox" className="checkbox" checked={includeUncertain} onChange={(e) => setIncludeUncertain(e.target.checked)} />
              Flag uncertain items
            </label>
          </div>

          {/* Pre-run estimator summary */}
          {estError && (
            <div className="card" style={{ padding: 10, borderColor: "var(--bad)", color: "var(--bad)", fontSize: 12 }}>
              {estError}
            </div>
          )}
          {!estError && !invalidBudget && !invalidImagePx && !estimate && providerId && model && selectedAxes.length > 0 && (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
              Estimating calls and token usage…
            </div>
          )}
          {estimate && (
            <div
              className="card"
              style={{ padding: 12, fontSize: 12, display: "flex", flexDirection: "column", gap: 6 }}
              data-testid="tagger-estimate-panel"
            >
              <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                <span>
                  <strong>{estimate.images_to_tag.toLocaleString()}</strong> images to tag
                  {" · "}
                  <span style={{ color: "var(--fg-mute)" }}>{estimate.images_already_fresh.toLocaleString()} already fresh</span>
                </span>
                <span className="mono">
                  {estimate.estimated_batches.toLocaleString()} calls (
                  {BATCH_MODE_LABELS[estimate.resolved_batch_mode] ?? estimate.resolved_batch_mode}
                  {formatSentResolution(estimate) ? ` · ${formatSentResolution(estimate)}` : ""})
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, color: "var(--fg-dim)" }}>
                <span>
                  Est. tokens: <strong>{estimate.estimated_total_tokens.toLocaleString()}</strong>{" "}
                  <span className="mono">({estimate.estimated_tokens_in.toLocaleString()} in + {estimate.estimated_tokens_out.toLocaleString()} out)</span>
                </span>
                {estimate.billed && (
                  <span>
                    Daily budget: {estimate.daily_used.toLocaleString()} / {estimate.daily_budget.toLocaleString()}
                  </span>
                )}
              </div>
              {freshEmptyMultiAxes.length > 0 && (
                <div style={{ color: "var(--fg-mute)", fontSize: 11.5 }} data-testid="tagger-empty-multi-hint">
                  Multi-value {freshEmptyMultiAxes.length === 1 ? "axis" : "axes"}{" "}
                  (<strong>{freshEmptyMultiAxes.map((a) => a.display_name).join(", ")}</strong>) count images
                  evaluated as &ldquo;none apply&rdquo; as untagged, so they are skipped as already fresh. Tick{" "}
                  <strong>Re-tag fresh model tags</strong> or edit the rubric to re-run them.
                </div>
              )}
              {estimate.needs_vision_probe && (
                <div style={{ color: "var(--fg-mute)", fontSize: 11.5 }} data-testid="tagger-auto-probe-hint">
                  Vision check will run automatically when tagging starts; token estimate uses conservative 1×1 sizing until measured.
                </div>
              )}
              {(estimate.exceeds_daily_budget || estimate.exceeds_run_budget) && (
                <div style={{ color: "var(--warn)", fontSize: 11.5 }}>
                  Estimated tokens exceed the {estimate.exceeds_daily_budget ? "daily" : "per-run"} budget; the run will pause cleanly once the cap is reached so you can extend and resume.
                </div>
              )}
            </div>
          )}
        </>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button type="button" className="btn sm" onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className="btn sm primary"
          disabled={
            startMutation.isPending ||
            estMutation.isPending ||
            !estimate ||
            Boolean(estError) ||
            invalidBudget ||
            invalidImagePx ||
            !providerId ||
            !model ||
            selectedAxes.length === 0 ||
            eligibleModels.length === 0
          }
          onClick={() => startMutation.mutate()}
          data-testid="tagger-start-btn"
        >
          {startMutation.isPending ? "Starting…" : mode === "calibration" ? "Start calibration run" : "Start full tag run"}
        </button>
      </div>
    </ModalShell>
  );
}
