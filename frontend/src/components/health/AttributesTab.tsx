import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  ArrowLeftRight,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Edit2,
  MessageSquare,
  Pause,
  Play,
  Plus,
  Scale,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";

import {
  attributeKeys,
  attributesApi,
  type AttributeAxis,
  type AttributeTagRun,
} from "../../api/attributes";
import { jobsApi } from "../../api/jobs";
import { invalidateAttributeScope } from "../../constants/queryKeys";
import { useOpenChatBeside } from "../../hooks/useOpenChatBeside";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { useJobStore } from "../../store/jobStore";
import { encodeFilterLink } from "../../utils/filterLink";
import { apiErrorDetail } from "../../utils/apiError";
import { formatTimeAgo } from "../../utils/duration";
import ConfirmDialog from "../common/ConfirmDialog";
import NumberField from "../common/NumberField";
import AxisEditorModal from "./AxisEditorModal";
import BatchTaggerModal from "./BatchTaggerModal";
import CalibrationReviewModal from "./CalibrationReviewModal";
import QuotaSolverModal from "./QuotaSolverModal";
import ResumeTagRunModal from "./ResumeTagRunModal";

interface Props {
  datasetId: string;
}

type AxesFilter = "all" | "single" | "multi" | "stale";
type AxesView = "cards" | "table";

interface TaggerLaunchConfig {
  scopeSpec?: Record<string, unknown> | null;
  scopeLabel?: string;
  initialAxisIds?: string[];
}

const ATTENTION_STATUSES = new Set([
  "calibrating",
  "running",
  "calibration_ready",
  "paused_budget",
  "paused_error",
]);

function isAttentionRun(run: AttributeTagRun): boolean {
  return run.running || ATTENTION_STATUSES.has(run.status);
}

