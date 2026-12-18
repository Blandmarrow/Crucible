import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import {
  chatKey, chatPreviewKey, chatsApi, NOTE_SECTION_LABELS, SETTING_FIELD_LABELS,
  type NoteSection, type Proposal, type SettingField,
} from "../../api/chats";
import { datasetsApi } from "../../api/datasets";
import type { Finding } from "../../api/health";
import { APP_NOTES_KEY, datasetNotesKey, type NoteItem } from "../../api/notes";
import { licenseInfo } from "../../constants/licenses";
import { invalidateProvenanceScope } from "../../constants/queryKeys";
import type { Dataset } from "../../types";
import { apiErrorDetail } from "../../utils/apiError";

const OP_LABEL: Record<"add" | "edit" | "remove", string> = { add: "Add to", edit: "Change in", remove: "Remove from" };
const DONE_LABEL: Record<Proposal["op"], string> = {
  add: "Added", edit: "Changed", remove: "Removed", set: "Set", dismiss: "Dismissed",
};

/** A `set` field's value as the proposals compare it: a string, "" when unset. */
function fieldValue(ds: Dataset, field: SettingField): string {
  if (field === "target_resolution") return ds.target_resolution ? String(ds.target_resolution) : "";
  if (field === "caption_token_limit") return ds.caption_token_limit ? String(ds.caption_token_limit) : "";
  return (field === "goal" ? ds.goal : ds.license) ?? "";
}

/** A `set` value as the card shows it. */
function shown(field: SettingField, value: string): string {
  if (!value) return "not set";
  if (field === "target_resolution") return `${value}px short side`;
  if (field === "caption_token_limit") return `${value} tokens`;
  if (field === "license") return `${licenseInfo(value).label} (${value})`;
  return value;
}

/** A reply's suggested changes, each waiting for the user: to the notes, to the
 *  dataset's goal, target resolution, caption token limit or default licence, or a
 *  finding's dismissal.
 *  Nothing changes until Accept; Undo reverses an accepted change, or brings back a
 *  rejected suggestion. See docs/dev/analyst/proposals.md. */
export default function ProposalList({ chatId, datasetId, proposals, liveNotes, findings }: {
  chatId: string;
  datasetId: string;
  proposals: Proposal[];
  /** The notes as they are now, by id, or null while they load: an edit or removal
   *  whose note has gone or changed is shown as out of date before the server says so. */
  liveNotes: Map<string, NoteItem> | null;
  /** The dataset's findings, active and dismissed, by id: a dismissal names its title. */
  findings: Map<string, Finding>;
}) {
  if (!proposals.length) return null;
  const notesOnly = proposals.every((p) => p.op === "add" || p.op === "edit" || p.op === "remove");
  return (
    <section aria-label={notesOnly ? "Suggested notes" : "Suggested changes"} style={{ marginTop: 10 }}>
      <div style={{ fontSize: 12, color: "var(--fg-mute)", marginBottom: 6 }}>
        {notesOnly ? "Suggested notes" : "Suggested changes"}. Nothing changes until you accept.
      </div>
      <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
        {proposals.map((p) => (
          <ProposalRow key={p.id} chatId={chatId} datasetId={datasetId} proposal={p} liveNotes={liveNotes} findings={findings} />
        ))}
      </ul>
    </section>
  );
}

