import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { qualityApi, type ReflagCheckKey, type ReflagCheckPreview } from "../../api/quality";
import { invalidateDatasetContentScope } from "../../constants/queryKeys";
import { apiErrorDetail } from "../../utils/apiError";
import { formatReflagSuccessMessage } from "../../utils/reflagToast";
import ModalShell from "../common/ModalShell";

function formatPreviousThreshold(c: Pick<ReflagCheckPreview, "recorded_min" | "recorded_max" | "has_legacy">): string {
  if (c.recorded_min === null || c.recorded_max === null) return "earlier threshold";
  const same = Math.abs(c.recorded_min - c.recorded_max) <= 1e-9;
  if (same && !c.has_legacy) return String(c.recorded_min);
  if (same) return `${c.recorded_min} and earlier`;
  return `${c.recorded_min}–${c.recorded_max}${c.has_legacy ? " and earlier" : ""}`;
}

/** Confirmation dialog for re-flagging one dataset from stored scores (Decision 25 Step 15).
 *  Fetches a live preview of before/after counts, pins the previewed thresholds on submit,
 *  and lets the user toggle whether to take a snapshot first (never mandatory). */
export default function ReflagModal({
  datasetId,
  datasetName,
  checks,
  onClose,
}: {
  datasetId: string;
  datasetName?: string;
  /** Checks to preview and re-flag; undefined covers all five checks. */
  checks?: ReflagCheckKey[];
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const [takeSnapshot, setTakeSnapshot] = useState<boolean | null>(null);

  const { data: preview, isLoading, error, refetch } = useQuery({
    queryKey: ["quality", "reflag-preview", datasetId, checks ?? "all"],
    queryFn: () => qualityApi.previewReflag(datasetId, checks),
    staleTime: 0,
    gcTime: 0,
  });

  const effectiveTakeSnapshot = preview?.can_snapshot ? (takeSnapshot ?? preview.default_take_snapshot) : false;

  const mutation = useMutation({
    mutationFn: () => {
      if (!preview) throw new Error("Preview not loaded");
      const expected: Record<string, number> = {};
      for (const c of preview.checks) {
        expected[c.setting_key] = c.current_threshold;
      }
      return qualityApi.reflag({
        dataset_id: datasetId,
        checks: preview.checks.map((c) => c.check),
        expected_thresholds: expected,
        take_snapshot: effectiveTakeSnapshot,
      });
    },
    onSuccess: (res) => {
      if (res.job_id) {
        toast.success("Re-flag job started");
        onClose();
        return;
      }
      invalidateDatasetContentScope(qc, datasetId);
      qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
      qc.invalidateQueries({ queryKey: ["export-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      qc.invalidateQueries({ queryKey: ["chat-action-preview"] });
      if (res.snapshot_taken) {
        qc.invalidateQueries({ queryKey: ["versions", datasetId] });
        qc.invalidateQueries({ queryKey: ["branches", datasetId] });
      }
      toast.success(formatReflagSuccessMessage(res.updated_images, res.changed_images));
      onClose();
    },
    onError: (err) => {
      toast.error(apiErrorDetail(err, "Could not re-flag from stored scores"));
      // Refetch preview in case a threshold or job state changed between preview and confirm.
      refetch();
    },
  });

  const shownChecks = preview
    ? (checks ? preview.checks : preview.checks.filter((c) => c.outdated_count > 0 || c.changed_count > 0))
    : [];
  const hasRejectsDiff = shownChecks.some(
    (c) => c.before_count !== c.before_outside_rejects || c.after_count !== c.after_outside_rejects,
  );
  const blocked = !preview || preview.refusals.length > 0 || preview.total_images_to_update === 0;

  return (
    <ModalShell label="Re-flag from stored scores" onClose={onClose} style={{ maxWidth: 520, width: "92vw" }}>
      <h3>Re-flag from stored scores</h3>
      <p style={{ marginTop: 4 }}>
        Updates quality flags for <strong>{datasetName || "this dataset"}</strong> only, using already-saved scores.
        No models will run, and duplicate groups are left unchanged.
      </p>

      {isLoading ? (
        <div style={{ padding: "18px 0", fontSize: 13, color: "var(--fg-mute)" }}>Calculating counts…</div>
      ) : error ? (
        <div style={{ padding: "12px 0", fontSize: 13, color: "var(--bad)" }}>
          {apiErrorDetail(error, "Could not load re-flag preview")}
        </div>
      ) : preview ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 12, marginBottom: 16 }}>
          {shownChecks.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>
              All scored images already match the current thresholds.
            </div>
          ) : (
            <div style={{ border: "1px solid var(--line)", borderRadius: 6, overflow: "hidden" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                <thead>
                  <tr style={{ background: "var(--bg-elev)", color: "var(--fg-mute)", textAlign: "left" }}>
                    <th style={{ padding: "7px 10px", fontWeight: 500 }}>Check</th>
                    <th style={{ padding: "7px 10px", fontWeight: 500 }}>Threshold</th>
                    <th style={{ padding: "7px 10px", fontWeight: 500, textAlign: "right" }}>Before → After</th>
                  </tr>
                </thead>
                <tbody>
                  {shownChecks.map((c) => (
                    <tr key={c.check} style={{ borderTop: "1px solid var(--line)" }}>
                      <td style={{ padding: "7px 10px", fontWeight: 500 }}>{c.label}</td>
                      <td className="mono" style={{ padding: "7px 10px", fontSize: 12, color: "var(--fg-dim)" }}>
                        {formatPreviousThreshold(c)} → {c.current_threshold}
                      </td>
                      <td className="mono" style={{ padding: "7px 10px", textAlign: "right", fontSize: 12 }}>
                        <span>{c.before_outside_rejects.toLocaleString()}</span>
                        {" → "}
                        <strong>{c.after_outside_rejects.toLocaleString()}</strong>
                        <span style={{ color: "var(--fg-mute)", marginLeft: 6 }}>
                          ({c.changed_count.toLocaleString()} {c.changed_count === 1 ? "change" : "changes"})
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {hasRejectsDiff && (
            <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>
              Counts match Health (excluding <code>rejects/</code>); flagged images inside{" "}
              <code>rejects/</code> are updated too.
            </div>
          )}

          {preview.skipped_stale_count > 0 && (
            <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>
              {preview.skipped_stale_count.toLocaleString()}{" "}
              {preview.skipped_stale_count === 1 ? "image with stale scores" : "images with stale scores"}{" "}
              will be skipped (re-score them instead).
            </div>
          )}

          {preview.can_snapshot ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 12.5, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={effectiveTakeSnapshot}
                  onChange={(e) => setTakeSnapshot(e.target.checked)}
                />
                Take a snapshot first ({preview.versioning_mode} mode)
              </label>
              <span style={{ fontSize: 11.5, color: "var(--fg-dim)", paddingLeft: 22 }}>
                {effectiveTakeSnapshot
                  ? "Saves the current flags on Versions so you can restore them later."
                  : "No snapshot will be created; existing flags will be overwritten directly."}
              </span>
            </div>
          ) : (
            <div style={{ fontSize: 12, color: "var(--fg-dim)" }}>
              Versioning is off, so no snapshot will be taken. Turn versioning on in Settings if you want a backup first.
            </div>
          )}

          {preview.refusals.length > 0 && (
            <div style={{ fontSize: 12.5, color: "var(--bad)", display: "flex", flexDirection: "column", gap: 4 }}>
              {preview.refusals.map((msg, idx) => (
                <div key={idx}>{msg}</div>
              ))}
            </div>
          )}
        </div>
      ) : null}

      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <button className="btn ghost" onClick={onClose} disabled={mutation.isPending}>Cancel</button>
        <button
          className="btn primary"
          onClick={() => mutation.mutate()}
          disabled={blocked || mutation.isPending}
        >
          {mutation.isPending ? "Re-flagging…" : "Re-flag now"}
        </button>
      </div>
    </ModalShell>
  );
}
