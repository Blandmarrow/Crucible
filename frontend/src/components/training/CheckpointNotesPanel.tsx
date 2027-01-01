import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search } from "lucide-react";
import type { CheckpointVerdict, TrainingCheckpoint } from "../../types/training";
import { getVerdictLabel } from "../../utils/trainingVerdicts";
import CheckpointVerdictPills from "./CheckpointVerdictPills";
import InlineNoteEditor from "./InlineNoteEditor";

interface Props {
  runId: string;
  checkpoints: TrainingCheckpoint[];
  activeSteps?: number[];
  onSave: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
  onUpdateVerdict: (
    runId: string,
    checkpointId: string,
    verdict: CheckpointVerdict | null,
  ) => Promise<boolean>;
}

function isNotedOrRated(ck: TrainingCheckpoint): boolean {
  return ck.notes.trim().length > 0 || ck.verdict != null;
}

export default function CheckpointNotesPanel({
  runId,
  checkpoints,
  activeSteps,
  onSave,
  onUpdateVerdict,
}: Props) {
  const [open, setOpen] = useState(true);
  const [prevRunId, setPrevRunId] = useState(runId);
  const [notedOrRatedOnly, setNotedOrRatedOnly] = useState(false);
  const [pinnedRatedIds, setPinnedRatedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [savingVerdictIds, setSavingVerdictIds] = useState<ReadonlySet<string>>(() => new Set());
  const [query, setQuery] = useState("");

  if (runId !== prevRunId) {
    setPrevRunId(runId);
    setNotedOrRatedOnly(false);
    setPinnedRatedIds(new Set());
    setQuery("");
  }

  const activeStepSet = useMemo(() => new Set(activeSteps ?? []), [activeSteps]);

  const notedOrRatedCount = useMemo(
    () => checkpoints.filter(isNotedOrRated).length,
    [checkpoints],
  );
  const hasEpoch = useMemo(() => checkpoints.some((ck) => ck.epoch != null), [checkpoints]);
  const hasLoss = useMemo(() => checkpoints.some((ck) => ck.loss_mean != null), [checkpoints]);

  const toggleNotedOrRated = () => {
    setNotedOrRatedOnly((prev) => {
      const next = !prev;
      setPinnedRatedIds(
        next ? new Set(checkpoints.filter(isNotedOrRated).map((ck) => ck.id)) : new Set(),
      );
      return next;
    });
  };

  const handleQueryChange = (nextQuery: string) => {
    setQuery(nextQuery);
    if (notedOrRatedOnly) {
      setPinnedRatedIds(new Set(checkpoints.filter(isNotedOrRated).map((ck) => ck.id)));
    }
  };

  const handleVerdictChange = async (checkpointId: string, next: CheckpointVerdict | null) => {
    setSavingVerdictIds((prev) => new Set(prev).add(checkpointId));
    try {
      await onUpdateVerdict(runId, checkpointId, next);
    } finally {
      setSavingVerdictIds((prev) => {
        if (!prev.has(checkpointId)) return prev;
        const copy = new Set(prev);
        copy.delete(checkpointId);
        return copy;
      });
    }
  };

  const queryLower = query.trim().toLowerCase();
  const visibleCheckpoints = useMemo(
    () =>
      checkpoints.filter((ck) => {
        if (notedOrRatedOnly && !isNotedOrRated(ck) && !pinnedRatedIds.has(ck.id)) return false;
        if (!queryLower) return true;
        const verdictLabel = getVerdictLabel(ck.verdict) ?? "";
        const haystack = `@${ck.step} ${ck.step} ${ck.filename ?? ""} ${ck.verdict ?? ""} ${verdictLabel} ${ck.notes}`.toLowerCase();
        return haystack.includes(queryLower);
      }),
    [checkpoints, notedOrRatedOnly, pinnedRatedIds, queryLower],
  );

  const countText =
    notedOrRatedCount > 0
      ? `${notedOrRatedCount} noted/rated / ${checkpoints.length}`
      : `${checkpoints.length} ${checkpoints.length === 1 ? "checkpoint" : "checkpoints"}`;

  return (
    <div
      className="training-ck-notes-panel rounded-lg border border-line bg-surface-2 overflow-hidden"
      data-testid="checkpoint-notes-panel"
    >
      <div
        className={`flex flex-wrap items-center justify-between gap-2 px-3 py-2 bg-surface${
          open ? " border-b border-line" : ""
        }`}
      >
        <button
          type="button"
          className="training-panel-toggle text-xs font-semibold"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? (
            <ChevronDown size={14} className="text-fg-dim" />
          ) : (
            <ChevronRight size={14} className="text-fg-dim" />
          )}
          <span>Checkpoint notes &amp; verdicts</span>
          <span className="font-mono font-normal text-[11px] text-fg-mute">{countText}</span>
        </button>

        {open && (
          <div className="flex flex-wrap items-center gap-2">
            {(checkpoints.length > 6 || query.length > 0) && (
              <div className="relative flex items-center">
                <Search size={12} className="absolute left-2 text-fg-dim pointer-events-none" />
                <input
                  type="search"
                  className="input training-search-input pl-6 w-44"
                  placeholder="Filter step, verdict, note…"
                  aria-label="Filter checkpoint notes"
                  value={query}
                  onChange={(e) => handleQueryChange(e.target.value)}
                />
              </div>
            )}
            <button
              type="button"
              className={notedOrRatedOnly ? "chip on" : "chip"}
              aria-pressed={notedOrRatedOnly}
              onClick={toggleNotedOrRated}
            >
              Noted / rated{notedOrRatedCount > 0 ? ` (${notedOrRatedCount})` : ""}
            </button>
          </div>
        )}
      </div>

      {open && (
        <div className="training-ck-notes-scroll">
          {visibleCheckpoints.length === 0 ? (
            <div className="py-5 px-3 text-center text-xs text-fg-mute flex items-center justify-center gap-2 flex-wrap">
              <span>
                {notedOrRatedOnly && !queryLower
                  ? "No checkpoints have notes or verdicts yet."
                  : "No checkpoints match the current filter."}
              </span>
              {(notedOrRatedOnly || query.length > 0) && (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => {
                    setNotedOrRatedOnly(false);
                    setPinnedRatedIds(new Set());
                    setQuery("");
                  }}
                >
                  Reset filters
                </button>
              )}
            </div>
          ) : (
            <table className="training-tbl training-ck-notes-tbl">
              <thead>
                <tr>
                  <th className="w-24">Step</th>
                  {hasEpoch && <th className="w-16">Epoch</th>}
                  {hasLoss && <th className="w-24">Loss</th>}
                  <th>Verdict</th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {visibleCheckpoints.map((ck) => {
                  const isActive = activeStepSet.has(ck.step);
                  return (
                    <tr
                      key={ck.id}
                      className={isActive ? "is-active-step" : undefined}
                      data-active-step={isActive ? "true" : undefined}
                    >
                      <td
                        className="font-mono font-semibold text-fg whitespace-nowrap"
                        title={ck.filename ?? undefined}
                      >
                        @{ck.step.toLocaleString()}
                      </td>
                      {hasEpoch && (
                        <td className="font-mono training-tnum text-fg-mute whitespace-nowrap">
                          {ck.epoch != null ? ck.epoch : "—"}
                        </td>
                      )}
                      {hasLoss && (
                        <td className="font-mono training-tnum text-fg-mute whitespace-nowrap">
                          {ck.loss_mean != null ? ck.loss_mean.toFixed(4) : "—"}
                        </td>
                      )}
                      <td className="whitespace-nowrap">
                        <CheckpointVerdictPills
                          verdict={ck.verdict}
                          disabled={savingVerdictIds.has(ck.id)}
                          step={ck.step}
                          testIdPrefix={`checkpoint-verdict-${ck.step}`}
                          onChange={(next) => {
                            void handleVerdictChange(ck.id, next);
                          }}
                        />
                      </td>
                      <td className="w-full">
                        <InlineNoteEditor
                          className="training-ck-note-input text-xs"
                          testId={`checkpoint-note-${ck.step}`}
                          ariaLabel={`Notes for step ${ck.step}`}
                          placeholder="Checkpoint notes…"
                          notes={ck.notes}
                          onSave={(val) => onSave(runId, ck.id, val)}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
