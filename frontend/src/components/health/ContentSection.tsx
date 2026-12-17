import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ChevronDown, ChevronRight } from "lucide-react";
import {
  contentGroupKeys,
  contentGroupName,
  contentGroupsApi,
  type ContentGroup,
  type ContentSummary,
  type ContentTypical,
} from "../../api/contentGroups";
import { imagesApi } from "../../api/images";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { apiErrorDetail } from "../../utils/apiError";
import { formatTimeAgo } from "../../utils/duration";
import { encodeFilterLink } from "../../utils/filterLink";

// `filterLink.ts`'s LABEL_MAX is 200; a name of three long tags can pass it, and the link
// would then be refused whole.
const chipLabel = (g: ContentGroup) => {
  const label = `Content: ${contentGroupName(g)}`;
  return label.length > 200 ? `${label.slice(0, 199)}…` : label;
};
const pct = (share: number) => `${(share * 100).toFixed(1)}%`;
const plural = (n: number, one: string, many: string) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/**
 * The Health page's Content section (M12 batch H, H2b): the dataset's images grouped by
 * what they show, from their stored CLIP vectors. Shown for a person to judge with the
 * thumbnails, never as a finding (ruling 16): a group can be loose, and its images show it.
 * A group opens in the gallery as a link chip, where its Typical select narrows it to the
 * quarter nearest or farthest from its centre. See docs/dev/analyst/content-groups.md.
 */
export default function ContentSection({ datasetId }: { datasetId: string }) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();
  const key = contentGroupKeys.summary(datasetId);
  const { data, error, isLoading } = useQuery({ queryKey: key, queryFn: () => contentGroupsApi.summary(datasetId) });
  const regroup = useMutation({
    mutationFn: () => contentGroupsApi.regroup(datasetId),
    onSuccess: (summary) => {
      qc.setQueryData(key, summary);
      // Every group of the old grouping is gone. The gallery chip's lookups and the
      // gallery's own queries on a group are refetched, or the app's 30 s staleTime would
      // keep showing a replaced group, and its old tiles, as live.
      qc.invalidateQueries({ queryKey: contentGroupKeys.groups() });
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
    },
    onError: (err) => toast.error(apiErrorDetail(err, "Could not group the images")),
  });

  const openQuality = () => go(`/datasets/${datasetId}/quality`, { page: "quality", datasetId });
  const openGroup = (g: ContentGroup, typical?: ContentTypical) => {
    const filter = encodeFilterLink({
      label: chipLabel(g),
      spec: { content_group: g.id, ...(typical ? { content_typical: typical } : {}) },
    });
    go(`/datasets/${datasetId}/gallery?filter=${filter}`, { page: "gallery", datasetId, filter });
  };

  const grouped = !!data?.grouping;
  return (
    <section aria-labelledby="content-h" data-testid="content-section" style={{ display: "flex", flexDirection: "column", gap: 10, paddingTop: 16, borderTop: "1px solid var(--line)" }}>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 12, flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 420px" }}>
          <h2 id="content-h" style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Content</h2>
          <p style={{ margin: "3px 0 0", fontSize: 12.5, color: "var(--fg-mute)" }}>
            Images grouped by what they show, from their stored CLIP vectors. Runs on this computer and changes no image.
            Groups can be loose, so judge each one by its thumbnails.
          </p>
        </div>
        {grouped && (
          <button className="btn sm" disabled={regroup.isPending} onClick={() => regroup.mutate()} title="Group the images again, replacing these groups">
            {regroup.isPending ? "Grouping…" : "Regroup"}
          </button>
        )}
      </div>

      {error ? (
        <div className="card" style={{ padding: 14, color: "var(--bad)", fontSize: 13 }}>{apiErrorDetail(error, "Could not load the content groups")}</div>
      ) : isLoading || !data ? (
        <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading the content groups…</div>
      ) : grouped ? (
        <Grouped data={data} onOpenGroup={openGroup} onOpenQuality={openQuality} />
      ) : (
        <NotGrouped data={data} pending={regroup.isPending} onGroup={() => regroup.mutate()} onOpenQuality={openQuality} />
      )}
    </section>
  );
}

