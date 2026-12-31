import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { TrainingRunSummary } from "../../types/training";
import { buildRunComparisonDiff, type RunDiffRow } from "../../utils/trainingDiff";

interface Props {
  runA: TrainingRunSummary | null;
  runB: TrainingRunSummary | null;
}

function DiffSectionTable({
  title,
  rows,
  showUnchanged,
  emptyLabel,
}: {
  title: string;
  rows: RunDiffRow[];
  showUnchanged: boolean;
  emptyLabel: string;
}) {
  const visible = showUnchanged ? rows : rows.filter((r) => r.changed);

  return (
    <div className="training-diff-col">
      <div className="training-diff-col-h">
        <span>{title}</span>
        <span className="mono text-[10.5px] text-fg-dim training-tnum">
          {rows.filter((r) => r.changed).length} changed
        </span>
      </div>
      {visible.length === 0 ? (
        <div className="training-diff-empty">{emptyLabel}</div>
      ) : (
        <table className="training-diff-table">
          <thead>
            <tr>
              <th>Field</th>
              <th>A</th>
              <th>B</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => (
              <tr
                key={row.key}
                className={`training-diff-row${row.changed ? " is-changed" : " is-unchanged"}`}
              >
                <td className="training-diff-label">{row.label}</td>
                <td className="training-diff-val mono training-tnum" title={row.valueA}>
                  {row.valueA}
                </td>
                <td className="training-diff-val mono training-tnum" title={row.valueB}>
                  <span>{row.valueB}</span>
                  {row.delta && (
                    <span className="training-diff-delta" aria-label={`delta ${row.delta}`}>
                      {row.delta}
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export default function RunComparisonDiffStrip({ runA, runB }: Props) {
  const [open, setOpen] = useState(false);
  const [showUnchanged, setShowUnchanged] = useState(false);

  const diff = useMemo(
    () => (runA && runB && runA.id !== runB.id ? buildRunComparisonDiff(runA, runB) : null),
    [runA, runB],
  );

  if (!runA || !runB || !diff) return null;

  const extraCount = Math.max(0, diff.changedCount - diff.topDiffs.length);

  return (
    <section className="panel training-diff-strip" data-testid="training-diff-strip">
      <div className="panel-h training-diff-header">
        <button
          type="button"
          className="training-panel-toggle training-diff-toggle"
          data-testid="training-diff-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? (
            <ChevronDown className="w-3.5 h-3.5 text-fg-dim shrink-0" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-fg-dim shrink-0" />
          )}
          <span className="training-diff-title">What Changed (A → B)</span>
        </button>

        <div className="training-diff-chips">
          {diff.changedCount === 0 ? (
            <span className="badge solid">
              {diff.hasUnshownDifferences ? "No differences in the fields shown" : "No differences"}
            </span>
          ) : (
            <>
              {diff.topDiffs.map((row) => (
                <span
                  key={row.key}
                  className="training-diff-chip mono training-tnum"
                  title={`${row.label}: ${row.valueA} → ${row.valueB}${row.delta ? ` (${row.delta})` : ""}`}
                >
                  <span className="training-diff-chip-label">{row.label}:</span>
                  <span className="training-diff-chip-a">{row.valueA}</span>
                  <span className="training-diff-chip-arrow text-fg-dim">→</span>
                  <span className="training-diff-chip-b">{row.valueB}</span>
                </span>
              ))}
              {extraCount > 0 && (
                <span className="badge info training-diff-more training-tnum">
                  +{extraCount} more
                </span>
              )}
            </>
          )}
        </div>
      </div>

      {open && (
        <div className="panel-b training-diff-body" data-testid="training-diff-body">
          <div className="training-diff-toolbar">
            <div className="row-flex gap-1.5 min-w-0 text-[11.5px]">
              <span className="badge accent-fill font-mono">A</span>
              <span className="mono text-fg truncate max-w-[200px]" title={runA.name}>
                {runA.name}
              </span>
              <span className="text-fg-dim">→</span>
              <span className="badge training-badge-b font-mono">B</span>
              <span className="mono text-fg truncate max-w-[200px]" title={runB.name}>
                {runB.name}
              </span>
            </div>

            <label className="training-diff-unchanged-toggle">
              <input
                type="checkbox"
                className="checkbox"
                checked={showUnchanged}
                onChange={(e) => setShowUnchanged(e.target.checked)}
              />
              <span>Show unchanged</span>
            </label>
          </div>

          <div className="training-diff-grid-wrap">
            <div className="training-diff-grid">
              <DiffSectionTable
                title="Hyperparameters"
                rows={diff.hyperparamRows}
                showUnchanged={showUnchanged}
                emptyLabel={
                  diff.hasUnshownDifferences
                    ? "No differences in the fields shown."
                    : "No hyperparameter differences."
                }
              />
              <DiffSectionTable
                title="Frozen Dataset Snapshot"
                rows={diff.datasetRows}
                showUnchanged={showUnchanged}
                emptyLabel={
                  diff.hasUnshownDifferences
                    ? "No differences in the fields shown."
                    : "No dataset snapshot differences."
                }
              />
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