export default function AttributesTab({ datasetId }: Props) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();
  const openChatBeside = useOpenChatBeside();

  // Panel collapse states (null = follow data-driven default).
  const [axesOpen, setAxesOpen] = useState(true);
  const [crosstabOpenOverride, setCrosstabOpenOverride] = useState<boolean | null>(null);
  const [runsOpenOverride, setRunsOpenOverride] = useState<boolean | null>(null);

  // Panel 1: Structured Axes controls
  const [axesSearch, setAxesSearch] = useState("");
  const [axesFilter, setAxesFilter] = useState<AxesFilter>("all");
  const [axesView, setAxesView] = useState<AxesView>("cards");

  // Panel 2: Cross-Axis Coverage Matrix controls
  const [axisA, setAxisA] = useState("");
  const [axisB, setAxisB] = useState("");
  const [shadingOn, setShadingOn] = useState(true);
  const [targetOverride, setTargetOverride] = useState<number | null>(null);
  const [shortfallsOnly, setShortfallsOnly] = useState(false);

  // Panel 3: Batch Tag & Calibration History controls
  const [showAllRuns, setShowAllRuns] = useState(false);

  // Modals & confirmations
  const [editingAxis, setEditingAxis] = useState<AttributeAxis | null | "new">(null);
  const [deletingAxis, setDeletingAxis] = useState<AttributeAxis | null>(null);
  const [taggerConfig, setTaggerConfig] = useState<TaggerLaunchConfig | null>(null);
  const [showQuota, setShowQuota] = useState(false);
  const [reviewingRunId, setReviewingRunId] = useState<string | null>(null);
  const [resumingRun, setResumingRun] = useState<AttributeTagRun | null>(null);
  const [deletingRun, setDeletingRun] = useState<AttributeTagRun | null>(null);
  const [pausingJobIds, setPausingJobIds] = useState<Record<string, boolean>>({});

  const hasActiveTagJob = useJobStore((s) =>
    [...s.activeJobs.values()].some(
      (j) =>
        (j.status === "running" || j.status === "pending") &&
        j.job_type === "attribute_tag" &&
        j.dataset_id === datasetId,
    ),
  );

  const runsLimit = showAllRuns ? 100 : 25;
  const { data: tagRuns = [] } = useQuery({
    queryKey: [...attributeKeys.tagRuns(datasetId), runsLimit],
    queryFn: () => attributesApi.listTagRuns(datasetId, runsLimit),
    placeholderData: (prev) => prev,
    refetchInterval: (q) =>
      hasActiveTagJob || q.state.data?.some((r) => r.running) ? 5_000 : false,
  });

  const liveRefetchInterval =
    hasActiveTagJob || tagRuns.some((r) => r.running) ? 5_000 : false;

  const { data: axesData, isLoading } = useQuery({
    queryKey: attributeKeys.axes(datasetId),
    queryFn: () => attributesApi.listAxes(datasetId),
    refetchInterval: liveRefetchInterval,
  });

  const axes = useMemo(() => axesData?.axes ?? [], [axesData]);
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
    refetchInterval: liveRefetchInterval,
  });

  const crosstabOpen = crosstabOpenOverride ?? (axes.length >= 2);
  const runsOpen = runsOpenOverride ?? (tagRuns.length > 0);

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
    const isUntagged = valueKey === "__untagged__";
    const encoded = encodeFilterLink({
      label: `${ax.display_name}: ${isUntagged ? "untagged" : valueKey}`,
      spec: {
        attr_filter: JSON.stringify([
          isUntagged
            ? { axis: ax.key, op: "missing" as const }
            : { axis: ax.key, op: "in" as const, values: [valueKey] },
        ]),
      },
    });
    go(`/datasets/${datasetId}/gallery?filter=${encodeURIComponent(encoded)}`, {
      page: "gallery",
      datasetId,
      filter: encoded,
    });
  };

  const openStaleTaggerForAxis = (ax: AttributeAxis) => {
    setTaggerConfig({
      scopeSpec: { attr_stale: true, attr_filter: JSON.stringify([{ axis: ax.key, op: "present" }]) },
      scopeLabel: `Stale attributes on ${ax.display_name}`,
      initialAxisIds: [ax.id],
    });
  };

  const filteredAxes = useMemo(() => {
    const q = axesSearch.trim().toLowerCase();
    return axes.filter((ax) => {
      if (axesFilter === "single" && ax.kind !== "single") return false;
      if (axesFilter === "multi" && ax.kind !== "multi") return false;
      if (axesFilter === "stale" && ax.stale_count <= 0) return false;
      if (!q) return true;
      if (ax.display_name.toLowerCase().includes(q)) return true;
      if (ax.key.toLowerCase().includes(q)) return true;
      if (ax.rubric && ax.rubric.toLowerCase().includes(q)) return true;
      return ax.allowed_values.some(
        (v) =>
          v.key.toLowerCase().includes(q) ||
          v.label.toLowerCase().includes(q) ||
          v.desc.toLowerCase().includes(q),
      );
    });
  }, [axes, axesSearch, axesFilter]);

  const crosstab = summaryData?.crosstab ?? null;
  const summaryAxes = summaryData?.axes ?? axes;
  const crosstabAxisA = crosstab ? summaryAxes.find((a) => a.key === crosstab.axis_a) ?? null : null;
  const crosstabAxisB = crosstab ? summaryAxes.find((a) => a.key === crosstab.axis_b) ?? null : null;
  const crosstabHasMulti = crosstabAxisA?.kind === "multi" || crosstabAxisB?.kind === "multi";
  const rowTotal = (rk: string): number => {
    if (crosstabAxisA) {
      return rk === "__untagged__" ? crosstabAxisA.untagged_count : (crosstabAxisA.value_counts[rk] ?? 0);
    }
    return crosstab ? crosstab.col_keys.reduce((s, ck) => s + (crosstab.matrix[rk]?.[ck] ?? 0), 0) : 0;
  };
  const colTotal = (ck: string): number => {
    if (crosstabAxisB) {
      return ck === "__untagged__" ? crosstabAxisB.untagged_count : (crosstabAxisB.value_counts[ck] ?? 0);
    }
    return crosstab ? crosstab.row_keys.reduce((s, rk) => s + (crosstab.matrix[rk]?.[ck] ?? 0), 0) : 0;
  };

  const valueRowCount = crosstab
    ? crosstab.row_keys.filter((k) => k !== "__untagged__").length
    : 1;
  const valueColCount = crosstab
    ? crosstab.col_keys.filter((k) => k !== "__untagged__").length
    : 1;
  const defaultCellTarget = Math.max(
    1,
    Math.ceil(totalImages / Math.max(1, valueRowCount * valueColCount)),
  );
  const effectiveTarget = targetOverride ?? defaultCellTarget;

  const { visibleRows, visibleCols, shortfallHiddenCount } = useMemo(() => {
    if (!crosstab) {
      return { visibleRows: [] as string[], visibleCols: [] as string[], shortfallHiddenCount: 0 };
    }
    if (!shortfallsOnly) {
      return {
        visibleRows: crosstab.row_keys,
        visibleCols: crosstab.col_keys,
        shortfallHiddenCount: 0,
      };
    }
    const valRows = crosstab.row_keys.filter((k) => k !== "__untagged__");
    const valCols = crosstab.col_keys.filter((k) => k !== "__untagged__");
    const rowHasShortfall = (rk: string) =>
      valCols.some((ck) => (crosstab.matrix[rk]?.[ck] ?? 0) < effectiveTarget);
    const colHasShortfall = (ck: string) =>
      valRows.some((rk) => (crosstab.matrix[rk]?.[ck] ?? 0) < effectiveTarget);

    const rows = crosstab.row_keys.filter((rk) => rk === "__untagged__" || rowHasShortfall(rk));
    const cols = crosstab.col_keys.filter((ck) => ck === "__untagged__" || colHasShortfall(ck));
    const hidden =
      (crosstab.row_keys.length - rows.length) + (crosstab.col_keys.length - cols.length);
    return { visibleRows: rows, visibleCols: cols, shortfallHiddenCount: hidden };
  }, [crosstab, shortfallsOnly, effectiveTarget]);

  const { attentionRuns, historicalRuns, visibleHistorical } = useMemo(() => {
    const attention = tagRuns.filter(isAttentionRun);
    const historical = tagRuns.filter((r) => !isAttentionRun(r));
    return {
      attentionRuns: attention,
      historicalRuns: historical,
      visibleHistorical: showAllRuns ? historical : historical.slice(0, 5),
    };
  }, [tagRuns, showAllRuns]);

  const canExpandRuns = historicalRuns.length > 5 || (!showAllRuns && tagRuns.length >= 25);

  const pauseRun = async (run: AttributeTagRun) => {
    const jobId = run.last_job_id;
    if (!jobId || pausingJobIds[jobId]) return;
    setPausingJobIds((prev) => ({ ...prev, [jobId]: true }));
    await jobsApi.cancel(jobId);
    toast.success("Pausing after the current batch");
    void qc.invalidateQueries({ queryKey: attributeKeys.tagRuns(datasetId) });
  };

  const renderRunRow = (run: AttributeTagRun) => (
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
        borderRadius: "var(--r)",
        background: "var(--surface-2)",
        fontSize: 12,
      }}
      data-testid={`attr-tag-run-${run.id}`}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <span
            className={`badge ${run.status === "paused_error" || run.status === "failed" ? "bad" : isAttentionRun(run) ? "warn" : "info"}`}
            style={{ fontSize: 10.5 }}
          >
            {run.status}
          </span>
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
        {run.running && run.last_job_id && (
          <button
            type="button"
            className="btn sm"
            disabled={!!pausingJobIds[run.last_job_id]}
            onClick={() => void pauseRun(run)}
            title="Pause after the current batch (progress is saved and can be resumed)"
            data-testid={`attr-pause-run-${run.id}`}
          >
            <Pause size={12} /> {pausingJobIds[run.last_job_id] ? "Pausing…" : "Pause"}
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
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }} data-testid="health-attributes-tab">
      {/* Panel 1 — Structured Axes */}
      <section className="panel" aria-label="Structured Axes">
        <div
          className="panel-h"
          style={{
            flexWrap: "wrap",
            justifyContent: "space-between",
            ...(axesOpen ? {} : { borderBottom: "none" }),
          }}
        >
          <button
            type="button"
            onClick={() => setAxesOpen((o) => !o)}
            aria-expanded={axesOpen}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 8,
              background: "none",
              border: 0,
              padding: 0,
              color: "var(--fg)",
              cursor: "pointer",
              font: "inherit",
            }}
          >
            {axesOpen ? <ChevronDown size={14} style={{ color: "var(--fg-mute)" }} /> : <ChevronRight size={14} style={{ color: "var(--fg-mute)" }} />}
            <h3>Structured Axes</h3>
            <span className="badge mono">{axes.length}</span>
          </button>

          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            <button
              type="button"
              className="btn sm primary"
              onClick={() => setEditingAxis("new")}
              data-testid="attr-new-axis-btn"
            >
              <Plus size={13} /> New Axis
            </button>
            <button
              type="button"
              className="btn sm"
              disabled={axes.length === 0}
              onClick={() => setTaggerConfig({})}
              data-testid="attr-batch-tag-btn"
            >
              <Sparkles size={13} /> Batch Tag
            </button>
            <button
              type="button"
              className="btn sm"
              disabled={axes.length === 0}
              onClick={() => setShowQuota(true)}
              data-testid="attr-quota-solver-btn"
            >
              <Scale size={13} /> Quota Solver
            </button>
            <button
              type="button"
              className="btn sm"
              onClick={() => openChatBeside(datasetId)}
              title="Open the analyst chat beside this page"
              data-testid="attr-ask-analyst-btn"
            >
              <MessageSquare size={13} /> Ask Analyst
            </button>
          </div>
        </div>

        {axesOpen && (
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {isLoading ? (
              <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading attribute axes…</div>
            ) : axes.length === 0 ? (
              <div
                style={{
                  padding: "12px 4px",
                  fontSize: 13,
                  color: "var(--fg-dim)",
                }}
                data-testid="attr-empty-state"
              >
                No attribute axes yet. Click <strong>New Axis</strong> to add your first axis (for example, <code>subject_type</code> or <code>camera_angle</code>).
              </div>
            ) : (
              <>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
                  <div className="search-wrap" style={{ flex: "1 1 220px", maxWidth: 340 }}>
                    <Search className="search-ico" aria-hidden />
                    <input
                      type="text"
                      className="input"
                      placeholder="Search axes, keys, values, or rubric…"
                      value={axesSearch}
                      onChange={(e) => setAxesSearch(e.target.value)}
                      data-testid="attr-axes-search"
                    />
                  </div>
                  <select
                    className="select"
                    aria-label="Filter axes"
                    value={axesFilter}
                    onChange={(e) => setAxesFilter(e.target.value as AxesFilter)}
                    style={{ width: "auto" }}
                    data-testid="attr-axes-filter"
                  >
                    <option value="all">All axes</option>
                    <option value="single">Single-value</option>
                    <option value="multi">Multi-value</option>
                    <option value="stale">Has stale</option>
                  </select>
                  <div className="seg" role="group" aria-label="Axes layout" style={{ marginLeft: "auto" }}>
                    <button
                      type="button"
                      aria-pressed={axesView === "cards"}
                      onClick={() => setAxesView("cards")}
                      style={{ padding: "4px 10px", fontSize: 12 }}
                      data-testid="attr-axes-view-cards"
                    >
                      Cards
                    </button>
                    <button
                      type="button"
                      aria-pressed={axesView === "table"}
                      onClick={() => setAxesView("table")}
                      style={{ padding: "4px 10px", fontSize: 12 }}
                      data-testid="attr-axes-view-table"
                    >
                      Compact table
                    </button>
                  </div>
                </div>

                {filteredAxes.length === 0 ? (
                  <div style={{ padding: "12px 0", fontSize: 12.5, color: "var(--fg-mute)", display: "flex", alignItems: "center", gap: 10 }}>
                    <span>No axes match the current search or filter.</span>
                    <button
                      type="button"
                      className="btn sm ghost"
                      onClick={() => {
                        setAxesSearch("");
                        setAxesFilter("all");
                      }}
                    >
                      Clear filters
                    </button>
                  </div>
                ) : (
                  <div className="health-panel-scroll" style={{ paddingRight: 2 }}>
                    {axesView === "cards" ? (
                      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(320px, 1fr))", gap: 12 }}>
                        {filteredAxes.map((ax) => {
                          const pct = totalImages > 0 ? Math.round((ax.tagged_count / totalImages) * 100) : 0;
                          return (
                            <div
                              key={ax.id}
                              className="card"
                              style={{ padding: 12, background: "var(--surface-2)", display: "flex", flexDirection: "column", gap: 8 }}
                              data-testid={`attr-axis-card-${ax.key}`}
                            >
                              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                                <div style={{ minWidth: 0 }}>
                                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                    <strong style={{ fontSize: 13.5 }}>{ax.display_name}</strong>
                                    <span className="badge" style={{ fontSize: 10.5 }}>{ax.kind}</span>
                                  </div>
                                  <div className="mono" style={{ fontSize: 11, color: "var(--fg-mute)", marginTop: 2 }}>
                                    {ax.key} · {ax.tagged_count}/{totalImages} tagged ({pct}%)
                                    {ax.stale_count > 0 && (
                                      <>
                                        {" · "}
                                        <button
                                          type="button"
                                          className="link-btn mono"
                                          style={{ color: "var(--warn)", fontSize: 11 }}
                                          onClick={() => openStaleTaggerForAxis(ax)}
                                          title={`Re-tag ${ax.stale_count} stale images on ${ax.display_name}`}
                                          data-testid={`attr-axis-stale-${ax.key}`}
                                        >
                                          {ax.stale_count} stale
                                        </button>
                                      </>
                                    )}
                                  </div>
                                </div>
                                <div style={{ display: "flex", gap: 2 }}>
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
                                    className="icon-btn danger"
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
                    ) : (
                      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                        <thead>
                          <tr style={{ borderBottom: "1px solid var(--line)", color: "var(--fg-mute)", textAlign: "left" }}>
                            <th style={{ padding: "6px 8px", fontWeight: 600 }}>Axis</th>
                            <th style={{ padding: "6px 8px", fontWeight: 600 }}>Kind</th>
                            <th style={{ padding: "6px 8px", fontWeight: 600 }}>Values</th>
                            <th style={{ padding: "6px 8px", fontWeight: 600, whiteSpace: "nowrap" }}>Coverage</th>
                            <th style={{ padding: "6px 8px", fontWeight: 600, textAlign: "right" }}>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredAxes.map((ax) => {
                            const pct = totalImages > 0 ? Math.round((ax.tagged_count / totalImages) * 100) : 0;
                            return (
                              <tr
                                key={ax.id}
                                style={{ borderBottom: "1px solid var(--line)" }}
                                data-testid={`attr-axis-card-${ax.key}`}
                              >
                                <td style={{ padding: "7px 8px", verticalAlign: "top", whiteSpace: "nowrap" }}>
                                  <div style={{ fontWeight: 500 }}>{ax.display_name}</div>
                                  <div className="mono" style={{ fontSize: 11, color: "var(--fg-mute)" }}>{ax.key}</div>
                                </td>
                                <td style={{ padding: "7px 8px", verticalAlign: "top" }}>
                                  <span className="badge" style={{ fontSize: 10.5 }}>{ax.kind}</span>
                                </td>
                                <td style={{ padding: "7px 8px", verticalAlign: "top" }}>
                                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                                    {ax.allowed_values.map((v) => {
                                      const count = ax.value_counts[v.key] ?? 0;
                                      return (
                                        <button
                                          key={v.key}
                                          type="button"
                                          className="btn sm"
                                          style={{ fontSize: 11, padding: "1px 6px", height: "auto" }}
                                          onClick={() => openAxisValue(ax, v.key)}
                                          title={`Open ${count} images with ${ax.key}=${v.key} in Gallery`}
                                        >
                                          {v.label || v.key}
                                          <span style={{ opacity: 0.7, marginLeft: 3 }}>{count}</span>
                                        </button>
                                      );
                                    })}
                                  </div>
                                </td>
                                <td style={{ padding: "7px 8px", verticalAlign: "top", whiteSpace: "nowrap" }}>
                                  <div className="mono" style={{ fontSize: 11.5 }}>
                                    {ax.tagged_count}/{totalImages} ({pct}%)
                                  </div>
                                  {ax.stale_count > 0 && (
                                    <button
                                      type="button"
                                      className="link-btn mono"
                                      style={{ color: "var(--warn)", fontSize: 11, marginTop: 2 }}
                                      onClick={() => openStaleTaggerForAxis(ax)}
                                      title={`Re-tag ${ax.stale_count} stale images on ${ax.display_name}`}
                                      data-testid={`attr-axis-stale-${ax.key}`}
                                    >
                                      {ax.stale_count} stale
                                    </button>
                                  )}
                                </td>
                                <td style={{ padding: "7px 8px", verticalAlign: "top", textAlign: "right", whiteSpace: "nowrap" }}>
                                  <div style={{ display: "inline-flex", gap: 2 }}>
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
                                      className="icon-btn danger"
                                      aria-label={`Delete ${ax.display_name}`}
                                      onClick={() => setDeletingAxis(ax)}
                                      data-testid={`attr-delete-axis-${ax.key}`}
                                    >
                                      <Trash2 size={13} />
                                    </button>
                                  </div>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </section>

      {/* Panel 2 — 2D Cross-Axis Coverage Matrix */}
      <section className="panel" aria-label="2D Cross-Axis Coverage Matrix" data-testid="attr-crosstab-card">
        <div
          className="panel-h"
          style={{
            flexWrap: "wrap",
            justifyContent: "space-between",
            ...(crosstabOpen ? {} : { borderBottom: "none" }),
          }}
        >
          <button
            type="button"
            onClick={() => setCrosstabOpenOverride(!crosstabOpen)}
            aria-expanded={crosstabOpen}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 8,
              background: "none",
              border: 0,
              padding: 0,
              color: "var(--fg)",
              cursor: "pointer",
              font: "inherit",
            }}
          >
            {crosstabOpen ? <ChevronDown size={14} style={{ color: "var(--fg-mute)" }} /> : <ChevronRight size={14} style={{ color: "var(--fg-mute)" }} />}
            <h3>2D Cross-Axis Coverage Matrix</h3>
            {axes.length >= 2 && effectiveAxisA && effectiveAxisB && (
              <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
                {effectiveAxisA} × {effectiveAxisB}
              </span>
            )}
          </button>
          {axes.length >= 2 && (
            <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
              Click any non-zero cell to open those images in Gallery
            </span>
          )}
        </div>

        {crosstabOpen && (
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {axes.length < 2 ? (
              <div style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
                Add at least 2 attribute axes to inspect 2D cross-axis coverage.
              </div>
            ) : (
              <>
                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <label style={{ fontSize: 12, color: "var(--fg-mute)" }} htmlFor="crosstab-row-select">Row</label>
                    <select
                      id="crosstab-row-select"
                      className="select"
                      aria-label="Cross-tab row axis"
                      value={effectiveAxisA}
                      onChange={(e) => {
                        const next = e.target.value;
                        if (next === effectiveAxisB) setAxisB(effectiveAxisA);
                        setAxisA(next);
                        setTargetOverride(null);
                      }}
                      style={{ width: "auto" }}
                      data-testid="crosstab-axis-a"
                    >
                      {axes.map((a) => (
                        <option key={a.id} value={a.key}>{a.display_name}</option>
                      ))}
                    </select>

                    <button
                      type="button"
                      className="btn sm"
                      onClick={() => {
                        setAxisA(effectiveAxisB);
                        setAxisB(effectiveAxisA);
                        setTargetOverride(null);
                      }}
                      title="Swap row and column axes"
                      data-testid="crosstab-swap-btn"
                    >
                      <ArrowLeftRight size={12} aria-hidden /> Swap
                    </button>

                    <label style={{ fontSize: 12, color: "var(--fg-mute)" }} htmlFor="crosstab-col-select">Col</label>
                    <select
                      id="crosstab-col-select"
                      className="select"
                      aria-label="Cross-tab column axis"
                      value={effectiveAxisB}
                      onChange={(e) => {
                        const next = e.target.value;
                        if (next === effectiveAxisA) setAxisA(effectiveAxisB);
                        setAxisB(next);
                        setTargetOverride(null);
                      }}
                      style={{ width: "auto" }}
                      data-testid="crosstab-axis-b"
                    >
                      {axes.filter((a) => a.key !== effectiveAxisA).map((a) => (
                        <option key={a.id} value={a.key}>{a.display_name}</option>
                      ))}
                    </select>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", marginLeft: "auto", fontSize: 12 }}>
                    <label className="row-flex" style={{ gap: 6, cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={shadingOn}
                        onChange={(e) => setShadingOn(e.target.checked)}
                        data-testid="crosstab-shading-toggle"
                      />
                      <span>Quota target shading</span>
                    </label>

                    {(shadingOn || shortfallsOnly) && (
                      <label className="row-flex" style={{ gap: 5, color: "var(--fg-mute)" }}>
                        <span>Target/cell:</span>
                        <NumberField
                          className="input mono"
                          min={1}
                          value={effectiveTarget}
                          clamp={(n) => Math.max(1, Math.floor(n))}
                          onCommit={(n) => setTargetOverride(n)}
                          style={{ width: 64, height: 26, padding: "0 6px" }}
                          aria-label="Per-cell quota target"
                          data-testid="crosstab-target-input"
                        />
                      </label>
                    )}

                    <label className="row-flex" style={{ gap: 6, cursor: "pointer" }}>
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={shortfallsOnly}
                        onChange={(e) => setShortfallsOnly(e.target.checked)}
                        data-testid="crosstab-shortfalls-toggle"
                      />
                      <span>Shortfalls only</span>
                    </label>
                  </div>
                </div>

                {shortfallsOnly && shortfallHiddenCount > 0 && (
                  <div style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
                    {visibleRows.every((k) => k === "__untagged__") || visibleCols.every((k) => k === "__untagged__")
                      ? `All non-untagged cells meet the target of ${effectiveTarget}.`
                      : `Showing rows and columns with at least one cell below ${effectiveTarget} (${shortfallHiddenCount} fully met row/col ${shortfallHiddenCount === 1 ? "header" : "headers"} hidden).`}
                  </div>
                )}

                {crosstab && (
                  <div className="matrix-wrap">
                    <table className="matrix-table">
                      <thead>
                        <tr>
                          <th scope="col" style={{ textAlign: "left" }}>
                            {crosstab.axis_a} \ {crosstab.axis_b}
                          </th>
                          {visibleCols.map((ck) => (
                            <th key={ck} scope="col" style={{ textAlign: "right" }}>
                              {ck === "__untagged__" ? "(untagged)" : ck}
                            </th>
                          ))}
                          <th
                            scope="col"
                            style={{ textAlign: "right", borderLeft: "1px solid var(--line-2)" }}
                            title={
                              crosstabHasMulti
                                ? "Distinct images per row (multi-value cells in a row may overlap)"
                                : "Total images in this row"
                            }
                          >
                            Total
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {visibleRows.map((rk) => {
                          const rTotal = rowTotal(rk);
                          return (
                            <tr key={rk}>
                              <th scope="row">
                                {rk === "__untagged__" ? "(untagged)" : rk}
                              </th>
                              {visibleCols.map((ck) => {
                                const cnt = crosstab.matrix[rk]?.[ck] ?? 0;
                                const isUntagged = rk === "__untagged__" || ck === "__untagged__";
                                const cellClass =
                                  shadingOn && !isUntagged
                                    ? cnt >= effectiveTarget
                                      ? "matrix-cell-good"
                                      : cnt > 0
                                        ? "matrix-cell-warn"
                                        : "matrix-cell-bad"
                                    : undefined;
                                return (
                                  <td key={ck} className={cellClass} style={{ textAlign: "right" }}>
                                    {cnt > 0 ? (
                                      <button
                                        type="button"
                                        className="btn ghost sm mono"
                                        style={{
                                          padding: "1px 6px",
                                          marginRight: -7,
                                          height: "auto",
                                          fontSize: 12,
                                          fontVariantNumeric: "tabular-nums",
                                        }}
                                        onClick={() => openFilteredCell(crosstab.axis_a, rk, crosstab.axis_b, ck)}
                                        data-testid={`crosstab-cell-${rk}-${ck}`}
                                      >
                                        {cnt}
                                      </button>
                                    ) : (
                                      <span
                                        className="mono"
                                        style={{ color: "var(--fg-mute)", fontVariantNumeric: "tabular-nums" }}
                                      >
                                        0
                                      </span>
                                    )}
                                  </td>
                                );
                              })}
                              <td
                                style={{
                                  textAlign: "right",
                                  background: "var(--surface-2)",
                                  borderLeft: "1px solid var(--line-2)",
                                  fontWeight: 600,
                                }}
                                data-testid={`crosstab-row-total-${rk}`}
                              >
                                {rTotal > 0 && crosstabAxisA ? (
                                  <button
                                    type="button"
                                    className="btn ghost sm mono"
                                    style={{
                                      padding: "1px 6px",
                                      marginRight: -7,
                                      height: "auto",
                                      fontSize: 12,
                                      fontWeight: 600,
                                      color: "var(--fg)",
                                      fontVariantNumeric: "tabular-nums",
                                    }}
                                    onClick={() => openAxisValue(crosstabAxisA, rk)}
                                    title={
                                      crosstabHasMulti
                                        ? `Open ${rTotal} distinct images in Gallery (multi-value cells may overlap)`
                                        : `Open ${rTotal} images in Gallery`
                                    }
                                  >
                                    {rTotal}
                                  </button>
                                ) : (
                                  <span
                                    className="mono"
                                    style={{ color: "var(--fg-mute)", fontVariantNumeric: "tabular-nums" }}
                                  >
                                    {rTotal}
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                      <tfoot>
                        <tr>
                          <th
                            scope="row"
                            style={{
                              textAlign: "left",
                              background: "var(--surface-2)",
                              color: "var(--fg-mute)",
                              fontWeight: 600,
                              borderTop: "1px solid var(--line-2)",
                              position: "sticky",
                              left: 0,
                              zIndex: 1,
                            }}
                            title={
                              crosstabHasMulti
                                ? "Distinct images per column (multi-value cells may overlap)"
                                : "Total images per column"
                            }
                          >
                            Total
                          </th>
                          {visibleCols.map((ck) => {
                            const cTotal = colTotal(ck);
                            return (
                              <td
                                key={ck}
                                style={{
                                  textAlign: "right",
                                  background: "var(--surface-2)",
                                  borderTop: "1px solid var(--line-2)",
                                  fontWeight: 600,
                                }}
                                data-testid={`crosstab-col-total-${ck}`}
                              >
                                {cTotal > 0 && crosstabAxisB ? (
                                  <button
                                    type="button"
                                    className="btn ghost sm mono"
                                    style={{
                                      padding: "1px 6px",
                                      marginRight: -7,
                                      height: "auto",
                                      fontSize: 12,
                                      fontWeight: 600,
                                      color: "var(--fg)",
                                      fontVariantNumeric: "tabular-nums",
                                    }}
                                    onClick={() => openAxisValue(crosstabAxisB, ck)}
                                    title={
                                      crosstabHasMulti
                                        ? `Open ${cTotal} distinct images in Gallery (multi-value cells may overlap)`
                                        : `Open ${cTotal} images in Gallery`
                                    }
                                  >
                                    {cTotal}
                                  </button>
                                ) : (
                                  <span
                                    className="mono"
                                    style={{ color: "var(--fg-mute)", fontVariantNumeric: "tabular-nums" }}
                                  >
                                    {cTotal}
                                  </span>
                                )}
                              </td>
                            );
                          })}
                          <td
                            className="mono"
                            style={{
                              textAlign: "right",
                              background: "var(--surface-2)",
                              borderTop: "1px solid var(--line-2)",
                              borderLeft: "1px solid var(--line-2)",
                              fontWeight: 600,
                              color: "var(--fg)",
                              fontVariantNumeric: "tabular-nums",
                            }}
                            title="Total images in dataset"
                            data-testid="crosstab-grand-total"
                          >
                            {crosstab.total_images}
                          </td>
                        </tr>
                      </tfoot>
                    </table>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </section>

      {/* Panel 3 — Batch Tag & Calibration History */}
      <section className="panel" aria-label="Batch Tag and Calibration History" data-testid="attr-tag-runs-card">
        <div
          className="panel-h"
          style={{
            flexWrap: "wrap",
            justifyContent: "space-between",
            ...(runsOpen ? {} : { borderBottom: "none" }),
          }}
        >
          <button
            type="button"
            onClick={() => setRunsOpenOverride(!runsOpen)}
            aria-expanded={runsOpen}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 8,
              background: "none",
              border: 0,
              padding: 0,
              color: "var(--fg)",
              cursor: "pointer",
              font: "inherit",
            }}
          >
            {runsOpen ? <ChevronDown size={14} style={{ color: "var(--fg-mute)" }} /> : <ChevronRight size={14} style={{ color: "var(--fg-mute)" }} />}
            <h3>Batch Tag & Calibration History</h3>
            <span className="badge mono">{tagRuns.length}</span>
            {attentionRuns.length > 0 && (
              <span className="badge warn">{attentionRuns.length} active</span>
            )}
          </button>
        </div>

        {runsOpen && (
          <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {tagRuns.length === 0 ? (
              <div style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
                No batch tag runs yet. Use <strong>Batch Tag</strong> above to run a calibration or full tagging pass.
              </div>
            ) : (
              <>
                <div className="health-panel-scroll" style={{ display: "flex", flexDirection: "column", gap: 10, paddingRight: 2 }}>
                  {attentionRuns.length > 0 && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      <div style={{ fontSize: 11, fontWeight: 600, color: "var(--fg-mute)", textTransform: "uppercase", letterSpacing: ".05em" }}>
                        Active & Needs Attention ({attentionRuns.length})
                      </div>
                      {attentionRuns.map(renderRunRow)}
                    </div>
                  )}

                  {visibleHistorical.length > 0 && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {attentionRuns.length > 0 && (
                        <div style={{ fontSize: 11, fontWeight: 600, color: "var(--fg-mute)", textTransform: "uppercase", letterSpacing: ".05em" }}>
                          Completed & Historical ({historicalRuns.length})
                        </div>
                      )}
                      {visibleHistorical.map(renderRunRow)}
                    </div>
                  )}
                </div>

                {canExpandRuns && (
                  <div>
                    <button
                      type="button"
                      className="btn sm ghost"
                      onClick={() => setShowAllRuns((v) => !v)}
                      data-testid="attr-runs-show-all"
                    >
                      {showAllRuns ? "Show fewer" : `Show all (${historicalRuns.length})`}
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </section>

      {editingAxis !== null && (
        <AxisEditorModal
          datasetId={datasetId}
          axis={editingAxis === "new" ? null : editingAxis}
          onClose={() => setEditingAxis(null)}
        />
      )}

      {taggerConfig && (
        <BatchTaggerModal
          datasetId={datasetId}
          axes={axes}
          scopeSpec={taggerConfig.scopeSpec}
          scopeLabel={taggerConfig.scopeLabel}
          initialAxisIds={taggerConfig.initialAxisIds}
          onClose={() => setTaggerConfig(null)}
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
