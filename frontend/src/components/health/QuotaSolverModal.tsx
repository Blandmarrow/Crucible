import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { Download, ExternalLink, Plus, Scale, Tag, Trash2 } from "lucide-react";

import {
  attributesApi,
  type AttributeAxis,
  type QuotaConstraintIn,
  type QuotaSolveOut,
} from "../../api/attributes";
import { invalidateLabelScope } from "../../constants/queryKeys";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { encodeFilterLink } from "../../utils/filterLink";
import ModalShell from "../common/ModalShell";
import NumberField from "../common/NumberField";
import { apiErrorDetail } from "../../utils/apiError";

const MAX_CONSTRAINTS = 64;
const clampTargetTotal = (n: number) => Math.min(100_000, Math.max(1, Math.round(n)));
const clampDedupeSim = (n: number) => Math.min(1.0, Math.max(0.5, n));

interface Props {
  datasetId: string;
  axes: AttributeAxis[];
  totalImages: number;
  onClose: () => void;
}

interface ConstraintRow {
  axis: string;
  value: string;
  mode: "count" | "percent";
  minVal: string;
  maxVal: string;
}

function findNextUnusedPair(
  axes: AttributeAxis[],
  existing: ConstraintRow[],
): { axis: string; value: string } | null {
  const used = new Set(existing.map((r) => `${r.axis}\0${r.value}`));
  for (const ax of axes) {
    for (const v of ax.allowed_values) {
      if (!used.has(`${ax.key}\0${v.key}`)) {
        return { axis: ax.key, value: v.key };
      }
    }
  }
  return null;
}

