import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { CheckCircle2, Flag, RotateCcw, XCircle } from "lucide-react";

import { imagesApi } from "../../api/images";
import {
  plansApi,
  visualAuditKey,
  type VisualAuditResult,
  type VisualAuditRun,
  type VisualAuditVerdict,
} from "../../api/plans";
import { apiErrorDetail } from "../../utils/apiError";
import ModalShell from "../common/ModalShell";

interface Props {
  datasetId: string;
  auditRunId: string;
  onClose: () => void;
}

const VERDICT_META: Record<VisualAuditVerdict, { label: string; cls: string }> = {
  keep: { label: "Keep", cls: "good" },
  drop: { label: "Drop", cls: "bad" },
  flag_retag: { label: "Flag / retag", cls: "warn" },
};

/** Inspect per-image visual audit verdicts and 1-line reasons, with optional click-to-override. */
export default function VisualAuditReviewModal({ datasetId, auditRunId, onClose }: Props) {
  const qc = useQueryClient();
  const [filter, setFilter] = useState<"all" | VisualAuditVerdict | "failed">("all");

  const { data: run, isLoading, error } = useQuery({
    queryKey: visualAuditKey(datasetId, auditRunId),
    queryFn: () => plansApi.getAudit(datasetId, auditRunId),
    refetchOnMount: "always",
  });

  const override = useMutation({
    mutationFn: (vars: { image_id: string; verdict: VisualAuditVerdict | null }) =>
      plansApi.overrideAudit(datasetId, auditRunId, vars),
    onSuccess: (updated: VisualAuditRun) => {
      qc.setQueryData(visualAuditKey(datasetId, auditRunId), updated);
      qc.invalidateQueries({ queryKey: ["plan"] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not update verdict")),
  });

  const allResults: VisualAuditResult[] = run?.results ?? [];
  const filtered =
    filter === "all"
      ? allResults
      : filter === "failed"
        ? allResults.filter((r) => r.status === "failed")
        : allResults.filter(
            (r) => r.status !== "failed" && (r.effective_verdict ?? r.verdict) === filter,
          );
  const overridesLocked = Boolean(run?.overrides_locked);

  return (
    <ModalShell
      onClose={onClose}
      label="Visual audit review"
      className="card"
      style={{
        width: 900,
        maxWidth: "96vw",
        maxHeight: "90vh",
        overflowY: "auto",
        padding: 20,
        display: "flex",
        flexDirection: "column",
        gap: 14,
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "flex-start",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h3 style={{ margin: 0, fontSize: 15 }}>Visual audit review</h3>
            {run && (
              <span
                className="badge"
                data-testid="audit-batch-mode-badge"
                title={
                  run.batch_mode === "multi_part"
                    ? `Audited as 4 separate frames per request${run.sent_image_px ? ` at ${run.sent_image_px} px each` : ""} (never contact sheets)`
                    : `Audited 1 frame per request${run.sent_image_px ? ` at ${run.sent_image_px} px` : ""}`
                }
              >
                {run.batch_mode === "multi_part"
                  ? run.sent_image_px
                    ? `4×1 frames (4 × ${run.sent_image_px} px)`
                    : "4×1 frames"
                  : run.batch_mode === "1x1"
                    ? run.sent_image_px
                      ? `1×1 frames (${run.sent_image_px} px)`
                      : "1×1 frames"
                    : run.sent_image_px
                      ? `${run.batch_mode} (${run.sent_image_px} px)`
                      : run.batch_mode}
              </span>
            )}
            {run && run.lossless_images != null && (
              <span
                className="badge"
                data-testid="audit-encoding-badge"
                title={
                  run.lossless_images
                    ? "Sent as lossless PNG so compression-artifact checks inspect real pixels"
                    : "Sent as lower-quality JPEG (q=90) for smaller payloads"
                }
              >
                {run.lossless_images ? "PNG (lossless)" : "JPEG (q=90)"}
              </span>
            )}
            {run && (run.jpeg_fallback_count ?? 0) > 0 && (
              <span
                style={{ fontSize: 11.5, color: "var(--warn)" }}
                data-testid="audit-jpeg-fallback-note"
                title="Provider rejected lossless PNG payloads for these images, so Crucible retried once as JPEG (q=90)."
              >
                {run.jpeg_fallback_count} retried as JPEG
              </span>
            )}
            {run && run.fallback_cells > 0 && (
              <span
                style={{ fontSize: 11.5, color: "var(--fg-dim)" }}
                data-testid="audit-fallback-note"
              >
                {run.fallback_cells} single-frame fallback
              </span>
            )}
          </div>
          {run && (
            <p style={{ margin: "3px 0 0", fontSize: 12, color: "var(--fg-dim)" }}>
              Audited {run.audited_images} of {run.total_images} images ·{" "}
              <span style={{ color: "var(--good)" }}>{run.keep_count} keep</span> ·{" "}
              <span style={{ color: "var(--bad)" }}>{run.drop_count} drop</span> ·{" "}
              <span style={{ color: "var(--warn)" }}>{run.flag_retag_count} flag</span>
              {run.failed_images > 0 && (
                <>
                  {" "}· <span style={{ color: "var(--bad)" }}>{run.failed_images} failed</span>
                </>
              )}
              {run.audit_goal && (
                <>
                  <br />
                  <span>Goal: {run.audit_goal}</span>
                </>
              )}
            </p>
          )}
        </div>
        <button type="button" className="btn sm" onClick={onClose}>
          Close
        </button>
      </div>

      {overridesLocked && (
        <div
          style={{
            padding: "8px 10px",
            borderRadius: 6,
            background: "var(--surface-2)",
            color: "var(--fg-mute)",
            fontSize: 12,
          }}
          data-testid="audit-overrides-locked"
        >
          {run?.overrides_locked_reason || "Overrides are locked because backfill has already run."}
        </div>
      )}

      {run && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }} role="group" aria-label="Filter verdicts">
          {(
            [
              ["all", `All (${allResults.length})`],
              ["keep", `Keep (${run.keep_count})`],
              ["drop", `Drop (${run.drop_count})`],
              ["flag_retag", `Flag (${run.flag_retag_count})`],
              ...(run.failed_images > 0
                ? ([["failed", `Failed (${run.failed_images})`]] as const)
                : []),
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`chip${filter === key ? " on" : ""}`}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
              data-testid={`audit-filter-${key}`}
            >
              {label}
            </button>
          ))}
        </div>
      )}

      {isLoading ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading visual audit results…</div>
      ) : error ? (
        <div style={{ fontSize: 13, color: "var(--bad)" }}>
          {apiErrorDetail(error, "Could not load visual audit results")}
        </div>
      ) : filtered.length === 0 ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>
          No audited images match this filter.
        </div>
      ) : (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
            gap: 10,
          }}
          data-testid="visual-audit-results"
        >
          {filtered.map((item) => {
            const isFailed = item.status === "failed";
            const eff = isFailed
              ? null
              : ((item.effective_verdict ?? item.verdict) as VisualAuditVerdict | null);
            const meta = eff ? (VERDICT_META[eff] ?? { label: eff, cls: "" }) : null;
            const overridden = !isFailed && !!item.human_override;
            const verdictAttr = isFailed ? "failed" : (eff ?? "unknown");
            return (
              <div
                key={item.image_id}
                className="card"
                data-testid={`audit-item-${item.image_id}`}
                data-verdict={verdictAttr}
                style={{
                  padding: 10,
                  display: "flex",
                  gap: 10,
                  alignItems: "flex-start",
                  background: "var(--surface-2)",
                }}
              >
                <img
                  src={imagesApi.thumbnailUrl(item.image_id)}
                  alt=""
                  style={{
                    width: 64,
                    height: 64,
                    objectFit: "cover",
                    borderRadius: 6,
                    flexShrink: 0,
                    background: "var(--surface-3)",
                  }}
                />
                <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 5 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    {isFailed ? (
                      <span className="badge bad">Failed</span>
                    ) : (
                      <>
                        {meta && <span className={`badge ${meta.cls}`}>{meta.label}</span>}
                        {overridden && (
                          <span className="badge info" title={`Model verdict was: ${item.verdict ?? "none"}`}>
                            overridden
                          </span>
                        )}
                      </>
                    )}
                  </div>
                  <div
                    style={{ fontSize: 12, color: isFailed ? "var(--bad)" : "var(--fg-mute)", overflowWrap: "anywhere" }}
                    data-testid="audit-item-reason"
                  >
                    {isFailed
                      ? item.error || "Audit failed for this image."
                      : item.reason || item.error || "No reason recorded."}
                  </div>
                  {!isFailed && !overridesLocked && (
                    <div style={{ display: "flex", gap: 4, flexWrap: "wrap", marginTop: 2 }}>
                      <button
                        type="button"
                        className={`btn sm ${eff === "keep" ? "primary" : "ghost"}`}
                        style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
                        disabled={override.isPending}
                        onClick={() => override.mutate({ image_id: item.image_id, verdict: "keep" })}
                        data-testid={`audit-override-keep-${item.image_id}`}
                      >
                        <CheckCircle2 size={11} /> Keep
                      </button>
                      <button
                        type="button"
                        className={`btn sm ${eff === "drop" ? "primary" : "ghost"}`}
                        style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
                        disabled={override.isPending}
                        onClick={() => override.mutate({ image_id: item.image_id, verdict: "drop" })}
                        data-testid={`audit-override-drop-${item.image_id}`}
                      >
                        <XCircle size={11} /> Drop
                      </button>
                      <button
                        type="button"
                        className={`btn sm ${eff === "flag_retag" ? "primary" : "ghost"}`}
                        style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
                        disabled={override.isPending}
                        onClick={() => override.mutate({ image_id: item.image_id, verdict: "flag_retag" })}
                        data-testid={`audit-override-flag-${item.image_id}`}
                      >
                        <Flag size={11} /> Flag
                      </button>
                      {overridden && (
                        <button
                          type="button"
                          className="btn sm ghost"
                          style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
                          disabled={override.isPending}
                          onClick={() => override.mutate({ image_id: item.image_id, verdict: null })}
                          title="Restore the model's original verdict"
                        >
                          <RotateCcw size={11} /> Reset
                        </button>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </ModalShell>
  );
}
