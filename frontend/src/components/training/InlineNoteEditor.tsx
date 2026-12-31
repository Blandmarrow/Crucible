import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";

export interface InlineNoteEditorHandle {
  /** Save any unsaved draft and resolve true if clean or saved, false if save failed. */
  flush: () => Promise<boolean>;
}

interface InlineNoteEditorProps {
  notes: string;
  placeholder: string;
  ariaLabel: string;
  testId?: string;
  className?: string;
  rows?: number;
  onSave: (value: string) => Promise<boolean>;
}

/**
 * Multi-line inline note editor for training runs and checkpoints.
 *
 * - Enter saves; Shift+Enter inserts a newline; Escape restores the saved text.
 * - Retains the user's draft if saving fails so typed notes are never lost.
 * - Compares against the value captured on focus so rapid re-focus never saves stale text.
 */
const InlineNoteEditor = forwardRef<InlineNoteEditorHandle, InlineNoteEditorProps>(
  function InlineNoteEditor(
    {
      notes,
      placeholder,
      ariaLabel,
      testId,
      className = "training-ck-note-input",
      rows = 1,
      onSave,
    },
    ref,
  ) {
    const [draft, setDraft] = useState<string | null>(null);
    const [saveFailed, setSaveFailed] = useState(false);
    const [saving, setSaving] = useState(false);
    const baselineRef = useRef<string>(notes);
    const draftRef = useRef<string | null>(null);
    const skipBlurRef = useRef(false);
    const inFlightRef = useRef<Promise<boolean> | null>(null);
    const mountedRef = useRef(true);

    const displayed = draft ?? notes;
    const lineCount = Math.min(6, Math.max(rows, displayed.split("\n").length));

    const updateDraft = (value: string | null) => {
      draftRef.current = value;
      if (mountedRef.current) setDraft(value);
    };

    function commitDraft(): Promise<boolean> {
      if (inFlightRef.current) return inFlightRef.current;
      if (skipBlurRef.current) {
        skipBlurRef.current = false;
        return Promise.resolve(true);
      }
      const candidate = draftRef.current;
      if (candidate === null) return Promise.resolve(true);
      if (candidate === baselineRef.current) {
        if (mountedRef.current) setSaveFailed(false);
        updateDraft(null);
        return Promise.resolve(true);
      }
      const work = (async () => {
        if (mountedRef.current) {
          setSaving(true);
          setSaveFailed(false);
        }
        try {
          const ok = await onSave(candidate);
          if (ok) {
            baselineRef.current = candidate;
            if (draftRef.current === candidate) {
              updateDraft(null);
            }
          } else if (mountedRef.current) {
            setSaveFailed(true);
          }
          return ok;
        } finally {
          if (mountedRef.current) setSaving(false);
          inFlightRef.current = null;
        }
      })();
      inFlightRef.current = work;
      return work;
    }

    // Flush unsaved or failed-save drafts on unmount (browser Back, Cards -> Table,
    // panel collapse). Matches NumberField's latest-ref pattern so `react-hooks/refs`
    // stays satisfied and StrictMode double-mount never triggers spurious saves.
    const commitRef = useRef(commitDraft);
    useEffect(() => {
      commitRef.current = commitDraft;
    });
    useEffect(() => {
      mountedRef.current = true;
      return () => {
        mountedRef.current = false;
        void commitRef.current();
      };
    }, []);

    useImperativeHandle(ref, () => ({ flush: () => commitDraft() }));

    const exitFocus = (el: HTMLTextAreaElement) => {
      const dialog = el.closest<HTMLElement>('[role="dialog"]');
      dialog?.focus();
      if (document.activeElement === el) el.blur();
    };

    return (
      <textarea
        className={`${className}${saveFailed ? " is-error" : ""}`}
        data-testid={testId}
        rows={lineCount}
        value={displayed}
        placeholder={placeholder}
        aria-label={ariaLabel}
        aria-invalid={saveFailed || undefined}
        disabled={saving}
        title={
          saveFailed
            ? "Save failed — your draft was kept. Press Enter or click outside to retry."
            : "Enter to save, Shift+Enter for a new line, Esc to cancel"
        }
        onFocus={() => {
          skipBlurRef.current = false;
          if (draftRef.current === null) {
            baselineRef.current = notes;
            updateDraft(notes);
          }
        }}
        onChange={(e) => {
          setSaveFailed(false);
          updateDraft(e.target.value);
        }}
        onBlur={() => {
          void commitDraft();
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            skipBlurRef.current = true;
            setSaveFailed(false);
            updateDraft(null);
            exitFocus(e.currentTarget);
            return;
          }
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            exitFocus(e.currentTarget);
          }
        }}
      />
    );
  },
);

export default InlineNoteEditor;
