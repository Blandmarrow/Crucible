import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search } from "lucide-react";
import type { TrainingCheckpoint } from "../../types/training";
import InlineNoteEditor from "./InlineNoteEditor";

interface Props {
  runId: string;
  checkpoints: TrainingCheckpoint[];
  onSave: (runId: string, checkpointId: string, notes: string) => Promise<boolean>;
}

export default function CheckpointNotesPanel({ runId, checkpoints, onSave }: Props) {
  const [open, setOpen] = useState(true);
  const [notedOnly, setNotedOnly] = useState(false);
  const [query, setQuery] = useState("");

  useEffect(() => {
    setNotedOnly(false);
    setQuery("");
  }, [runId]);

  const notedCount = useMemo(
    () => checkpoints.filter((ck) => ck.notes.trim().length > 0).length,
    [checkpoints],
  );
  const hasEpoch = useMemo(() => checkpoints.some((ck) => ck.epoch != null), [checkpoints]);
  const hasLoss = useMemo(() => checkpoints.some((ck) => ck.loss_mean != null), [checkpoints]);

  const queryLower = query.trim().toLowerCase();
  const visibleCheckpoints = useMemo(
    () =>
      checkpoints.filter((ck) => {
        if (notedOnly && !ck.notes.trim()) return false;
        if (!queryLower) return true;
        const haystack = `@${ck.step} ${ck.step} ${ck.filename ?? ""} ${ck.notes}`.toLowerCase();
        return haystack.includes(queryLower);
      }),
    [checkpoints, notedOnly, queryLower],
  );

  const countText =
    notedCount > 0
      ? `${notedCount} noted / ${checkpoints.length}`
      : `${checkpoints.length} ${checkpoints.length === 1 ? "checkpoint" : "checkpoints"}`;

  return (
    <div
      className="rounded-lg border border-line bg-surface-2 overflow-hidden"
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
          <span>Checkpoint notes</span>
          <span className="font-mono font-normal text-[11px] text-fg-mute">{countText}</span>
        </button>

        {open && (
          <div className="flex flex-wrap items-center gap-2">
            {(checkpoints.length > 6 || query.length > 0) && (
              <div className="relative flex items-center">
                <Search size={12} className="absolute left-2 text-fg-dim pointer-events-none" />
                <input
                  type="search"
                  className="input training-search-input pl-6 w-40"
                  placeholder="Filter step or note…"
                  aria-label="Filter checkpoint notes"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </div>
            )}
            <button
              type="button"
              className={notedOnly ? "chip on" : "chip"}
              aria-pressed={notedOnly}
              onClick={() => setNotedOnly((v) => !v)}
            >
              Noted only{notedCount > 0 ? ` (${notedCount})` : ""}
            </button>
          </div>
        )}
      </div>

      {open && (
        <div className="training-ck-notes-scroll">
          {visibleCheckpoints.length === 0 ? (
            <div className="py-5 px-3 text-center text-xs text-fg-mute flex items-center justify-center gap-2 flex-wrap">
              <span>
                {notedOnly && !queryLower
                  ? "No checkpoints have notes yet."
                  : "No checkpoints match the current filter."}
              </span>
              {(notedOnly || query.length > 0) && (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => {
                    setNotedOnly(false);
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
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {visibleCheckpoints.map((ck) => (
                  <tr key={ck.id}>
                    <td className="font-mono font-semibold text-fg whitespace-nowrap" title={ck.filename ?? undefined}>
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
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
