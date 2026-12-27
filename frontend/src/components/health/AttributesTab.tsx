import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  CheckSquare,
  Edit2,
  Play,
  Plus,
  Scale,
  Sparkles,
  Trash2,
} from "lucide-react";

import {
  attributeKeys,
  attributesApi,
  type AttributeAxis,
  type AttributeTagRun,
} from "../../api/attributes";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { encodeFilterLink } from "../../utils/filterLink";
import { apiErrorDetail } from "../../utils/apiError";
import { formatTimeAgo } from "../../utils/duration";
import ConfirmDialog from "../common/ConfirmDialog";
import AxisEditorModal from "./AxisEditorModal";
import BatchTaggerModal from "./BatchTaggerModal";
import CalibrationReviewModal from "./CalibrationReviewModal";
import QuotaSolverModal from "./QuotaSolverModal";
import ResumeTagRunModal from "./ResumeTagRunModal";

interface Props {
  datasetId: string;
}

export default function AttributesTab({ datasetId }: Props) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();

  const [axisA, setAxisA] = useState("");
  const [axisB, setAxisB] = useState("");
  const [editingAxis, setEditingAxis] = useState<AttributeAxis | null | "new">(null);
  const [deletingAxis, setDeletingAxis] = useState<AttributeAxis | null>(null);
  const [showTagger, setShowTagger] = useState(false);
  const [showQuota, setShowQuota] = useState(false);
  const [reviewingRunId, setReviewingRunId] = useState<string | null>(null);
  const [resumingRun, setResumingRun] = useState<AttributeTagRun | null>(null);
  const [deletingRun, setDeletingRun] = useState<AttributeTagRun | null>(null);

  const { data: axesData, isLoading } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId),
  });

  const axes = axesData?.axes ?? [];
  const totalImages = axesData?.total_images ?? 0;

  const effectiveAxisA = axisA && axes.some((a) => a.key === axisA) ? axisA : (axes[0]?.key ?? "");
  const effectiveAxisB =
    axisB && axes.some((a) => a.key === axisB) && axisB !== effectiveAxisA
      ? axisB
      : (axes.find((a) => a.key !== effectiveAxisA)?.key ?? "");

  const { data: summaryData } = useQuery({
    queryKey: attributeKeys.summary(datasetId, effectiveAxisA, effectiveAxisB),
    queryFn: () => attributesApi.summary(datasetId, effectiveAxisA, effectiveAxisB),
    enabled: Boolean(effectiveAxisA && effectiveAxisB),
  });

  const { data: tagRuns = [] } = useQuery({
    queryKey: attributeKeys.tagRuns(datasetId),
    queryFn: () => attributesApi.listTagRuns(datasetId),
  });

  const deleteAxis = useMutation({
    mutationFn: (axisId: string) => attributesApi.deleteAxis(datasetId, axisId),
    onSuccess: () => {
      invalidateAttributeScope(qc, datasetId);
      toast.success("Deleted attribute axis");
      setDeletingAxis(null);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not delete axis")),
  });

  const deleteRun = useMutation({
    mutationFn: (runId: string) => attributesApi.deleteTagRun(datasetId, runId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: attributeKeys.tagRuns(datasetId) });
      toast.success("Deleted tag run record");
      setDeletingRun(null);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not delete tag run")),
  });

  const openFilteredCell = (aKey: string, rowVal: string, bKey: string, colVal: string) => {
    const clauses = [
      rowVal === "__untagged__" ? { axis: aKey, op: "missing" as const } : { axis: aKey, op: "in" as const, values: [rowVal] },
      colVal === "__untagged__" ? { axis: bKey, op: "missing" as const } : { axis: bKey, op: "in" as const, values: [colVal] },
    ];
    const encoded = encodeFilterLink({
      label: `${aKey}=${rowVal === "__untagged__" ? "untagged" : rowVal} × ${bKey}=${colVal === "__untagged__" ? "untagged" : colVal}`,
      spec: { attr_filter: JSON.stringify(clauses) },
    });
    go(`/datasets/${datasetId}/gallery?filter=${encodeURIComponent(encoded)}`, {
      page: "gallery",
      datasetId,
      filter: encoded,
    });
  };

  const openAxisValue = (ax: AttributeAxis, valueKey: string) => {
    const encoded = encodeFilterLink({
      label: `${ax.display_name}: ${valueKey}`,
      spec: { attr_filter: JSON.stringify([{ axis: ax.key, op: "in", values: [valueKey] }]) },
    });
    go(`/datasets/${datasetId}/gallery?filter=${encodeURIComponent(encoded)}`, {
      page: "gallery",
      datasetId,
      filter: encoded,
    });
  };

  const crosstab = summaryData?.crosstab ?? null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }} data-testid="health-attributes-tab">
      {/* Action header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div style={{ fontSize: 13, color: "var(--fg-dim)" }}>
          Define dataset-scoped enum axes, run calibrated vision batch tagging, and solve balanced subsets.
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button
            type="button"
            className="btn sm primary"
            onClick={() => setEditingAxis("new")}
            data-testid="attr-new-axis-btn"
          >
            <Plus size={13} /> New axis
          </button>
          <button
            type="button"
            className="btn sm"
            disabled={axes.length === 0}
            onClick={() => setShowTagger(true)}
            data-testid="attr-batch-tag-btn"
          >
            <Sparkles size={13} /> Batch tag
          </button>
          <button
            type="button"
            className="btn sm"
            disabled={axes.length === 0}
            onClick={() => setShowQuota(true)}
            data-testid="attr-quota-solver-btn"
          >
            <Scale size={13} /> Quota solver
          </button>
        </div>
      </div>

      {/* Axes list */}
      {isLoading ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading attribute axes…</div>
      ) : axes.length === 0 ? (
        <div className="card" style={{ padding: 20, fontSize: 13, color: "var(--fg-dim)" }} data-testid="attr-empty-state">
          No attribute axes yet. Click <strong>New axis</strong> to add your first axis (for example, <code>subject_type</code> or <code>camera_angle</code>).
        </div>
      ) : (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(340px, 1fr))", gap: 12 }}>
          {axes.map((ax) => {
            const pct = totalImages > 0 ? Math.round((ax.tagged_count / totalImages) * 100) : 0;
            return (
              <div
                key={ax.id}
                className="card"
                style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}
                data-testid={`attr-axis-card-${ax.key}`}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <strong style={{ fontSize: 14 }}>{ax.display_name}</strong>
                      <span className="badge" style={{ fontSize: 10.5 }}>{ax.kind}</span>
                    </div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--fg-mute)", marginTop: 2 }}>
                      {ax.key} · {ax.tagged_count}/{totalImages} tagged ({pct}%)
                      {ax.stale_count > 0 && (
                        <span style={{ color: "var(--warn)", marginLeft: 6 }}>· {ax.stale_count} stale</span>
                      )}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 4 }}>
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label={`Edit ${ax.display_name}`}
                      onClick={() => setEditingAxis(ax)}
                      data-testid={`attr-edit-axis-${ax.key}`}
                    >
                      <Edit2 size={13} />
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label={`Delete ${ax.display_name}`}
                      onClick={() => setDeletingAxis(ax)}
                      data-testid={`attr-delete-axis-${ax.key}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>

                <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                  {ax.allowed_values.map((v) => {
                    const count = ax.value_counts[v.key] ?? 0;
                    return (
                      <button
                        key={v.key}
                        type="button"
                        className="btn sm"
                        style={{ fontSize: 11, padding: "2px 7px", height: "auto" }}
                        onClick={() => openAxisValue(ax, v.key)}
                        title={`Open ${count} images with ${ax.key}=${v.key} in Gallery`}
                      >
                        {v.label || v.key}
                        <span style={{ opacity: 0.7, marginLeft: 4 }}>{count}</span>
                      </button>
                    );
                  })}
                </div>

                {ax.rubric && (
                  <p style={{ margin: 0, fontSize: 11.5, color: "var(--fg-mute)", lineHeight: 1.4 }}>
                    {ax.rubric}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* 2-axis cross-tab matrix */}
      {axes.length >= 2 && (
        <div className="card" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }} data-testid="attr-crosstab-card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
            <strong style={{ fontSize: 13.5 }}>2-axis cross-tab (click a cell to open in Gallery)</strong>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <select
                className="input"
                aria-label="Cross-tab row axis"
                value={effectiveAxisA}
                onChange={(e) => setAxisA(e.target.value)}
                style={{ width: "auto" }}
                data-testid="crosstab-axis-a"
              >
                {axes.map((a) => (
                  <option key={a.id} value={a.key}>{a.display_name}</option>
                ))}
              </select>
              <span style={{ color: "var(--fg-mute)", fontSize: 12 }}>×</span>
              <select
                className="input"
                aria-label="Cross-tab column axis"
                value={effectiveAxisB}
                onChange={(e) => setAxisB(e.target.value)}
                style={{ width: "auto" }}
                data-testid="crosstab-axis-b"
              >
                {axes.filter((a) => a.key !== effectiveAxisA).map((a) => (
                  <option key={a.id} value={a.key}>{a.display_name}</option>
                ))}
              </select>
            </div>
          </div>

          {crosstab && (
            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--line)" }}>
                    <th style={{ textAlign: "left", padding: "5px 8px", color: "var(--fg-mute)" }}>
                      {crosstab.axis_a} \ {crosstab.axis_b}
                    </th>
                    {crosstab.col_keys.map((ck) => (
                      <th key={ck} style={{ textAlign: "right", padding: "5px 8px", color: "var(--fg-mute)" }}>
                        {ck === "__untagged__" ? "(untagged)" : ck}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {crosstab.row_keys.map((rk) => (
                    <tr key={rk} style={{ borderBottom: "1px solid var(--line)" }}>
                      <td style={{ padding: "5px 8px", fontWeight: 500 }}>
                        {rk === "__untagged__" ? "(untagged)" : rk}
                      </td>
                      {crosstab.col_keys.map((ck) => {
                        const cnt = crosstab.matrix[rk]?.[ck] ?? 0;
                        return (
                          <td key={ck} style={{ textAlign: "right", padding: "5px 8px" }}>
                            {cnt > 0 ? (
                              <button
                                type="button"
                                className="btn ghost sm mono"
                                style={{ padding: "1px 6px", height: "auto", fontSize: 12 }}
                                onClick={() => openFilteredCell(crosstab.axis_a, rk, crosstab.axis_b, ck)}
                                data-testid={`crosstab-cell-${rk}-${ck}`}
                              >
                                {cnt}
                              </button>
                            ) : (
                              <span style={{ color: "var(--fg-mute)" }}>0</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Tag runs history */}
      {tagRuns.length > 0 && (
        <div className="card" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }} data-testid="attr-tag-runs-card">
          <strong style={{ fontSize: 13.5 }}>Batch tag runs</strong>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {tagRuns.map((run: AttributeTagRun) => (
              <div
                key={run.id}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: 8,
                  padding: "8px 10px",
                  border: "1px solid var(--line)",
                  borderRadius: 6,
                  fontSize: 12,
                }}
                data-testid={`attr-tag-run-${run.id}`}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span className="badge info" style={{ fontSize: 10.5 }}>{run.status}</span>
                    <strong>{run.model}</strong>
                    <span style={{ color: "var(--fg-mute)" }}>
                      ({run.mode} · {run.batch_mode})
                    </span>
                    <span style={{ color: "var(--fg-mute)" }}>· {formatTimeAgo(run.updated_at)}</span>
                  </div>
                  <div style={{ color: "var(--fg-dim)", fontSize: 11.5 }}>
                    Tagged {run.tagged_images}/{run.total_images}
                    {run.failed_images > 0 && ` · ${run.failed_images} failed`}
                    {run.reviewed_count > 0 && ` · ${run.reviewed_count} reviewed`}
                    {" · "}Tokens: {(run.tokens_in + run.tokens_out).toLocaleString()}
                  </div>
                  {run.error && <div style={{ color: "var(--bad)", fontSize: 11.5 }}>{run.error}</div>}
                </div>

                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {(run.mode === "calibration" || run.status === "calibration_ready") && (
                    <button
                      type="button"
                      className="btn sm"
                      onClick={() => setReviewingRunId(run.id)}
                      data-testid={`attr-review-cal-${run.id}`}
                    >
                      <CheckSquare size={12} /> Review calibration
                    </button>
                  )}
                  {!run.running && (
                    <button
                      type="button"
                      className="btn sm"
                      onClick={() => setResumingRun(run)}
                      data-testid={`attr-resume-run-${run.id}`}
                    >
                      <Play size={12} /> {run.status === "calibration_ready" ? "Promote to full" : "Resume"}
                    </button>
                  )}
                  {!run.running && (
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label="Delete tag run"
                      onClick={() => setDeletingRun(run)}
                      data-testid={`attr-delete-run-${run.id}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {editingAxis !== null && (
        <AxisEditorModal
          datasetId={datasetId}
          axis={editingAxis === "new" ? null : editingAxis}
          onClose={() => setEditingAxis(null)}
        />
      )}

      {showTagger && (
        <BatchTaggerModal
          datasetId={datasetId}
          axes={axes}
          onClose={() => setShowTagger(false)}
        />
      )}

      {showQuota && (
        <QuotaSolverModal
          datasetId={datasetId}
          axes={axes}
          totalImages={totalImages}
          onClose={() => setShowQuota(false)}
        />
      )}

      {reviewingRunId && (
        <CalibrationReviewModal
          datasetId={datasetId}
          runId={reviewingRunId}
          onClose={() => setReviewingRunId(null)}
        />
      )}

      {resumingRun && (
        <ResumeTagRunModal
          datasetId={datasetId}
          runId={resumingRun.id}
          initialPromoting={resumingRun.status === "calibration_ready"}
          modelName={resumingRun.model}
          onClose={() => setResumingRun(null)}
        />
      )}

      {deletingRun && (
        <ConfirmDialog
          title={`Delete tag run (${deletingRun.model})?`}
          message="Deleting this tag run removes its calibration review results and corrections. Attribute tags already applied to images are kept."
          confirmLabel="Delete tag run"
          danger
          onConfirm={() => deleteRun.mutate(deletingRun.id)}
          onCancel={() => setDeletingRun(null)}
        />
      )}

      {deletingAxis && (
        <ConfirmDialog
          title={`Delete axis "${deletingAxis.display_name}"?`}
          message={`This permanently removes the axis and all ${deletingAxis.tagged_count} image assignments on it.`}
          confirmLabel="Delete axis"
          danger
          onConfirm={() => deleteAxis.mutate(deletingAxis.id)}
          onCancel={() => setDeletingAxis(null)}
        />
      )}
    </div>
  );
}
