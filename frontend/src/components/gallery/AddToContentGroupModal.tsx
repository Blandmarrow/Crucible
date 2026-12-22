import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  contentGroupKeys,
  contentGroupsApi,
  type ContentStrictness,
  type ContentSummary,
  type CustomGroupSpec,
} from "../../api/contentGroups";
import { invalidateContentGroupChatQueries } from "../../constants/queryKeys";
import { apiErrorDetail } from "../../utils/apiError";
import ModalShell from "../common/ModalShell";

const MAX_GROUPS = 100;
const MAX_EXAMPLES = 50;
const NEW_GROUP_SENTINEL = "__new__";

interface Props {
  datasetId: string;
  imageIds: string[];
  overlayClassName: string;
  onClose: () => void;
  onGrouped?: (summary: ContentSummary) => void;
}

/**
 * Compact modal opened from `SelectionToolbar` ("Group examples") to add the currently
 * selected gallery images to an existing custom content group or create a new one, with
 * Save or Save & Regroup.
 */
export default function AddToContentGroupModal({
  datasetId,
  imageIds,
  overlayClassName,
  onClose,
  onGrouped,
}: Props) {
  const qc = useQueryClient();
  const {
    data: cfg,
    isFetching,
    isFetchedAfterMount,
  } = useQuery({
    queryKey: contentGroupKeys.customConfig(datasetId),
    queryFn: () => contentGroupsApi.getCustomConfig(datasetId),
    refetchOnMount: "always",
  });

  const [target, setTarget] = useState<string>(NEW_GROUP_SENTINEL);
  const [userPickedTarget, setUserPickedTarget] = useState(false);
  const [newName, setNewName] = useState("");
  const [newPhrases, setNewPhrases] = useState("");
  const [error, setError] = useState<string | null>(null);

  const ready = isFetchedAfterMount && !isFetching;

  useEffect(() => {
    if (!cfg || !ready || userPickedTarget) return;
    if (cfg.groups.length > 0) {
      setTarget(cfg.groups[0].name);
    } else {
      setTarget(NEW_GROUP_SENTINEL);
    }
  }, [cfg, ready, userPickedTarget]);

  const selectedExisting =
    target !== NEW_GROUP_SENTINEL
      ? (cfg?.groups ?? []).find((g) => g.name === target) ?? null
      : null;

  const existingIds = selectedExisting?.example_image_ids ?? [];
  const existingSet = new Set(existingIds);
  const newUniqueIds = imageIds.filter((id) => !existingSet.has(id));
  const roomLeft = Math.max(0, MAX_EXAMPLES - existingIds.length);
  const willAddCount = target === NEW_GROUP_SENTINEL
    ? Math.min(imageIds.length, MAX_EXAMPLES)
    : Math.min(newUniqueIds.length, roomLeft);
  const willDropCount = target === NEW_GROUP_SENTINEL
    ? Math.max(0, imageIds.length - MAX_EXAMPLES)
    : Math.max(0, newUniqueIds.length - roomLeft);
  const nothingToAdd = target !== NEW_GROUP_SENTINEL && ready && willAddCount === 0;

  const buildNextPayload = (enableTarget: boolean): {
    groups: CustomGroupSpec[];
    strictness: ContentStrictness;
    independent: boolean;
    targetName: string;
    added: number;
  } | null => {
    const existing = cfg?.groups ?? [];
    const independent = Boolean(cfg?.independent);
    let groups: CustomGroupSpec[];
    let targetName: string;
    let added: number;

    if (target === NEW_GROUP_SENTINEL) {
      const cleaned = newName.trim();
      if (!cleaned) {
        setError("Enter a name for the new group.");
        return null;
      }
      if (existing.length >= MAX_GROUPS) {
        setError(`You can have at most ${MAX_GROUPS} custom groups.`);
        return null;
      }
      if (existing.some((g) => g.name.toLowerCase() === cleaned.toLowerCase())) {
        setError(`A group named "${cleaned}" already exists.`);
        return null;
      }
      const phrases = newPhrases
        .split(/[\n,]/)
        .map((s) => s.trim())
        .filter(Boolean);
      const picked = imageIds.slice(0, MAX_EXAMPLES);
      targetName = cleaned;
      added = picked.length;
      groups = [
        ...existing,
        {
          name: cleaned,
          phrases,
          exclude_phrases: [],
          example_image_ids: picked,
          enabled: true,
        },
      ];
    } else {
      const idx = existing.findIndex((g) => g.name === target);
      if (idx === -1) {
        setError("Select a group.");
        return null;
      }
      const prev = existing[idx];
      const merged = [...new Set([...prev.example_image_ids, ...imageIds])].slice(0, MAX_EXAMPLES);
      added = merged.length - prev.example_image_ids.length;
      if (added === 0) {
        setError(
          prev.example_image_ids.length >= MAX_EXAMPLES
            ? `"${prev.name}" already has the maximum ${MAX_EXAMPLES} examples.`
            : `All selected images are already examples for "${prev.name}".`,
        );
        return null;
      }
      targetName = prev.name;
      groups = existing.map((g, i) =>
        i === idx
          ? { ...g, example_image_ids: merged, ...(enableTarget ? { enabled: true } : {}) }
          : g,
      );
    }

    // Only inherit stored strictness when a config has actually been saved before;
    // otherwise follow Decision 22's default (Balanced for 1 group or independent mode, Loose for 2+).
    const enabledCount = groups.filter((g) => g.enabled !== false).length;
    const baseStrictness: ContentStrictness =
      cfg?.updated_at != null ? cfg.strictness : (independent || enabledCount === 1) ? "balanced" : "loose";
    const strictness: ContentStrictness =
      (independent || enabledCount === 1) && baseStrictness === "off" ? "balanced" : baseStrictness;
    setError(null);
    return { groups, strictness, independent, targetName, added };
  };

  const saveMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness; independent: boolean; targetName: string; added: number }) =>
      contentGroupsApi.saveCustomConfig({
        dataset_id: datasetId,
        groups: payload.groups,
        strictness: payload.strictness,
        independent: payload.independent,
      }),
    onSuccess: (nextCfg, vars) => {
      qc.setQueryData(contentGroupKeys.customConfig(datasetId), nextCfg);
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      invalidateContentGroupChatQueries(qc, { groupingChanged: false });
      toast.success(`Added ${vars.added} ${vars.added === 1 ? "example" : "examples"} to "${vars.targetName}"`);
      onClose();
    },
    onError: (err) => setError(apiErrorDetail(err, "Could not save custom group")),
  });

  const runMutation = useMutation({
    mutationFn: (payload: { groups: CustomGroupSpec[]; strictness: ContentStrictness; independent: boolean; targetName: string; added: number }) =>
      contentGroupsApi.regroupCustom({
        dataset_id: datasetId,
        groups: payload.groups,
        strictness: payload.strictness,
        independent: payload.independent,
      }),
    onSuccess: (summary, vars) => {
      qc.setQueryData(contentGroupKeys.summary(datasetId), summary);
      qc.setQueryData(contentGroupKeys.summaryLite(datasetId), summary);
      // Drop cached customConfig instead of only marking stale while unmounting so the
      // next modal open always fetches fresh groups.
      qc.removeQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      invalidateContentGroupChatQueries(qc, { groupingChanged: true });
      onGrouped?.(summary);
      toast.success(`Added ${vars.added} ${vars.added === 1 ? "example" : "examples"} to "${vars.targetName}" and regrouped`);
      onClose();
    },
    onError: (err) => {
      // The server saves the groups before it groups, so a 409/503 here may still have
      // saved them (its message says so): refetch rather than trust the cached copy.
      qc.invalidateQueries({ queryKey: contentGroupKeys.customConfig(datasetId) });
      qc.invalidateQueries({ queryKey: contentGroupKeys.summary(datasetId) });
      invalidateContentGroupChatQueries(qc, { groupingChanged: false });
      setError(apiErrorDetail(err, "Could not regroup images"));
    },
  });

  const pending = saveMutation.isPending || runMutation.isPending;

  return (
    <ModalShell
      label="Add as group examples"
      onClose={() => { if (!pending) onClose(); }}
      closeOnBackdrop={!pending}
      overlayClassName={overlayClassName}
      className="card p-5 w-full max-w-md"
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      <div>
        <h3 style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>Add as group examples</h3>
        <p style={{ margin: "3px 0 0", fontSize: 12.5, color: "var(--fg-mute)" }}>
          Add {imageIds.length.toLocaleString()} selected {imageIds.length === 1 ? "image" : "images"} as example
          {imageIds.length === 1 ? "" : "s"} for a custom content group (up to {MAX_EXAMPLES} per group).
        </p>
      </div>

      {error && (
        <div role="alert" style={{ fontSize: 12.5, color: "var(--bad)" }}>
          {error}
        </div>
      )}

      {!ready ? (
        <div style={{ fontSize: 13, color: "var(--fg-mute)" }}>Loading custom groups…</div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
            <span style={{ color: "var(--fg-mute)" }}>Target group</span>
            <select
              className="select"
              data-testid="add-examples-target"
              value={target}
              onChange={(e) => { setUserPickedTarget(true); setTarget(e.target.value); setError(null); }}
            >
              {(cfg?.groups ?? []).map((g) => (
                <option key={g.name} value={g.name}>
                  {g.name} ({g.enabled === false ? "paused, " : ""}{g.example_image_ids.length}/{MAX_EXAMPLES} examples)
                </option>
              ))}
              <option value={NEW_GROUP_SENTINEL}>+ New custom group…</option>
            </select>
          </label>

          {selectedExisting?.enabled === false && !nothingToAdd && (
            <div style={{ fontSize: 12, color: "var(--fg-mute)" }}>
              This group is paused. <strong>Save</strong> keeps it paused; <strong>Save &amp; Regroup</strong> will enable it.
            </div>
          )}
          {willDropCount > 0 && (
            <div style={{ fontSize: 12, color: "var(--warn)" }}>
              Only {willAddCount} of {imageIds.length} selected images fit within the {MAX_EXAMPLES}-example limit; {willDropCount} will be skipped.
            </div>
          )}
          {nothingToAdd && (
            <div style={{ fontSize: 12, color: "var(--warn)" }}>
              {existingIds.length >= MAX_EXAMPLES
                ? `This group already has ${MAX_EXAMPLES} examples (the maximum).`
                : "All selected images are already examples for this group."}
            </div>
          )}

          {target === NEW_GROUP_SENTINEL && (
            <>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
                <span style={{ color: "var(--fg-mute)" }}>New group name</span>
                <input
                  className="input"
                  data-testid="add-examples-new-name"
                  placeholder="e.g. Characters"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  maxLength={120}
                />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12.5 }}>
                <span style={{ color: "var(--fg-mute)" }}>CLIP match phrases (optional)</span>
                <input
                  className="input"
                  placeholder="Optional visual phrases, comma-separated"
                  value={newPhrases}
                  onChange={(e) => setNewPhrases(e.target.value)}
                />
              </label>
            </>
          )}
        </div>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, paddingTop: 6, borderTop: "1px solid var(--line)" }}>
        <button type="button" className="btn sm" onClick={onClose} disabled={pending}>Cancel</button>
        <button
          type="button"
          className="btn sm"
          data-testid="add-examples-save"
          disabled={pending || !ready || nothingToAdd}
          onClick={() => {
            const p = buildNextPayload(false);
            if (p) saveMutation.mutate(p);
          }}
        >
          {saveMutation.isPending ? "Saving…" : "Save"}
        </button>
        <button
          type="button"
          className="btn sm primary"
          data-testid="add-examples-run"
          disabled={pending || !ready || nothingToAdd}
          onClick={() => {
            const p = buildNextPayload(true);
            if (p) runMutation.mutate(p);
          }}
        >
          {runMutation.isPending ? "Grouping…" : "Save & Regroup"}
        </button>
      </div>
    </ModalShell>
  );
}