export default function QuotaSolverModal({ datasetId, axes, totalImages, onClose }: Props) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();

  const defaultTarget = Math.max(1, Math.min(200, totalImages || 50));
  const [targetTotal, setTargetTotal] = useState(defaultTarget);
  const [rows, setRows] = useState<ConstraintRow[]>(() => {
    const first = axes.find((a) => a.allowed_values.length > 0);
    if (!first) return [];
    return [
      {
        axis: first.key,
        value: first.allowed_values[0].key,
        mode: "count",
        minVal: String(Math.max(1, Math.floor(defaultTarget / Math.max(2, first.allowed_values.length)))),
        maxVal: "",
      },
    ];
  });
  const [balanceAxes, setBalanceAxes] = useState<string[]>([]);
  const [useDedupe, setUseDedupe] = useState(true);
  const [dedupeSim, setDedupeSim] = useState(0.96);
  const [diversityWeight, setDiversityWeight] = useState(0.35);
  const [result, setResult] = useState<QuotaSolveOut | null>(null);
  const [labelName, setLabelName] = useState("");
  const [showLabelInput, setShowLabelInput] = useState(false);
  const solveSeqRef = useRef(0);

  // Clear previous solve results whenever any solver input changes so stale
  // keep-set / save-as-label buttons cannot be clicked after editing inputs,
  // and ignore any in-flight solve response started for older inputs.
  useEffect(() => {
    solveSeqRef.current += 1;
    setResult(null);
    setShowLabelInput(false);
    setLabelName("");
  }, [targetTotal, rows, balanceAxes, useDedupe, dedupeSim, diversityWeight]);

  const solve = useMutation({
    mutationFn: async (seq: number) => {
      const constraints: QuotaConstraintIn[] = rows
        .filter((r) => r.axis && r.value)
        .map((r) => {
          const minNum = r.minVal.trim() !== "" ? Number(r.minVal) : null;
          const maxNum = r.maxVal.trim() !== "" ? Number(r.maxVal) : null;
          return {
            axis: r.axis,
            value: r.value,
            ...(r.mode === "count"
              ? { min_count: minNum, max_count: maxNum }
              : { min_percent: minNum, max_percent: maxNum }),
          };
        });
      const data = await attributesApi.solveQuota(datasetId, {
        target_total: targetTotal,
        constraints,
        balance_axes: balanceAxes,
        dedupe_similarity: useDedupe ? dedupeSim : null,
        diversity_weight: diversityWeight,
        save_set: true,
      });
      return { seq, data };
    },
    onSuccess: ({ seq, data }) => {
      if (seq !== solveSeqRef.current) return;
      setResult(data);
      toast.success(`Selected ${data.selected_count} of ${data.target_total} images (${Math.round(data.elapsed_ms)} ms)`);
    },
    onError: (err, seq) => {
      if (seq !== solveSeqRef.current) return;
      toast.error(apiErrorDetail(err, "Quota solver failed"));
    },
  });

  const saveAsLabel = useMutation({
    mutationFn: () => {
      if (!result?.set_id) throw new Error("No solved set");
      return attributesApi.saveImageSetAsLabel(datasetId, result.set_id, {
        name: labelName.trim(),
        part: "keep",
      });
    },
    onSuccess: (res) => {
      invalidateLabelScope(qc);
      toast.success(`Saved ${res.total_in_set} images to label "${res.label_name}"`);
      setShowLabelInput(false);
      setLabelName("");
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not save label")),
  });

  const nextUnusedPair = findNextUnusedPair(axes, rows);
  const atConstraintLimit = rows.length >= MAX_CONSTRAINTS;
  const addDisabled = !nextUnusedPair || atConstraintLimit;
  const addDisabledTitle = atConstraintLimit
    ? `Maximum of ${MAX_CONSTRAINTS} quota constraints reached`
    : !nextUnusedPair
      ? "All attribute values already have a quota row"
      : undefined;

  const hasDuplicateConstraint = (() => {
    const seen = new Set<string>();
    for (const r of rows) {
      if (!r.axis || !r.value) continue;
      const key = `${r.axis}\0${r.value}`;
      if (seen.has(key)) return true;
      seen.add(key);
    }
    return false;
  })();

  const addRow = () => {
    setRows((prev) => {
      if (prev.length >= MAX_CONSTRAINTS) return prev;
      const next = findNextUnusedPair(axes, prev);
      if (!next) return prev;
      return [...prev, { axis: next.axis, value: next.value, mode: "count", minVal: "1", maxVal: "" }];
    });
  };

  const openSetInGallery = (part: "keep" | "runner_up") => {
    if (!result?.set_id) return;
    const label = part === "keep"
      ? `Quota set (${result.selected_count} kept)`
      : `Quota runner-ups (${result.runner_up_count})`;
    const encoded = encodeFilterLink({
      label,
      spec: { image_set: result.set_id, image_set_part: part },
    });
    go(`/datasets/${datasetId}/gallery?filter=${encodeURIComponent(encoded)}`, {
      page: "gallery",
      datasetId,
      filter: encoded,
    });
    onClose();
  };

  const exportSet = () => {
    if (!result?.set_id) return;
    const qs = new URLSearchParams({ image_set: result.set_id, image_set_part: "keep" }).toString();
    go(`/datasets/${datasetId}/export?${qs}`, {
      page: "export",
      datasetId,
      exportSetId: result.set_id,
      exportSetPart: "keep",
    });
    onClose();
  };

  return (
    <ModalShell
      onClose={onClose}
      label="Multi-axis quota solver"
      className="card"
      style={{ width: 680, maxWidth: "95vw", maxHeight: "90vh", overflowY: "auto", padding: 20, display: "flex", flexDirection: "column", gap: 14 }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <Scale size={16} />
        <h3 style={{ margin: 0, fontSize: 15 }}>Multi-axis quota solver</h3>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
        <label className="label" style={{ marginBottom: 0 }}>
          Target total images
          <NumberField
            className="input"
            min={1}
            max={100000}
            value={targetTotal}
            clamp={clampTargetTotal}
            onCommit={setTargetTotal}
            style={{ marginTop: 4 }}
            data-testid="quota-target-total"
          />
        </label>

        <label className="label" style={{ marginBottom: 0 }}>
          Near-dupe threshold
          <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 4 }}>
            <input type="checkbox" className="checkbox" checked={useDedupe} onChange={(e) => setUseDedupe(e.target.checked)} />
            <NumberField
              className="input"
              step={0.01}
              min={0.5}
              max={1.0}
              disabled={!useDedupe}
              value={dedupeSim}
              clamp={clampDedupeSim}
              onCommit={setDedupeSim}
              data-testid="quota-dedupe-sim"
            />
          </div>
        </label>

        <label className="label" style={{ marginBottom: 0 }}>
          Diversity weight ({Math.round(diversityWeight * 100)}%)
          <input
            type="range"
            min={0}
            max={1}
            step={0.05}
            value={diversityWeight}
            onChange={(e) => setDiversityWeight(Number(e.target.value))}
            style={{ marginTop: 10, width: "100%" }}
          />
        </label>
      </div>

      {/* Constraints */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ fontSize: 12, fontWeight: 600 }}>Quotas (min / max per attribute value)</span>
          <button
            type="button"
            className="btn sm"
            disabled={addDisabled}
            title={addDisabledTitle}
            onClick={addRow}
            data-testid="quota-add-constraint"
          >
            <Plus size={12} /> Add quota
          </button>
        </div>

        {hasDuplicateConstraint && (
          <div style={{ fontSize: 12, color: "var(--warn)" }} role="alert" data-testid="quota-duplicate-warning">
            Duplicate attribute value constraint — pick a different value or remove the duplicate row.
          </div>
        )}

        {rows.length === 0 && (
          <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
            No hard quotas — solver will pick top quality + diverse images across balanced axes.
          </div>
        )}

        {rows.map((row, idx) => {
          const ax = axes.find((a) => a.key === row.axis) ?? axes[0];
          return (
            <div
              key={idx}
              style={{ display: "grid", gridTemplateColumns: "1.1fr 1.1fr 0.75fr 0.7fr 0.7fr auto", gap: 6, alignItems: "center" }}
              data-testid={`quota-row-${idx}`}
            >
              <select
                className="input"
                value={row.axis}
                onChange={(e) => {
                  const nextAx = axes.find((a) => a.key === e.target.value);
                  setRows((prev) =>
                    prev.map((r, i) =>
                      i === idx
                        ? { ...r, axis: e.target.value, value: nextAx?.allowed_values[0]?.key ?? "" }
                        : r,
                    ),
                  );
                }}
              >
                {axes.map((a) => (
                  <option key={a.id} value={a.key}>{a.display_name}</option>
                ))}
              </select>

              <select
                className="input"
                value={row.value}
                onChange={(e) => setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, value: e.target.value } : r)))}
              >
                {(ax?.allowed_values ?? []).map((v) => (
                  <option key={v.key} value={v.key}>
                    {v.label || v.key} ({ax?.value_counts[v.key] ?? 0})
                  </option>
                ))}
              </select>

              <select
                className="input"
                value={row.mode}
                onChange={(e) => setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, mode: e.target.value as "count" | "percent" } : r)))}
              >
                <option value="count">Count</option>
                <option value="percent">%</option>
              </select>

              <input
                type="number"
                className="input"
                min={0}
                placeholder="Min"
                value={row.minVal}
                onChange={(e) => setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, minVal: e.target.value } : r)))}
                data-testid={`quota-min-${idx}`}
              />

              <input
                type="number"
                className="input"
                min={0}
                placeholder="Max"
                value={row.maxVal}
                onChange={(e) => setRows((prev) => prev.map((r, i) => (i === idx ? { ...r, maxVal: e.target.value } : r)))}
                data-testid={`quota-max-${idx}`}
              />

              <button
                type="button"
                className="icon-btn"
                aria-label={`Remove quota ${idx + 1}`}
                onClick={() => setRows((prev) => prev.filter((_, i) => i !== idx))}
              >
                <Trash2 size={13} />
              </button>
            </div>
          );
        })}
      </div>

      {/* Soft balance axes */}
      <div>
        <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>Also spread evenly across axes (optional)</div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
          {axes.map((ax) => {
            const on = balanceAxes.includes(ax.key);
            return (
              <button
                key={ax.id}
                type="button"
                className={on ? "btn sm primary" : "btn sm"}
                onClick={() =>
                  setBalanceAxes((prev) => (prev.includes(ax.key) ? prev.filter((k) => k !== ax.key) : [...prev, ax.key]))
                }
                data-testid={`quota-balance-${ax.key}`}
              >
                {ax.display_name}
              </button>
            );
          })}
        </div>
      </div>

      {/* Result summary */}
      {result && (
        <div className="card" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 10 }} data-testid="quota-result-panel">
          <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, fontSize: 12.5 }}>
            <span>
              Selected <strong>{result.selected_count}</strong> / {result.target_total}
              {" · "}Runner-ups: <strong>{result.runner_up_count}</strong>
              {" · "}Unique groups: <strong>{result.unique_group_count}</strong>
              {result.dedupe_groups_collapsed > 0 && ` (${result.dedupe_groups_collapsed} dupes collapsed)`}
            </span>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>
              {Math.round(result.elapsed_ms)} ms
            </span>
          </div>

          {(result.stale_selected_count > 0 || result.stale_candidate_count > 0) && (
            <div style={{ fontSize: 12, color: "var(--warn)" }} data-testid="quota-stale-notice">
              {result.stale_selected_count > 0
                ? `${result.stale_selected_count} of ${result.selected_count} selected image${result.selected_count === 1 ? "" : "s"} (${result.stale_candidate_count} in candidate pool) relied on stale tags on the solved axes.`
                : `${result.stale_candidate_count} candidate image${result.stale_candidate_count === 1 ? "" : "s"} had stale tags on the solved axes (none selected).`}
            </div>
          )}

          {result.constraints.length > 0 && (
            <>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--line)", color: "var(--fg-mute)" }}>
                    <th style={{ textAlign: "left", padding: "4px 6px" }}>Quota</th>
                    <th style={{ textAlign: "right", padding: "4px 6px" }}>Min</th>
                    <th style={{ textAlign: "right", padding: "4px 6px" }}>Max</th>
                    <th style={{ textAlign: "right", padding: "4px 6px" }}>Supply</th>
                    <th style={{ textAlign: "right", padding: "4px 6px" }}>Picked</th>
                    <th style={{ textAlign: "right", padding: "4px 6px" }}>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {result.constraints.map((c) => {
                    const constrainedShortfall = c.shortfall > 0 && c.supply_groups >= c.min_count;
                    return (
                      <tr key={`${c.axis}:${c.value}`} style={{ borderBottom: "1px solid var(--line)" }}>
                        <td style={{ padding: "4px 6px" }} className="mono">{c.axis}={c.value}</td>
                        <td style={{ textAlign: "right", padding: "4px 6px" }}>{c.min_count}</td>
                        <td style={{ textAlign: "right", padding: "4px 6px" }}>{c.max_count ?? "—"}</td>
                        <td style={{ textAlign: "right", padding: "4px 6px" }}>{c.supply_groups}</td>
                        <td style={{ textAlign: "right", padding: "4px 6px", fontWeight: 600 }}>{c.selected_count}</td>
                        <td style={{ textAlign: "right", padding: "4px 6px" }}>
                          {c.shortfall > 0 ? (
                            <span
                              className="badge warn"
                              style={{ fontSize: 10.5 }}
                              title={
                                constrainedShortfall
                                  ? "Enough images exist for this value alone, but cross-axis caps or solver limits prevented meeting the quota."
                                  : undefined
                              }
                            >
                              Short {c.shortfall}{constrainedShortfall ? " *" : ""}
                            </span>
                          ) : (
                            <span className="badge good" style={{ fontSize: 10.5 }}>Met</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {result.constraints.some((c) => c.shortfall > 0 && c.supply_groups >= c.min_count) && (
                <div style={{ fontSize: 11.5, color: "var(--fg-dim)" }} data-testid="quota-constrained-shortfall-note">
                  * Enough images exist for this value alone, but cross-axis caps or solver limits prevented meeting the quota.
                </div>
              )}
            </>
          )}

          {result.set_id && (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <button
                type="button"
                className="btn sm primary"
                onClick={() => openSetInGallery("keep")}
                data-testid="quota-open-keep-btn"
              >
                <ExternalLink size={12} /> Open Keep Set ({result.selected_count})
              </button>
              {result.runner_up_count > 0 && (
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => openSetInGallery("runner_up")}
                  data-testid="quota-open-runnerup-btn"
                >
                  Open Runner-ups ({result.runner_up_count})
                </button>
              )}
              <button
                type="button"
                className="btn sm"
                onClick={() => setShowLabelInput((s) => !s)}
                data-testid="quota-save-label-toggle"
              >
                <Tag size={12} /> Save as Label
              </button>
              <button
                type="button"
                className="btn sm"
                onClick={exportSet}
                data-testid="quota-export-set-btn"
              >
                <Download size={12} /> Export this Set
              </button>
            </div>
          )}

          {showLabelInput && result.set_id && (
            <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <input
                className="input"
                placeholder="Label name (e.g. LoRA v1 balanced)"
                value={labelName}
                onChange={(e) => setLabelName(e.target.value)}
                style={{ maxWidth: 260 }}
                data-testid="quota-label-name-input"
              />
              <button
                type="button"
                className="btn sm primary"
                disabled={!labelName.trim() || saveAsLabel.isPending}
                onClick={() => saveAsLabel.mutate()}
                data-testid="quota-label-save-confirm"
              >
                {saveAsLabel.isPending ? "Saving…" : "Save"}
              </button>
            </div>
          )}
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button type="button" className="btn sm" onClick={onClose}>
          Close
        </button>
        <button
          type="button"
          className="btn sm primary"
          disabled={solve.isPending || hasDuplicateConstraint}
          onClick={() => {
            solveSeqRef.current += 1;
            solve.mutate(solveSeqRef.current);
          }}
          data-testid="quota-solve-btn"
        >
          {solve.isPending ? "Solving…" : "Solve quota"}
        </button>
      </div>
    </ModalShell>
  );
}
