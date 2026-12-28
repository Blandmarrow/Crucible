import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { ChevronDown, ChevronRight, Search, SlidersHorizontal } from "lucide-react";
import {
  STRICTNESS_LABELS,
  contentGroupKeys,
  contentGroupName,
  contentGroupsApi,
  type ContentGroup,
  type ContentGroupingMode,
  type ContentSummary,
  type ContentTypical,
} from "../../api/contentGroups";
import { imagesApi } from "../../api/images";
import { invalidateContentGroupChatQueries } from "../../constants/queryKeys";
import { usePaneNavigate } from "../../hooks/usePaneNavigate";
import { apiErrorDetail } from "../../utils/apiError";
import { formatTimeAgo } from "../../utils/duration";
import { encodeFilterLink } from "../../utils/filterLink";
import ContentGroupsModal from "../content/ContentGroupsModal";

// `filterLink.ts`'s LABEL_MAX is 200; a name of three long tags can pass it, and the link
// would then be refused whole.
const chipLabel = (g: ContentGroup) => {
  const label = `Content: ${contentGroupName(g)}`;
  return label.length > 200 ? `${label.slice(0, 199)}…` : label;
};
const pct = (share: number) => `${(share * 100).toFixed(1)}%`;
const plural = (n: number, one: string, many: string) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

type GroupSortMode = "default" | "largest" | "smallest" | "name";

/**
 * The Health page's Content Groups tab (M12 batch H, Decision 22; scaled in M13 Pass B):
 * lightweight CLIP-estimated visual clusters (share bars, 6-thumbnail strips, coverage,
 * Show in gallery), sharing one Auto/Custom editor modal with the Gallery's Content group
 * filter.
 *
 * Shown for a person to judge with thumbnails and never raised as a finding (ruling 16);
 * analyst chat access is gated and framed as CLIP-estimated (Decisions 23–24). See
 * docs/dev/analyst/content-groups.md.
 */