function ProposalRow({ chatId, datasetId, proposal: p, liveNotes, findings }: {
  chatId: string;
  datasetId: string;
  proposal: Proposal;
  liveNotes: Map<string, NoteItem> | null;
  findings: Map<string, Finding>;
}) {
  const qc = useQueryClient();
  const isSet = p.op === "set";
  // The same query as the Health page's, so a set row sees the value as it is now.
  const { data: dataset } = useQuery({
    queryKey: ["dataset", datasetId],
    queryFn: () => datasetsApi.get(datasetId),
    enabled: isSet,
  });
  const act = useMutation({
    mutationFn: (action: "accept" | "reject" | "undo") => chatsApi.actOnProposal(chatId, p.id, action),
    onSettled: async () => {
      if (isSet) {
        // The dataset first: a chat that refetched before it would show the undone row
        // as pending against the accepted value, out of date for a moment. A default
        // licence is the effective licence of every image without its own, so it reaches
        // every provenance view; the goal and target reach the findings, and the caption
        // token limit the Stats token buckets too.
        await qc.invalidateQueries({ queryKey: ["dataset", datasetId] });
        if (p.section === "license") invalidateProvenanceScope(qc);
        else qc.invalidateQueries({ queryKey: ["datasets"] });
        if (p.section === "caption_token_limit") qc.invalidateQueries({ queryKey: ["dataset-stats", datasetId] });
      } else if (p.op !== "dismiss") {
        // Awaited, like every refetch here: the mutation stays pending until they are
        // all back, and the row's checks wait for that (`settling` below).
        await qc.invalidateQueries({ queryKey: p.section === "about_me" ? APP_NOTES_KEY : datasetNotesKey(datasetId) });
      } else {
        await Promise.all([
          qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] }),
          qc.invalidateQueries({ queryKey: datasetNotesKey(datasetId) }),
        ]);
      }
      await Promise.all([
        qc.invalidateQueries({ queryKey: chatKey(chatId) }),
        // A dismissal note, added or removed, moves its finding; the notes are context.
        qc.invalidateQueries({ queryKey: ["dataset-health", datasetId] }),
        qc.invalidateQueries({ queryKey: chatPreviewKey(chatId) }),
      ]);
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not apply the suggestion")),
  });

  const field = isSet ? (p.section as SettingField) : null;
  const target = p.target_item_id ? liveNotes?.get(p.target_item_id) : undefined;
  const finding = p.finding_id ? findings.get(p.finding_id) : undefined;
  // Gone, or changed by hand since: the server would refuse it as out of date too. A
  // finding to dismiss is out of date once it is dismissed and has not resurfaced.
  // While the row's own Accept, Reject or Undo settles, its refetches come back one by
  // one, and a check read against half of them flickers "out of date" or loses Undo
  // for a moment, whatever their order. So the checks wait until all are back.
  const settling = act.isPending;
  const changed = !settling && p.status === "pending" && (
    field
      ? !!dataset && fieldValue(dataset, field) !== (p.target_text ?? "")
      : p.op === "dismiss"
        ? findings.size > 0 && (!finding || (!!finding.dismissal && !finding.resurfaced))
        : (p.op === "edit" || p.op === "remove") && !!liveNotes && (!target || target.text !== p.target_text)
  );
  // A resurfaced finding's dismissal is replaced by this one: show the reason that goes.
  const replaced = p.op === "dismiss" && p.status === "pending" && finding?.resurfaced ? finding.dismissal?.reason : undefined;
  // An accepted change whose Undo the server would refuse (note_proposals.undo): the
  // field or the note it wrote has been changed by hand since. A removal is never
  // refused for a note this page can see, so it keeps its Undo; so does any row while
  // the notes load.
  const applied = p.applied_item_id ? liveNotes?.get(p.applied_item_id) : undefined;
  const value = (p.new_text ?? "").trim();
  const undoBlocked = !settling && p.status === "accepted" && (
    field
      ? !!dataset && fieldValue(dataset, field) !== value
      : p.op === "remove" || !liveNotes
        ? false
        : p.op === "add"
          ? !!applied && applied.text !== value
          : !applied || applied.text !== value
  );
  const undoBlockedText = field
    ? "That setting has been changed since; change it by hand instead."
    : p.op === "dismiss"
      ? "That dismissal has been edited or removed since; change it on the Health page instead."
      : p.op === "add"
        ? "That note has been edited since; remove it by hand instead."
        : "That note has changed since; edit it by hand instead.";
  const stale = p.status === "stale" || changed;
  // Removing a dismissal brings its health finding back: say so on the card.
  const dismissal = p.op === "remove" && p.status === "pending" && !!target?.finding_id;
  const muted = p.status === "rejected" || stale;

  const heading = field ? (
    <>Set <strong style={{ color: "var(--fg)" }}>{SETTING_FIELD_LABELS[field]}</strong></>
  ) : p.op === "dismiss" ? (
    <>Dismiss the finding <strong style={{ color: "var(--fg)" }}>{finding?.title ?? p.finding_id}</strong></>
  ) : (
    <>
      {OP_LABEL[p.op as "add" | "edit" | "remove"]}{" "}
      <strong style={{ color: "var(--fg)" }}>{NOTE_SECTION_LABELS[p.section as NoteSection]}</strong>
    </>
  );
  const before = field
    ? shown(field, p.target_text ?? "")
    : p.op === "edit" || p.op === "remove" ? p.target_text : replaced ? `Reason: ${replaced}` : null;
  const after = field ? shown(field, p.new_text ?? "") : p.op === "remove" ? null : p.new_text;
  const staleText = field
    ? "Out of date: that setting has been changed since."
    : p.op === "dismiss"
      ? "Out of date: that finding is gone or has been dismissed since."
      : "Out of date: that note has been removed or changed since.";

  return (
    <li
      className="card"
      data-testid="proposal"
      data-status={stale ? "stale" : p.status}
      data-undoable={p.status === "accepted" ? String(!undoBlocked) : undefined}
      style={{ padding: "8px 12px", display: "flex", gap: 10, alignItems: "flex-start", opacity: muted ? 0.7 : 1 }}
    >
      <div style={{ flex: 1, minWidth: 0, fontSize: 12.5 }}>
        <div style={{ color: "var(--fg-mute)", marginBottom: 3 }}>{heading}</div>
        {before !== null && (
          <div style={{ color: "var(--bad)", textDecoration: p.op === "remove" || field || replaced ? "line-through" : undefined, overflowWrap: "anywhere" }}>
            <span aria-hidden>− </span>{before}
          </div>
        )}
        {after && (
          <div style={{ color: "var(--good)", overflowWrap: "anywhere" }}>
            <span aria-hidden>+ </span>{p.op === "dismiss" ? `Reason: ${after}` : after}
          </div>
        )}
        {field === "license" && p.count_at_proposal !== null && p.status === "pending" && !stale && (
          <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 3 }}>
            {p.count_at_proposal === 1 ? "1 image uses" : `${p.count_at_proposal.toLocaleString()} images use`} the
            default licence (counted when suggested); this changes theirs too.
          </div>
        )}
        {dismissal && !stale && (
          <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 3 }}>
            This note dismisses a health finding; removing it brings the finding back.
          </div>
        )}
        {stale && <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 3 }}>{staleText}</div>}
        {undoBlocked && <div style={{ fontSize: 11.5, color: "var(--warn)", marginTop: 3 }}>{undoBlockedText}</div>}
      </div>
      <div style={{ display: "flex", gap: 6, alignItems: "center", flexShrink: 0 }}>
        {p.status === "pending" && !stale && (
          <>
            <button className="btn sm primary" disabled={act.isPending} onClick={() => act.mutate("accept")}>Accept</button>
            <button className="btn sm ghost" disabled={act.isPending} onClick={() => act.mutate("reject")}>Reject</button>
          </>
        )}
        {(p.status === "accepted" || p.status === "rejected") && (
          <>
            <span style={{ fontSize: 12, color: p.status === "accepted" ? "var(--good)" : "var(--fg-dim)" }}>
              {p.status === "accepted" ? DONE_LABEL[p.op] : "Rejected"}
            </span>
            {!undoBlocked && (
              <button className="btn sm ghost" disabled={act.isPending} onClick={() => act.mutate("undo")}>Undo</button>
            )}
          </>
        )}
      </div>
    </li>
  );
}
