import { useState, useEffect } from "react";
import { useQueryClient, useMutation } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { apiErrorDetail } from "../../utils/apiError";
import { Trash2 } from "lucide-react";
import { datasetExportsKey } from "../../api/export";
import { trainingRunsKey } from "../../api/training";
import { versioningApi } from "../../api/versioning";
import { useJobSSE } from "../../hooks/useSSE";
import { useModalBehavior } from "../../hooks/useModalBehavior";
import { useJobStore } from "../../store/jobStore";
import { BRANCH_SNAPSHOT_KEY } from "../../constants/storage";
import JobProgressBar from "../common/JobProgressBar";
import type { Branch } from "../../types";
import { showRestoreSummaryToast } from "../../utils/restoreToast";

interface Props {
  datasetId: string;
  branches: Branch[];
  activeBranchId: string | undefined;
  currentBranchId: string | undefined;
  onSelect: (branchId: string) => void;
}

function readSnapshotPref(): "ask" | "auto" {
  return localStorage.getItem(BRANCH_SNAPSHOT_KEY) === "auto" ? "auto" : "ask";
}

function SnapshotPrompt({
  message,
  onYes,
  onNo,
  onDismiss,
}: {
  message: string;
  onYes: () => void;
  onNo: () => void;
  /** Escape — backs out of the whole operation, since neither answer is a "cancel". */
  onDismiss: () => void;
}) {
  const { overlayProps, panelProps } = useModalBehavior({ onClose: onDismiss, label: message });
  return (
    <div
      style={{
        position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)",
        display: "flex", alignItems: "center", justifyContent: "center", zIndex: 300,
      }}
      {...overlayProps}
    >
      <div className="panel" style={{ width: 380, padding: 0 }} {...panelProps}>
        <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <p style={{ margin: 0, fontSize: 13 }}>{message}</p>
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button className="btn ghost" onClick={onNo}>No, skip snapshot</button>
            <button className="btn primary" onClick={onYes}>Yes, create snapshot</button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** Module scope, not inline JSX: the modal behavior hook mounts and unmounts with
 *  the dialog, so it has to live in a component that does the same. */
function DeleteBranchPrompt({
  branches, selectedId, selectedName, onSelect, onClose, onDelete,
}: {
  branches: Branch[];
  selectedId: string;
  selectedName: string;
  onSelect: (id: string) => void;
  onClose: () => void;
  onDelete: () => void;
}) {
  const { overlayProps, panelProps } = useModalBehavior({ onClose, label: "Delete branch" });
  return (
    <div
      style={{
        position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)",
        display: "flex", alignItems: "center", justifyContent: "center", zIndex: 300,
      }}
      {...overlayProps}
    >
      <div className="panel" style={{ width: 400, padding: 0 }} {...panelProps}>
        <div className="panel-h" style={{ padding: "12px 16px" }}>
          <span style={{ fontWeight: 600, fontSize: 14 }}>Delete Branch</span>
        </div>
        <div className="panel-b" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div>
            <label style={{ fontSize: 12, color: "var(--fg-mute)", display: "block", marginBottom: 6 }}>
              Branch to delete
            </label>
            <select
              className="select"
              style={{ width: "100%" }}
              value={selectedId}
              onChange={(e) => onSelect(e.target.value)}
            >
              {branches.map((b) => (
                <option key={b.id} value={b.id}>{b.name}</option>
              ))}
            </select>
          </div>
          <p style={{ margin: 0, fontSize: 13, color: "var(--fg-mute)" }}>
            All snapshots on this branch will be permanently deleted. This cannot be undone.
          </p>
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
            <button className="btn ghost" onClick={onClose}>Cancel</button>
            <button className="btn danger" disabled={!selectedId} onClick={onDelete}>
              Delete "{selectedName}"
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function BranchSelector({ datasetId, branches, activeBranchId, currentBranchId, onSelect }: Props) {
  const qc = useQueryClient();
  const [showNew, setShowNew] = useState(false);
  const [newName, setNewName] = useState("");
  const [checkoutJobId, setCheckoutJobId] = useState<string | null>(null);
  const [pendingBranchId, setPendingBranchId] = useState<string | null>(null);

  const [checkoutPrompt, setCheckoutPrompt] = useState<string | null>(null);
  const [createPrompt, setCreatePrompt] = useState<string | null>(null);
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deleteBranchId, setDeleteBranchId] = useState<string>("");

  const deletableBranches = branches.filter((b) => b.id !== currentBranchId);

  const deleteMutation = useMutation({
    mutationFn: (branchId: string) => versioningApi.deleteBranch(datasetId, branchId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["branches", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
      qc.invalidateQueries({ queryKey: ["versions", datasetId] });
      qc.invalidateQueries({ queryKey: trainingRunsKey(datasetId) });
      qc.invalidateQueries({ queryKey: datasetExportsKey(datasetId) });
      qc.invalidateQueries({ queryKey: ["training-run"] });
      qc.invalidateQueries({ queryKey: ["chat-preview"] });
      toast.success("Branch deleted");
    },
    onError: (err: unknown) => {
      toast.error(apiErrorDetail(err, "Delete failed"));
    },
  });

  useJobSSE(checkoutJobId);
  const checkoutProgress = useJobStore((s) =>
    checkoutJobId ? s.activeJobs.get(checkoutJobId) : undefined
  );

  useEffect(() => {
    if (checkoutProgress?.status === "completed") {
      qc.invalidateQueries({ queryKey: ["branches", datasetId] });
      qc.invalidateQueries({ queryKey: ["datasets"] });
      qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      qc.invalidateQueries({ queryKey: ["image"] });
      qc.invalidateQueries({ queryKey: ["caption"] });
      qc.invalidateQueries({ queryKey: ["dataset-stats", datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-stats", datasetId] });
      qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] });
      qc.invalidateQueries({ queryKey: ["attributes", datasetId] });
      qc.invalidateQueries({ queryKey: ["score-values", datasetId] });
      qc.invalidateQueries({ queryKey: ["tag-cooccurrence", datasetId] });
      // Checkout is a restore underneath, and a partial one still switches
      // branch: the toast reads result_data and warns (GPT-025).
      if (checkoutJobId) showRestoreSummaryToast(checkoutJobId, "Switched branch");
      if (pendingBranchId) onSelect(pendingBranchId);
      setPendingBranchId(null);
      setCheckoutJobId(null);
    } else if (checkoutProgress?.status === "failed") {
      // The job's error message says *why* — e.g. a restore refused for an
      // unsafe snapshot path, which changed nothing and keeps this branch.
      toast.error(
        "Branch checkout failed" + (checkoutProgress.message ? `: ${checkoutProgress.message}` : ""),
      );
      setPendingBranchId(null);
      setCheckoutJobId(null);
    }
  }, [checkoutProgress?.status, checkoutProgress?.message, checkoutJobId, qc, datasetId, onSelect, pendingBranchId]);

  async function doCheckout(branchId: string, preRestoreSnapshot: boolean) {
    setPendingBranchId(branchId);
    try {
      const result = await versioningApi.checkoutBranch(datasetId, branchId, preRestoreSnapshot);
      setCheckoutJobId(result.job_id);
    } catch (err) {
      toast.error(apiErrorDetail(err, "Checkout failed"));
      setPendingBranchId(null);
    }
  }

  function handleSelect(e: React.ChangeEvent<HTMLSelectElement>) {
    const val = e.target.value;
    if (val === "__new__") {
      setShowNew(true);
      return;
    }
    if (val === (activeBranchId ?? branches[0]?.id)) return;
    if (readSnapshotPref() === "ask") {
      setCheckoutPrompt(val);
    } else {
      doCheckout(val, true);
    }
  }

  async function doCreateBranch(name: string, includeSnapshot: boolean) {
    try {
      const result = await versioningApi.createBranch(datasetId, name, undefined, includeSnapshot);
      if ("job_id" in result) {
        toast.success("Creating branch…");
      } else {
        qc.invalidateQueries({ queryKey: ["branches", datasetId] });
        onSelect(result.id);
        toast.success(`Branch '${name}' created`);
        // pre_restore_snapshot=false: branch was just created from current state, no snapshot needed
        doCheckout(result.id, false);
      }
      setShowNew(false);
      setNewName("");
    } catch (err) {
      toast.error(apiErrorDetail(err, "Failed to create branch"));
    }
  }

  function handleCreateBranch(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = newName.trim();
    if (!trimmed) return;
    if (readSnapshotPref() === "ask") {
      setCreatePrompt(trimmed);
    } else {
      doCreateBranch(trimmed, true);
    }
  }

  function openDeleteModal() {
    setDeleteBranchId(deletableBranches[0]?.id ?? "");
    setShowDeleteModal(true);
  }

  const effectiveBranchId = activeBranchId ?? branches[0]?.id ?? "";
  const deleteBranchName = branches.find((b) => b.id === deleteBranchId)?.name ?? "";

  return (
    <>
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        {showNew ? (
          <form onSubmit={handleCreateBranch} style={{ display: "flex", gap: 6 }}>
            <input
              className="input"
              style={{ height: 28, fontSize: 12, padding: "0 8px" }}
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="Branch name"
              autoFocus
            />
            <button type="submit" className="btn sm primary" disabled={!newName.trim()}>Create</button>
            <button type="button" className="btn sm ghost" onClick={() => setShowNew(false)}>Cancel</button>
          </form>
        ) : (
          <>
            <select
              className="select"
              style={{ height: 28, fontSize: 12, paddingLeft: 8 }}
              value={effectiveBranchId}
              onChange={handleSelect}
              disabled={!!checkoutJobId}
            >
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}{b.id === effectiveBranchId ? " ●" : ""}
                </option>
              ))}
              <option value="__new__">+ New branch…</option>
            </select>
            <button
              className="icon-btn"
              title={deletableBranches.length === 0 ? "No other branches to delete" : "Delete a branch"}
              disabled={deletableBranches.length === 0 || !!checkoutJobId}
              style={{ color: "var(--bad)", opacity: deletableBranches.length === 0 ? 0.35 : 1 }}
              onClick={openDeleteModal}
            >
              <Trash2 size={14} />
            </button>
          </>
        )}
        {checkoutJobId && (
          <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>
            {checkoutProgress?.percent != null ? `${Math.round(checkoutProgress.percent)}%` : "Switching…"}
          </span>
        )}
      </div>

      {checkoutJobId && (
        <div style={{
          position: "fixed", bottom: 24, right: 24, zIndex: 250,
          width: 280, background: "var(--surface-2)", border: "1px solid var(--line)",
          borderRadius: "var(--r)", padding: "12px 14px", boxShadow: "var(--shadow-lg)",
        }}>
          <div style={{ fontSize: 12, fontWeight: 500, marginBottom: 8, color: "var(--fg)" }}>
            Switching branch…
          </div>
          <JobProgressBar
            message={checkoutProgress?.message ?? checkoutProgress?.current_item ?? "Restoring files…"}
            percent={checkoutProgress?.percent ?? 0}
          />
        </div>
      )}

      {checkoutPrompt && (
        <SnapshotPrompt
          message="Save the current state as a snapshot before switching branches?"
          onYes={() => { setCheckoutPrompt(null); doCheckout(checkoutPrompt, true); }}
          onNo={() => { setCheckoutPrompt(null); doCheckout(checkoutPrompt, false); }}
          onDismiss={() => setCheckoutPrompt(null)}
        />
      )}

      {createPrompt && (
        <SnapshotPrompt
          message={`Create an initial snapshot for branch "${createPrompt}"?`}
          onYes={() => { const n = createPrompt; setCreatePrompt(null); doCreateBranch(n, true); }}
          onNo={() => { const n = createPrompt; setCreatePrompt(null); doCreateBranch(n, false); }}
          onDismiss={() => setCreatePrompt(null)}
        />
      )}

      {showDeleteModal && (
        <DeleteBranchPrompt
          branches={deletableBranches}
          selectedId={deleteBranchId}
          selectedName={deleteBranchName}
          onSelect={setDeleteBranchId}
          onClose={() => setShowDeleteModal(false)}
          onDelete={() => {
            deleteMutation.mutate(deleteBranchId);
            setShowDeleteModal(false);
          }}
        />
      )}
    </>
  );
}