export default function ContentSection({ datasetId }: { datasetId: string }) {
  const qc = useQueryClient();
  const { go } = usePaneNavigate();
  const [modalMode, setModalMode] = useState<ContentGroupingMode | null>(null);
  const key = contentGroupKeys.summary(datasetId);
  const { data, error, isLoading } = useQuery({ queryKey: key, queryFn: () => contentGroupsApi.summary(datasetId) });

  const regroup = useMutation({
    mutationFn: (mode: ContentGroupingMode) =>
      mode === "custom"
        ? contentGroupsApi.regroupCustom({ dataset_id: datasetId })
        : contentGroupsApi.regroup(datasetId),
    onSuccess: (summary) => {
      qc.setQueryData(key, summary);
      qc.setQueryData(contentGroupKeys.summaryLite(datasetId), summary);
      // Invalidate gallery queries so the 30 s staleTime never keeps replaced groups' tiles live.
      qc.invalidateQueries({ queryKey: ["images", datasetId] });
      invalidateContentGroupChatQueries(qc, { groupingChanged: true });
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
  const activeMode: ContentGroupingMode = data?.grouping?.mode ?? "auto";
  const canRunAuto = (data?.with_vector ?? 0) >= (data?.min_vectors ?? 30);

  const handleSelectMode = (target: ContentGroupingMode) => {
    if (!data || regroup.isPending || target === activeMode) return;
    if (target === "auto") {
      if (!canRunAuto) return;
      regroup.mutate("auto");
    } else if (data.has_custom_config) {
      regroup.mutate("custom");
    } else {
      setModalMode("custom");
    }
  };

  return (
    <section aria-labelledby="content-h" data-testid="content-section" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div style={{ display: "flex", alignItems: "flex-end", gap: 12, flexWrap: "wrap" }}>
        <div style={{ flex: "1 1 420px" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h2 id="content-h" style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Content Groups</h2>
            <span className="badge clip-est-dashed">Fast Unsupervised Estimate</span>
          </div>
          <p style={{ margin: "4px 0 0", fontSize: 12.5, color: "var(--fg-mute)" }}>
            CLIP est. — fast visual clusters from stored CLIP embeddings (runs locally, read-only). Review thumbnails to judge each cluster; use Structured Attributes for exact enum tags and quotas.
          </p>
        </div>
      </div>

      {error ? (
        <div className="card" style={{ padding: 14, color: "var(--bad)", fontSize: 13 }}>{apiErrorDetail(error, "Could not load the content groups")}</div>
      ) : isLoading || !data ? (
        <div style={{ color: "var(--fg-mute)", fontSize: 13 }}>Loading the content groups…</div>
      ) : grouped ? (
        <Grouped
          data={data}
          activeMode={activeMode}
          canRunAuto={canRunAuto}
          pending={regroup.isPending}
          onSelectMode={handleSelectMode}
          onEditGroups={() => setModalMode(activeMode)}
          onRecompute={() => regroup.mutate(activeMode)}
          onOpenGroup={openGroup}
          onOpenQuality={openQuality}
        />
      ) : (
        <NotGrouped
          data={data}
          pending={regroup.isPending}
          onGroupAuto={() => regroup.mutate("auto")}
          onOpenCustom={() => setModalMode("custom")}
          onOpenQuality={openQuality}
        />
      )}

      {modalMode !== null && (
        <ContentGroupsModal
          datasetId={datasetId}
          initialMode={modalMode}
          onClose={() => setModalMode(null)}
        />
      )}
    </section>
  );
}

function NotGrouped({ data, pending, onGroupAuto, onOpenCustom, onOpenQuality }: {
  data: ContentSummary;
  pending: boolean;
  onGroupAuto: () => void;
  onOpenCustom: () => void;
  onOpenQuality: () => void;
}) {
  const noVectors = data.with_vector < data.min_custom_vectors;
  const tooFewAuto = data.with_vector < data.min_vectors;
  return (
    <div
      className="card clip-est-dashed"
      data-testid={tooFewAuto ? "content-too-few" : "content-not-grouped"}
      style={{ padding: 16, display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap" }}
    >
      <div style={{ flex: "1 1 420px", display: "flex", flexDirection: "column", gap: 4 }}>
        <strong style={{ fontSize: 14 }}>
          {noVectors ? "No CLIP vectors yet" : tooFewAuto ? "Too few CLIP vectors to auto-group" : "Not grouped yet"}
        </strong>
        <span style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
          {noVectors
            ? `0 of ${plural(data.image_total, "image has", "images have")} a CLIP vector. The Quality page's CLIP embeddings check adds them on the GPU.`
            : tooFewAuto
              ? `Only ${data.with_vector.toLocaleString()} of ${plural(data.image_total, "image has", "images have")} one. Auto grouping needs at least ${data.min_vectors}, or you can set up Custom groups right now.`
              : `${data.with_vector.toLocaleString()} of ${plural(data.image_total, "image has", "images have")} a CLIP vector. Auto-group in a few seconds, or define your own Custom groups.`}
        </span>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {noVectors ? (
          <button className="btn sm primary" onClick={onOpenQuality}>Add CLIP vectors on Quality</button>
        ) : tooFewAuto ? (
          <>
            <button className="btn sm" onClick={onOpenQuality}>Add CLIP vectors on Quality</button>
            <button className="btn sm primary" data-testid="health-custom-groups" onClick={onOpenCustom}>
              Custom groups…
            </button>
          </>
        ) : (
          <>
            <button className="btn sm" data-testid="health-custom-groups" onClick={onOpenCustom}>
              Custom groups…
            </button>
            <button className="btn sm primary" disabled={pending} onClick={onGroupAuto}>
              {pending ? "Grouping…" : "Group images"}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function Grouped({
  data,
  activeMode,
  canRunAuto,
  pending,
  onSelectMode,
  onEditGroups,
  onRecompute,
  onOpenGroup,
  onOpenQuality,
}: {
  data: ContentSummary;
  activeMode: ContentGroupingMode;
  canRunAuto: boolean;
  pending: boolean;
  onSelectMode: (mode: ContentGroupingMode) => void;
  onEditGroups: () => void;
  onRecompute: () => void;
  onOpenGroup: (g: ContentGroup, typical?: ContentTypical) => void;
  onOpenQuality: () => void;
}) {
  const [open, setOpen] = useState<string | null>(null);
  const [view, setView] = useState<ContentTypical>("most");
  const [search, setSearch] = useState("");
  const [sortMode, setSortMode] = useState<GroupSortMode>("default");

  const grouping = data.grouping!;
  const isCustom = grouping.mode === "custom";
  const isIndependent = isCustom && Boolean(grouping.independent);
  const changed = data.changed ?? { added: 0, removed: 0, cleared: 0 };
  const changedTotal = changed.added + changed.removed + changed.cleared;
  const live = data.live_grouped ?? data.groups.reduce((n, g) => n + g.live_size, 0);
  // Images with no vector and not grouped: an edited member lost its vector but is still
  // in its group, and the changed-since line counts it as edited.
  const missing = data.image_total - data.with_vector - changed.cleared;
  const changedParts = [
    changed.added && `${changed.added.toLocaleString()} added`,
    changed.removed && `${changed.removed.toLocaleString()} removed`,
    changed.cleared && `${changed.cleared.toLocaleString()} edited`,
  ].filter(Boolean).join(", ");

  const modeLabel = isCustom
    ? isIndependent
      ? `Custom (Independent)${grouping.strictness ? ` · Cutoff: ${STRICTNESS_LABELS[grouping.strictness]}` : ""}`
      : `Custom${grouping.strictness ? ` · Other: ${STRICTNESS_LABELS[grouping.strictness]}` : ""}`
    : "Auto";

  const visibleGroups = useMemo(() => {
    const q = search.trim().toLowerCase();
    const filtered = !q
      ? data.groups
      : data.groups.filter((g) => {
          if (contentGroupName(g).toLowerCase().includes(q)) return true;
          if (g.terms.some((t) => t.term.toLowerCase().includes(q))) return true;
          if (g.phrases.some((p) => p.toLowerCase().includes(q))) return true;
          if (g.exclude_phrases.some((p) => p.toLowerCase().includes(q))) return true;
          return false;
        });

    if (sortMode === "default") return filtered;

    const regular = filtered.filter((g) => g.kind !== "other");
    const other = filtered.filter((g) => g.kind === "other");
    const sorted = [...regular].sort((a, b) => {
      if (sortMode === "largest") return b.live_size - a.live_size || a.index - b.index;
      if (sortMode === "smallest") return a.live_size - b.live_size || a.index - b.index;
      return contentGroupName(a).localeCompare(contentGroupName(b));
    });
    return [...sorted, ...other];
  }, [data.groups, search, sortMode]);

  return (
    <>
      <div className="card" data-testid="content-coverage" style={{ padding: "8px 12px", display: "flex", gap: "6px 16px", flexWrap: "wrap", fontSize: 12, color: "var(--fg-mute)" }}>
        <span><span className="mono" style={{ color: "var(--fg)" }}>{live.toLocaleString()}</span> of {plural(data.image_total, "image", "images")} grouped</span>
        <span data-testid="content-mode-badge" style={{ color: "var(--fg)" }}>{modeLabel}</span>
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
              {" "}· {plural(changedTotal, "image", "images")} changed since ({changedParts}). Recompute to include them.
            </span>
          )}
        </span>
        <span style={{ marginLeft: "auto" }}>
          {plural(data.groups.length, "group", "groups")} ·{" "}
          {isIndependent
            ? "your group order · images may appear in multiple groups"
            : isCustom
              ? "your group order"
              : "largest first when grouped"}
        </span>
      </div>

      {/* Controls bar: search, sort, Auto|Custom mode switcher, Edit groups…, Recompute */}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
        <div className="search-wrap" style={{ flex: "1 1 200px", maxWidth: 320 }}>
          <Search className="search-ico" aria-hidden />
          <input
            type="text"
            className="input"
            placeholder="Search groups, terms, or phrases…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            data-testid="content-groups-search"
          />
        </div>

        <select
          className="select"
          aria-label="Sort content groups"
          value={sortMode}
          onChange={(e) => setSortMode(e.target.value as GroupSortMode)}
          style={{ width: "auto" }}
          data-testid="content-groups-sort"
        >
          <option value="default">Default order</option>
          <option value="largest">Largest first</option>
          <option value="smallest">Smallest first</option>
          <option value="name">Name A–Z</option>
        </select>

        <div className="seg" role="group" aria-label="Content grouping mode">
          <button
            type="button"
            aria-pressed={activeMode === "auto"}
            disabled={pending || (!canRunAuto && activeMode !== "auto")}
            onClick={() => onSelectMode("auto")}
            style={{ padding: "4px 10px", fontSize: 12 }}
            title={!canRunAuto && activeMode !== "auto" ? `Auto grouping needs at least ${data.min_vectors} CLIP vectors` : "Switch to automatic CLIP clusters"}
            data-testid="content-mode-auto"
          >
            Auto
          </button>
          <button
            type="button"
            aria-pressed={activeMode === "custom"}
            disabled={pending}
            onClick={() => onSelectMode("custom")}
            style={{ padding: "4px 10px", fontSize: 12 }}
            title={data.has_custom_config ? "Switch to saved Custom groups" : "Set up Custom groups"}
            data-testid="content-mode-custom"
          >
            Custom
          </button>
        </div>

        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginLeft: "auto" }}>
          <button
            type="button"
            className="btn sm"
            data-testid="health-edit-groups"
            onClick={onEditGroups}
          >
            <SlidersHorizontal size={13} /> Edit groups…
          </button>
          <button
            type="button"
            className="btn sm"
            disabled={pending}
            onClick={onRecompute}
            title="Run the current grouping again, replacing these groups"
          >
            {pending ? "Grouping…" : "Recompute"}
          </button>
        </div>
      </div>

      {visibleGroups.length === 0 ? (
        <div className="card clip-est-dashed" style={{ padding: 16, fontSize: 12.5, color: "var(--fg-mute)", display: "flex", alignItems: "center", gap: 10 }}>
          <span>No content groups match “{search.trim()}”.</span>
          <button type="button" className="btn sm ghost" onClick={() => setSearch("")}>
            Clear search
          </button>
        </div>
      ) : (
        <div className="health-panel-scroll" style={{ paddingRight: 2 }}>
          <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 8 }}>
            {visibleGroups.map((g) => (
              <GroupRow
                key={g.id}
                g={g}
                independent={isIndependent}
                open={open === g.id}
                view={view}
                onToggle={() => setOpen(open === g.id ? null : g.id)}
                onView={setView}
                onOpen={(typical) => onOpenGroup(g, typical)}
              />
            ))}
          </ul>
        </div>
      )}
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

function GroupRow({ g, independent, open, view, onToggle, onView, onOpen }: {
  g: ContentGroup;
  independent: boolean;
  open: boolean;
  view: ContentTypical;
  onToggle: () => void;
  onView: (v: ContentTypical) => void;
  onOpen: (typical?: ContentTypical) => void;
}) {
  const name = contentGroupName(g);
  const bodyId = `content-group-${g.id}`;
  const isOther = g.kind === "other";
  const isCustom = g.kind === "custom";
  const shown = view === "most" ? g.most_typical : g.least_typical;
  const emptyText = g.size === 0 ? "No images matched" : "No images left in this group";

  return (
    <li
      className="card clip-est-dashed"
      data-testid="content-group"
      data-kind={g.kind}
      style={{
        padding: "10px 12px",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <button
          type="button"
          onClick={onToggle}
          disabled={g.live_size === 0}
          aria-expanded={open && g.live_size > 0}
          aria-controls={bodyId}
          style={{
            font: "inherit", background: "none", border: "none", padding: 0,
            cursor: g.live_size > 0 ? "pointer" : "default",
            display: "flex", alignItems: "center", gap: 8, textAlign: "left",
            flex: "0 1 200px", minWidth: 120, color: "var(--fg)",
          }}
        >
          {g.live_size > 0 ? (open ? <ChevronDown size={13} /> : <ChevronRight size={13} />) : <span style={{ width: 13 }} />}
          <span
            data-testid="content-group-name"
            style={{
              fontSize: 13.5,
              fontWeight: 500,
              color: isOther || !g.name ? "var(--fg-mute)" : "var(--fg)",
            }}
          >
            {name}
          </span>
        </button>
        <div style={{ flex: "1 1 140px", minWidth: 100, display: "flex", flexDirection: "column", gap: 4 }}>
          <div style={{ height: 8, background: "var(--surface-2)", borderRadius: 4 }} aria-hidden="true">
            <div
              style={{
                height: "100%",
                width: pct(g.share),
                background: isOther ? "var(--fg-mute)" : "var(--accent)",
                borderRadius: 4,
              }}
            />
          </div>
          <div style={{ display: "flex", gap: 8, fontSize: 12, color: "var(--fg-mute)" }}>
            <span className="mono" style={{ color: "var(--fg)" }}>{pct(g.share)}</span>
            <span className="mono" data-testid="content-group-count">{plural(g.live_size, "image", "images")}</span>
          </div>
        </div>
        <div role="group" style={{ display: "flex", gap: 4 }} aria-label={isOther ? "Six clearest unmatched images" : "Six images near the group's center"}>
          {g.most_typical.slice(0, 6).map((id) => <Thumb key={id} id={id} size={30} />)}
        </div>
        {g.live_size > 0 ? (
          <button className="btn sm" onClick={() => onOpen()} aria-label={`Show in gallery: ${name}`}>Show in gallery</button>
        ) : (
          <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>{emptyText}</span>
        )}
      </div>

      {open && g.live_size > 0 && (
        <div id={bodyId} style={{ display: "flex", flexDirection: "column", gap: 10, padding: "10px 0 2px 18px", borderTop: "1px solid var(--line)" }}>
          <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <div className="seg" role="group" aria-label="Which images">
              <button type="button" aria-pressed={view === "most"} onClick={() => onView("most")}>
                {isOther ? "Clearest Other" : "Most typical"}
              </button>
              <button type="button" aria-pressed={view === "least"} onClick={() => onView("least")}>
                {isOther ? "Borderline" : "Least typical"}
              </button>
            </div>
            <span style={{ fontSize: 12, color: "var(--fg-mute)" }}>
              {isOther
                ? view === "most"
                  ? "Lowest match to every custom group: clearest out-of-scope images."
                  : "Closest to matching a custom group: borderline images near the cutoff."
                : view === "most"
                  ? "Nearest the center: what the group is, and where repeats pile up."
                  : "Farthest from the center: the odd ones out, or images that belong elsewhere."}
            </span>
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(12, minmax(0, 1fr))", gap: 6, maxWidth: 820 }}>
            {shown.map((id) => <Thumb key={id} id={id} />)}
          </div>

          {isCustom ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxWidth: 820 }}>
              {g.phrases.length > 0 && (
                <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)" }}>
                  Matched by phrases: <span style={{ color: "var(--fg)" }}>{g.phrases.join(" · ")}</span>
                </p>
              )}
              {g.exclude_phrases.length > 0 && (
                <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)" }}>
                  Excluding: <span style={{ color: "var(--fg)" }}>{g.exclude_phrases.join(" · ")}</span>
                </p>
              )}
              {g.example_image_ids.length > 0 && (
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12.5, color: "var(--fg-mute)" }}>
                    {plural(g.example_image_ids.length, "example image", "example images")}:
                  </span>
                  {g.example_image_ids.slice(0, 10).map((id) => <Thumb key={id} id={id} size={26} />)}
                  {g.example_image_ids.length > 10 && (
                    <span style={{ fontSize: 11.5, color: "var(--fg-mute)" }}>+{g.example_image_ids.length - 10} more</span>
                  )}
                </div>
              )}
            </div>
          ) : isOther ? (
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)", maxWidth: 820 }}>
              {independent
                ? "Images that did not match any custom group."
                : "Images below the strictness cutoff or too close between two groups."}
            </p>
          ) : (
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--fg-mute)", maxWidth: 820 }}>{whyName(g)}</p>
          )}

          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button className="btn sm" onClick={() => onOpen("most")}>
              {isOther ? "Open clearest 25% in gallery" : "Open most typical 25% in gallery"}
            </button>
            <button className="btn sm" onClick={() => onOpen("least")}>
              {isOther ? "Open borderline 25%" : "Open least typical 25%"}
            </button>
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
