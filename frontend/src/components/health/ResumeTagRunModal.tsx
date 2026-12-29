import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { Play } from "lucide-react";

import {
  attributeKeys,
  attributesApi,
  type AttributeTagResumeEstimateOut,
} from "../../api/attributes";
import ModalShell from "../common/ModalShell";
import { apiErrorDetail } from "../../utils/apiError";

interface Props {
  datasetId: string;
  runId: string;
  initialPromoting?: boolean;
  modelName?: string;
  onClose: () => void;
  onResumed?: () => void;
}

export default function ResumeTagRunModal({
  datasetId,
  runId,
  initialPromoting = false,
  modelName,
  onClose,
  onResumed,
}: Props) {
  const qc = useQueryClient();
  const [maxBudgetInput, setMaxBudgetInput] = useState("");
  const [clearBudget, setClearBudget] = useState(false);
  const [budgetEdited, setBudgetEdited] = useState(false);
  const [estimate, setEstimate] = useState<AttributeTagResumeEstimateOut | null>(null);
  const [currentCap, setCurrentCap] = useState<number | null>(null);
  const [estError, setEstError] = useState<string | null>(null);
  const [estWaiting, setEstWaiting] = useState(true);

  const initializedBudgetRef = useRef(false);
  const currentCapRef = useRef<number | null>(null);
  const estSeqRef = useRef(0);

  const trimmedBudget = maxBudgetInput.trim();
  const parsedBudget = trimmedBudget !== "" ? Number(trimmedBudget) : null;
  const validBudget =
    parsedBudget !== null && Number.isInteger(parsedBudget) && parsedBudget > 0
      ? parsedBudget
      : null;
  const invalidBudget = !clearBudget && trimmedBudget !== "" && validBudget === null;

  const buildRequestBody = (): { max_tokens_budget?: number | null; clear_tokens_budget?: boolean } => {
    if (clearBudget && currentCapRef.current != null) {
      return { clear_tokens_budget: true };
    }
    if (!clearBudget && validBudget !== null) {
      return { max_tokens_budget: validBudget };
    }
    return {};
  };

  const estMutation = useMutation({
    mutationFn: async (vars: {
      seq: number;
      body: { max_tokens_budget?: number | null; clear_tokens_budget?: boolean };
    }) => {
      const data = await attributesApi.estimateResumeTagRun(datasetId, runId, vars.body);
      return { seq: vars.seq, data };
    },
    onSuccess: ({ seq, data }) => {
      if (seq !== estSeqRef.current) return;
      setEstimate(data);
      setEstError(null);
      setEstWaiting(false);
      const cap = data.current_max_tokens_budget ?? null;
      currentCapRef.current = cap;
      setCurrentCap(cap);
      if (!initializedBudgetRef.current) {
        initializedBudgetRef.current = true;
        if (data.current_max_tokens_budget != null) {
          setMaxBudgetInput(String(data.current_max_tokens_budget));
        }
      }
    },
    onError: (err, vars) => {
      if (vars.seq !== estSeqRef.current) return;
      setEstimate(null);
      setEstError(apiErrorDetail(err, "Could not estimate tag run resume"));
      setEstWaiting(false);
    },
  });

  // Fetch initial estimate immediately on open.
  useEffect(() => {
    estSeqRef.current += 1;
    const seq = estSeqRef.current;
    setEstWaiting(true);
    setEstError(null);
    estMutation.mutate({ seq, body: {} });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [datasetId, runId]);

  // Re-estimate whenever the user edits the token cap or toggles clearing it.
  useEffect(() => {
    if (!budgetEdited) return;
    if (invalidBudget) {
      setEstWaiting(false);
      return;
    }
    estSeqRef.current += 1;
    const seq = estSeqRef.current;
    setEstWaiting(true);
    setEstError(null);
    const body = buildRequestBody();
    const t = setTimeout(() => {
      estMutation.mutate({ seq, body });
    }, 200);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [budgetEdited, clearBudget, validBudget, invalidBudget]);

  const isPromoting = estimate?.promoting_to_full ?? initialPromoting;

  const resumeMutation = useMutation({
    mutationFn: () => attributesApi.resumeTagRun(datasetId, runId, buildRequestBody()),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: attributeKeys.tagRuns(datasetId) });
      toast.success(
        res.job_id
          ? isPromoting
            ? `Promoted to full run (${res.total} images)`
            : `Resumed tagging (${res.total} images)`
          : res.message || "Nothing left to tag",
      );
      onResumed?.();
      onClose();
    },
    onError: (err) => toast.error(apiErrorDetail(err, isPromoting ? "Could not promote calibration run" : "Could not resume tag run")),
  });

  const providerKind = estimate
    ? estimate.billed
      ? "billed"
      : estimate.is_remote
        ? "remote"
        : "local"
    : null;

  const confirmDisabled =
    resumeMutation.isPending ||
    estMutation.isPending ||
    estWaiting ||
    !estimate ||
    Boolean(estError) ||
    estimate.cap_already_reached ||
    invalidBudget;

  return (
    <ModalShell
      onClose={onClose}
      label={isPromoting ? "Promote calibration to full run" : "Resume attribute tag run"}
      className="card"
      style={{
        width: 540,
        maxWidth: "95vw",
        maxHeight: "90vh",
        overflowY: "auto",
        padding: 20,
        display: "flex",
        flexDirection: "column",
        gap: 14,
      }}
    >
      <div data-testid="resume-run-modal" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Play size={15} />
          <h3 style={{ margin: 0, fontSize: 15 }}>
            {isPromoting ? "Promote calibration to full run" : "Resume attribute tag run"}
          </h3>
        </div>

        {(estimate || modelName) && (
          <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>
            {estimate ? (
              <>
                <strong>{estimate.provider_name}</strong> ({providerKind}) ·{" "}
                <span className="mono">{estimate.model}</span>
              </>
            ) : (
              <span className="mono">{modelName}</span>
            )}
          </div>
        )}

        {estimate?.provider_warning && (
          <p
            style={{ margin: 0, fontSize: 12, color: "var(--warn)" }}
            data-testid="resume-run-provider-warning"
          >
            {estimate.provider_warning}
          </p>
        )}

        {estError && (
          <div className="card" style={{ padding: 10, borderColor: "var(--bad)", color: "var(--bad)", fontSize: 12 }}>
            {estError}
          </div>
        )}

        {!estimate && !estError && (
          <div style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
            Estimating remaining images and token usage…
          </div>
        )}

        {estimate && (
          <div
            className="card"
            style={{ padding: 12, fontSize: 12, display: "flex", flexDirection: "column", gap: 6 }}
            data-testid="resume-run-estimate"
          >
            <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
              <span>
                <strong>{estimate.images_to_tag.toLocaleString()}</strong> remaining images to tag
                {" · "}
                <span style={{ color: "var(--fg-mute)" }}>
                  {estimate.images_already_fresh.toLocaleString()} already fresh
                </span>
              </span>
              <span className="mono">
                {estimate.estimated_batches.toLocaleString()} calls ({estimate.resolved_batch_mode}
                {estimate.effective_image_px != null
                  ? estimate.resolved_batch_mode === "multi_part"
                    ? ` · 4 × ${estimate.effective_image_px} px`
                    : estimate.resolved_batch_mode === "sheet_2x2" || estimate.resolved_batch_mode === "sheet_3x3"
                      ? ` · ${estimate.effective_image_px} px sheet`
                      : ` · ${estimate.effective_image_px} px`
                  : ""})
              </span>
            </div>

            <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, color: "var(--fg-dim)" }}>
              <span>
                Est. remaining tokens: <strong>{estimate.estimated_total_tokens.toLocaleString()}</strong>{" "}
                <span className="mono">
                  ({estimate.estimated_tokens_in.toLocaleString()} in + {estimate.estimated_tokens_out.toLocaleString()} out)
                </span>
              </span>
              <span>
                Already spent: <strong className="mono">{estimate.tokens_used.toLocaleString()}</strong>
              </span>
            </div>

            {estimate.billed && (
              <div style={{ color: "var(--fg-dim)" }}>
                Daily billed budget: {estimate.daily_used.toLocaleString()} / {estimate.daily_budget.toLocaleString()}
              </div>
            )}

            {!estimate.cap_already_reached && (estimate.exceeds_daily_budget || estimate.exceeds_run_budget) && (
              <div style={{ color: "var(--warn)", fontSize: 11.5 }}>
                Estimated tokens exceed the {estimate.exceeds_daily_budget ? "daily" : "per-run"} budget; the run will pause cleanly once the cap is reached so you can extend and resume.
              </div>
            )}
          </div>
        )}

        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <label className="label" style={{ marginBottom: 0 }}>
            Per-run token cap (total tokens across the run)
            <input
              type="number"
              className="input"
              min={1}
              disabled={clearBudget}
              placeholder={
                currentCap != null
                  ? `Current cap: ${currentCap}`
                  : "Leave blank for no per-run cap"
              }
              value={clearBudget ? "" : maxBudgetInput}
              onChange={(e) => {
                initializedBudgetRef.current = true;
                setMaxBudgetInput(e.target.value);
                setBudgetEdited(true);
              }}
              style={{ marginTop: 4, maxWidth: 260 }}
              data-testid="resume-run-budget-input"
            />
          </label>

          {invalidBudget && (
            <div style={{ fontSize: 11.5, color: "var(--bad)" }}>
              Enter a positive token count, or leave blank.
            </div>
          )}

          {currentCap != null && (
            <label className="row-flex" style={{ gap: 6, fontSize: 12 }}>
              <input
                type="checkbox"
                className="checkbox"
                checked={clearBudget}
                onChange={(e) => {
                  initializedBudgetRef.current = true;
                  setClearBudget(e.target.checked);
                  setBudgetEdited(true);
                }}
                data-testid="resume-run-clear-budget"
              />
              Remove per-run token cap (currently {currentCap.toLocaleString()} tokens)
            </label>
          )}
        </div>

        {estimate?.cap_already_reached && (
          <div style={{ color: "var(--warn)", fontSize: 12 }} data-testid="resume-run-cap-reached">
            Raise the cap above the {estimate.tokens_used.toLocaleString()} tokens already spent, or remove the cap, to continue.
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 2 }}>
          <button type="button" className="btn sm" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="btn sm primary"
            disabled={confirmDisabled}
            onClick={() => resumeMutation.mutate()}
            data-testid="resume-run-confirm-btn"
          >
            {resumeMutation.isPending
              ? "Starting…"
              : isPromoting
                ? "Promote to full run"
                : "Resume tagging"}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}
