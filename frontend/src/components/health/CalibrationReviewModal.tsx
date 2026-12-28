import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { CheckCircle2, Play } from "lucide-react";

import {
  attributeKeys,
  attributesApi,
  type CalibrationItem,
  type CalibrationReviewOut,
} from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import ModalShell from "../common/ModalShell";
import { apiErrorDetail } from "../../utils/apiError";
import ResumeTagRunModal from "./ResumeTagRunModal";

interface Props {
  datasetId: string;
  runId: string;
  onClose: () => void;
  /** When opened from an Analyst Plan Card, promoting resumes the owning plan instead of
   *  starting a detached tag run. */
  onPromote?: () => void;
  /** When set, disables Promote and displays the reason inline (e.g. plan token cap reached). */
  promoteBlockedReason?: string | null;
}

function readValues(obj: Record<string, unknown> | null | undefined, axisKey: string): string[] {
  if (!obj) return [];
  const raw = obj[axisKey];
  if (typeof raw === "string") return raw ? [raw] : [];
  if (Array.isArray(raw)) return raw.filter((x): x is string => typeof x === "string" && x.length > 0);
  return [];
}

/** 30-image calibration review & click-to-correct disagreement matrix modal. */
export default function CalibrationReviewModal({
  datasetId,
  runId,
  onClose,
  onPromote,
  promoteBlockedReason,
}: Props) {
  const qc = useQueryClient();
  const [showPromoteModal, setShowPromoteModal] = useState(false);
  const { data, isLoading, error } = useQuery({
    queryKey: attributeKeys.calibration(datasetId, runId),
    queryFn: () => attributesApi.getCalibration(datasetId, runId),
  });

  const correct = useMutation({
    mutationFn: (vars: { image_id: string; corrections: Record<string, unknown> }) =>
      attributesApi.correctCalibration(datasetId, runId, {
        image_id: vars.image_id,
        corrections: vars.corrections,
        apply_to_image: true,
      }),
    onSuccess: (updated: CalibrationReviewOut) => {
      qc.setQueryData(attributeKeys.calibration(datasetId, runId), updated);
      invalidateAttributeScope(qc, datasetId);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save correction")),
  });

  const handleToggleCorrection = (
    item: CalibrationItem,
    axis: CalibrationReviewOut["axes_snapshot"][number],
    valueKey: string,
  ) => {
    const base: Record<string, unknown> = { ...(item.human_corrected ?? item.predicted ?? {}) };
    const cur = readValues(item.human_corrected ?? item.predicted, axis.key);
    if (axis.kind === "single") {
      base[axis.key] = valueKey;
    } else {
      base[axis.key] = cur.includes(valueKey) ? cur.filter((k) => k !== valueKey) : [...cur, valueKey];
    }
    // Strip internal keys like `_pixel_tag` if present.
    delete base._pixel_tag;
    delete base.uncertain;
    correct.mutate({ image_id: item.image_id, corrections: base });
  };

  const handleConfirmPredicted = (item: CalibrationItem) => {
    const base: Record<string, unknown> = { ...(item.predicted ?? {}) };
    delete base._pixel_tag;
    delete base.uncertain;
    correct.mutate({ image_id: item.image_id, corrections: base });
  };

  const disagree = data?.disagreement;

  return (
    <>
    <ModalShell
      onClose={onClose}
      label="Calibration review"
      className="card"
      style={{ width: 920, maxWidth: "96vw", maxHeight: "90vh", overflowY: "auto", padding: 20, display: "flex", flexDirection: "column", gap: 16 }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div>
          <h3 style={{ margin: 0, fontSize: 15 }}>Calibration review &amp; disagreement matrix</h3>
          {disagree && (
            <p style={{ margin: "2px 0 0", fontSize: 12, color: "var(--fg-dim)" }}>
              Reviewed {disagree.reviewed_count} of {disagree.total_results} sample images
              {disagree.overall_agreement_rate != null && (
                <> · Overall agreement: <strong>{Math.round(disagree.overall_agreement_rate * 100)}%</strong></>
              )}
            </p>
          )}
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {data?.status === "calibration_ready" && (
            <button
              type="button"
              className="btn sm primary"
              disabled={Boolean(promoteBlockedReason)}
              title={promoteBlockedReason ?? undefined}
              onClick={() => {
                if (onPromote) {
                  onPromote();
                } else {
                  setShowPromoteModal(true);
                }
              }}
              data-testid="calibration-promote-btn"
            >
              <Play size={12} /> Promote to full run
            </button>
          )}
          <button type="button" className="btn sm" onClick={onClose}>
            Close
          </button>
        </div>
      </div>

      {data?.status === "calibration_ready" && promoteBlockedReason && (
        <div
          style={{
            padding: "8px 10px",
            borderRadius: 6,
            background: "var(--surface-2)",
            color: "var(--warn)",
            fontSize: 12,
          }}
          data-testid="calibration-promote-blocked"
        >
          {promoteBlockedReason}
        </div>
      )}

      {isLoading ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading calibration sample…</div>
      ) : error ? (
        <div style={{ fontSize: 13, color: "var(--bad)" }}>{apiErrorDetail(error, "Could not load calibration review")}</div>
      ) : data && (
        <>
          {/* Per-axis disagreement matrix */}
          {Object.keys(data.disagreement.per_axis).length > 0 && (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 10 }} data-testid="calibration-disagreement-matrix">
              {Object.entries(data.disagreement.per_axis).map(([axKey, stats]) => (
                <div key={axKey} className="card" style={{ padding: 10, fontSize: 12 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                    <strong>{axKey}</strong>
                    <span>
                      {stats.agreement_rate != null ? `${Math.round(stats.agreement_rate * 100)}%` : "—"} ({stats.agreed}/{stats.reviewed})
                    </span>
                  </div>
                  {stats.kind === "single" && Object.keys(stats.confusion).length > 0 ? (
                    <div style={{ overflowX: "auto" }}>
                      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11 }}>
                        <thead>
                          <tr>
                            <th style={{ textAlign: "left", padding: "2px 4px", color: "var(--fg-mute)" }}>Pred \ Human</th>
                            {stats.allowed_keys.map((k) => (
                              <th key={k} style={{ textAlign: "right", padding: "2px 4px", color: "var(--fg-mute)" }}>{k}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(stats.confusion).map(([predKey, row]) => (
                            <tr key={predKey}>
                              <td style={{ padding: "2px 4px", fontWeight: 500 }}>{predKey}</td>
                              {stats.allowed_keys.map((hk) => {
                                const c = row[hk] ?? 0;
                                return (
                                  <td
                                    key={hk}
                                    style={{
                                      textAlign: "right",
                                      padding: "2px 4px",
                                      color: c === 0 ? "var(--fg-mute)" : predKey === hk ? "var(--good)" : "var(--bad)",
                                    }}
                                  >
                                    {c}
                                  </td>
                                );
                              })}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : stats.kind === "multi" && Object.keys(stats.per_value).length > 0 ? (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, fontSize: 11 }}>
                      {Object.entries(stats.per_value).map(([vk, m]) => (
                        <span key={vk} className="badge" style={{ fontSize: 10.5 }}>
                          {vk}: TP {m.tp ?? 0} / FP {m.fp ?? 0} / FN {m.fn ?? 0}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <span style={{ color: "var(--fg-mute)", fontSize: 11 }}>Click values below to review and populate the matrix.</span>
                  )}
                </div>
              ))}
            </div>
          )}

          {/* Calibration items */}
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {data.items.map((item) => {
              const reviewed = item.human_corrected != null;
              return (
                <div
                  key={item.image_id}
                  className="card"
                  style={{ padding: 10, display: "flex", gap: 12, alignItems: "flex-start" }}
                  data-testid={`calibration-item-${item.image_id}`}
                >
                  <img
                    src={`/api/v1/images/${item.image_id}/thumbnail`}
                    alt={item.filename}
                    style={{ width: 72, height: 72, objectFit: "cover", borderRadius: 6, flexShrink: 0, background: "var(--bg-2)" }}
                  />
                  <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <span className="mono" style={{ fontSize: 12, overflow: "hidden", textOverflow: "ellipsis" }}>
                        {item.filename}
                      </span>
                      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        {item.uncertain && <span className="badge warn" style={{ fontSize: 10 }}>uncertain</span>}
                        {reviewed ? (
                          <span className="badge good" style={{ fontSize: 10 }}>
                            <CheckCircle2 size={10} /> reviewed
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="btn sm"
                            style={{ fontSize: 11, padding: "1px 7px", height: "auto" }}
                            disabled={correct.isPending || !item.predicted}
                            onClick={() => handleConfirmPredicted(item)}
                            data-testid={`calibration-confirm-${item.image_id}`}
                          >
                            Confirm AI
                          </button>
                        )}
                      </div>
                    </div>

                    {item.error && (
                      <div style={{ fontSize: 11.5, color: "var(--bad)" }}>{item.error}</div>
                    )}

                    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                      {data.axes_snapshot.map((ax) => {
                        const predVals = readValues(item.predicted, ax.key);
                        const activeVals = readValues(item.human_corrected ?? item.predicted, ax.key);
                        return (
                          <div key={ax.key} style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <span style={{ fontSize: 11.5, color: "var(--fg-dim)", minWidth: 90 }}>
                              {ax.display_name}:
                            </span>
                            {ax.allowed_values.map((v) => {
                              const isSel = activeVals.includes(v.key);
                              const isPred = predVals.includes(v.key);
                              return (
                                <button
                                  key={v.key}
                                  type="button"
                                  disabled={correct.isPending}
                                  className={isSel ? "btn sm primary" : "btn sm"}
                                  style={{ fontSize: 11, padding: "1px 7px", height: "auto" }}
                                  onClick={() => handleToggleCorrection(item, ax, v.key)}
                                  title={isPred ? "Model predicted this value" : "Click to correct"}
                                  data-testid={`cal-${item.image_id}-${ax.key}-${v.key}`}
                                >
                                  {v.label || v.key}
                                  {isPred && !isSel ? " (AI)" : ""}
                                </button>
                              );
                            })}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
    </ModalShell>
    {showPromoteModal && (
      <ResumeTagRunModal
        datasetId={datasetId}
        runId={runId}
        initialPromoting
        onClose={() => setShowPromoteModal(false)}
        onResumed={onClose}
      />
    )}
    </>
  );
}
