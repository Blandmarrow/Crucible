import { useId, useState } from "react";
import type { Finding } from "../../api/health";
import ModalShell from "../common/ModalShell";

/** Dismiss a finding with a reason, saved as a preference note. A failed dismiss
 *  keeps it open: `onDismiss` toasts and does not close it. */
export default function DismissDialog({ finding, onClose, onDismiss }: {
  finding: Finding;
  onClose: () => void;
  onDismiss: (reason: string, permanent: boolean) => Promise<void>;
}) {
  const uid = useId();
  const [reason, setReason] = useState("");
  const [permanent, setPermanent] = useState(false);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { await onDismiss(reason, permanent); } finally { setBusy(false); }
  };
  return (
    <ModalShell label={`Dismiss ${finding.title}`} onClose={onClose}>
      <h3>Dismiss “{finding.title}”</h3>
      <p>The reason is saved as a preference in this dataset's notes, so the analyst knows why.</p>
      <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 16 }}>
        <div>
          <label className="label" htmlFor={`${uid}-reason`}>Reason</label>
          <textarea
            id={`${uid}-reason`}
            className="input"
            rows={2}
            autoFocus
            maxLength={500}
            placeholder="e.g. zxc is the trigger word"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <label style={{ display: "flex", gap: 8, alignItems: "center", fontSize: 12.5 }}>
          <input type="checkbox" checked={permanent} onChange={(e) => setPermanent(e.target.checked)} />
          Keep it dismissed even if it gets worse
        </label>
        {!permanent && (
          <span style={{ fontSize: 11.5, color: "var(--fg-dim)" }}>
            Otherwise it comes back if its count more than doubles (now {finding.count.toLocaleString()}).
          </span>
        )}
      </div>
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <button className="btn ghost" onClick={onClose}>Cancel</button>
        <button className="btn primary" onClick={submit} disabled={busy}>Dismiss</button>
      </div>
    </ModalShell>
  );
}