function NotGrouped({ data, pending, onGroup, onOpenQuality }: {
  data: ContentSummary;
  pending: boolean;
  onGroup: () => void;
  onOpenQuality: () => void;
}) {
  const tooFew = data.with_vector < data.min_vectors;
  return (
    <div className="card" data-testid={tooFew ? "content-too-few" : "content-not-grouped"} style={{ padding: 16, display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap", borderStyle: "dashed" }}>
      <div style={{ flex: "1 1 420px", display: "flex", flexDirection: "column", gap: 4 }}>
        <strong style={{ fontSize: 14 }}>{tooFew ? "Too few CLIP vectors to group" : "Not grouped yet"}</strong>
        <span style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
          {tooFew
            ? `Only ${data.with_vector.toLocaleString()} of ${plural(data.image_total, "image has", "images have")} one, and grouping needs at least ${data.min_vectors}. The Quality page's CLIP embeddings check adds them on the GPU.`
            : `${data.with_vector.toLocaleString()} of ${plural(data.image_total, "image has", "images have")} a CLIP vector. Grouping takes a few seconds and changes no image.`}
        </span>
      </div>
      {tooFew ? (
        <button className="btn sm primary" onClick={onOpenQuality}>Add CLIP vectors on Quality</button>
      ) : (
        <button className="btn sm primary" disabled={pending} onClick={onGroup}>{pending ? "Grouping…" : "Group images"}</button>
      )}
    </div>
  );
}

function Grouped({ data, onOpenGroup, onOpenQuality }: {
  data: ContentSummary;
  onOpenGroup: (g: ContentGroup, typical?: ContentTypical) => void;
  onOpenQuality: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [view, setView] = useState<ContentTypical>("most");
  const grouping = data.grouping!;
  const changed = data.changed ?? { added: 0, removed: 0, cleared: 0 };
  const changedTotal = changed.added + changed.removed + changed.cleared;
  const live = data.groups.reduce((n, g) => n + g.live_size, 0);
  // Images with no vector and not grouped: an edited member lost its vector but is still
  // in its group, and the changed-since line counts it as edited.
  const missing = data.image_total - data.with_vector - changed.cleared;
  const changedParts = [
    changed.added && `${changed.added.toLocaleString()} added`,
    changed.removed && `${changed.removed.toLocaleString()} removed`,
    changed.cleared && `${changed.cleared.toLocaleString()} edited`,
  ].filter(Boolean).join(", ");

  return (
    <>
      <div className="card" data-testid="content-coverage" style={{ padding: "8px 12px", display: "flex", gap: "6px 16px", flexWrap: "wrap", fontSize: 12, color: "var(--fg-mute)" }}>
        <span><span className="mono" style={{ color: "var(--fg)" }}>{live.toLocaleString()}</span> of {plural(data.image_total, "image", "images")} grouped</span>
        {missing > 0 && (
          <span>
            {plural(missing, "has", "have")} no CLIP vector ·{" "}
            <button type="button" className="link-btn" onClick={onOpenQuality}>Add them on Quality</button>
          </span>
        )}
        <span title={new Date(grouping.created_at).toLocaleString()}>
          Grouped {formatTimeAgo(grouping.created_at)}
          {changedTotal > 0 && (
            <span style={{ color: "var(--warn)" }} data-testid="content-changed">
              {" "}· {plural(changedTotal, "image", "images")} changed since ({changedParts}). Regroup to include them.
            </span>
          )}
        </span>
        <span style={{ marginLeft: "auto" }}>{plural(data.groups.length, "group", "groups")} · largest first when grouped</span>
      </div>

      <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 8 }}>
        {data.groups.map((g) => (
          <GroupRow
            key={g.id}
            g={g}
            open={open === g.id}
            view={view}
            onToggle={() => setOpen(open === g.id ? null : g.id)}
            onView={setView}
            onOpen={(typical) => onOpenGroup(g, typical)}
          />
        ))}
      </ul>
    </>
  );
}

function Thumb({ id, size }: { id: string; size?: number }) {
  return (
    <img
      src={imagesApi.thumbnailUrl(id)}
      alt=""
      loading="lazy"
      style={{
        width: size ?? "100%", height: size, aspectRatio: "1", objectFit: "cover",
        borderRadius: 5, background: "var(--surface-2)", display: "block",
      }}
    />
  );
}

function GroupRow({ g, open, view, onToggle, onView, onOpen }: {
  g: ContentGroup;
  open: boolean;
  view: ContentTypical;
  onToggle: () => void;
  onView: (v: ContentTypical) => void;
  onOpen: (typical?: ContentTypical) => void;
}) {
  const name = contentGroupName(g);
  const bodyId = `content-group-${g.id}`;
  const shown = view === "most" ? g.most_typical : g.least_typical;
  return (
    <li className="card" data-testid="content-group" style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-controls={bodyId}
          style={{ font: "inherit", background: "none", border: "none", padding: 0, cursor: "pointer", display: "flex", alignItems: "center", gap: 8, textAlign: "left", flex: "0 1 200px", minWidth: 120, color: "var(--fg)" }}
        >
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          <span data-testid="content-group-name" style={{ fontSize: 13.5, fontWeight: 500, color: g.name ? "var(--fg)" : "var(--fg-mute)" }}>{name}</span>
        </button>
        <div style={{ flex: "1 1 140px", minWidth: 100, display: "flex", flexDirection: "column", gap: 4 }}>
          <div style={{ height: 8, background: "var(--surface-2)", borderRadius: 4 }} aria-hidden="true">
            <div style={{ height: "100%", width: pct(g.share), background: "var(--accent)", borderRadius: 4 }} />
          </div>
          <div style={{ display: "flex", gap: 8, fontSize: 12, color: "var(--fg-mute)" }}>
            <span className="mono" style={{ color: "var(--fg)" }}>{pct(g.share)}</span>
            <span className="mono" data-testid="content-group-count">{plural(g.live_size, "image", "images")}</span>
          </div>
        </div>
        <div role="group" style={{ display: "flex", gap: 4 }} aria-label="Six images near the group's centre">
          {g.most_typical.slice(0, 6).map((id) => <Thumb key={id} id={id} size={30} />)}
        </div>
        {g.live_size > 0 ? (
          <button className="btn sm" onClick={() => onOpen()} aria-label={`Show in gallery: ${name}`}>Show in gallery</button>
        ) : (
          <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>Every image has left this group</span>
        )}
      </div>

      {open && g.live_size > 0 && (
        <div id={bodyId} style={{ display: "flex", flexDirection: "column", gap: 10, padding: "10px 0 2px 18px", borderTop: "1px solid var(--line)" }}>
          <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <div className="seg" role="group" aria-label="Which images">
              <button type="button" aria-pressed={view === "most"} onClick={() => onView("most")}>Most typical</button>
              <button type="button" aria-pressed={view === "least"} onClick={() => onView("least")}>Least typical</button>
            </div>
            <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>
              {view === "most"
                ? "Nearest the centre: what the group is, and where repeats pile up."
                : "Farthest from the centre: the odd ones out, or images that belong elsewhere."}
            </span>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(12, minmax(0, 1fr))", gap: 6, maxWidth: 820 }}>
            {shown.map((id) => <Thumb key={id} id={id} />)}
          </div>
          <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)", maxWidth: 820 }}>{whyName(g)}</p>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button className="btn sm" onClick={() => onOpen("most")}>Open most typical 25% in gallery</button>
            <button className="btn sm" onClick={() => onOpen("least")}>Open least typical 25%</button>
          </div>
        </div>
      )}
    </li>
  );
}

/** Why the group has its name, from the terms' shares. */
function whyName(g: ContentGroup): string {
  if (!g.name || g.terms.length === 0) {
    return "No name: too few of these images have captions, or no word stands out against the rest. Judge it by its thumbnails.";
  }
  const source = g.category === "Tags" ? "the tags" : "the caption words";
  const terms = g.terms.map((t) => `${t.term} (${Math.round(t.group * 100)}% here, ${Math.round(t.rest * 100)}% elsewhere)`);
  return `Named from ${source} this group has far more often than the rest: ${terms.join(", ")}.`;
}
