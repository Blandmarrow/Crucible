import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check } from "lucide-react";
import { contentGroupsApi } from "../../api/contentGroups";
import { datasetsApi } from "../../api/datasets";
import { imagesApi } from "../../api/images";

const PAGE_LIMIT = 48;
const MAX_EXAMPLES = 50;

interface Props {
  datasetId: string;
  groupName: string;
  selectedIds: string[];
  onChange: (ids: string[]) => void;
  onDone: () => void;
}

/**
 * Paginated dataset thumbnail picker rendered inside `ContentGroupsModal` so the user
 * can select example images for a custom group without leaving the dialog.
 */
export default function ExamplePickerPanel({
  datasetId,
  groupName,
  selectedIds,
  onChange,
  onDone,
}: Props) {
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [subfolder, setSubfolder] = useState<string>("");
  const [filterSubfolder, setFilterSubfolder] = useState(false);
  const [vectorsOnly, setVectorsOnly] = useState(true);
  const [page, setPage] = useState(0);

  useEffect(() => {
    if (searchInput === search) return;
    const t = window.setTimeout(() => {
      setSearch(searchInput);
      setPage(0);
    }, 250);
    return () => window.clearTimeout(t);
  }, [searchInput, search]);

  const { data: subfolders = [] } = useQuery({
    queryKey: ["subfolders", datasetId],
    queryFn: () => datasetsApi.subfolders(datasetId),
    staleTime: 30_000,
  });

  const { data, isLoading } = useQuery({
    queryKey: ["content-group-candidates", datasetId, search, filterSubfolder ? subfolder : null, vectorsOnly, page],
    queryFn: () =>
      contentGroupsApi.candidates({
        dataset_id: datasetId,
        search: search.trim() || undefined,
        subfolder: filterSubfolder ? subfolder : undefined,
        vectors_only: vectorsOnly,
        offset: page * PAGE_LIMIT,
        limit: PAGE_LIMIT,
      }),
    placeholderData: (prev) => prev,
  });

  const selectedSet = new Set(selectedIds);
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_LIMIT));

  const toggle = (id: string) => {
    if (selectedSet.has(id)) {
      onChange(selectedIds.filter((x) => x !== id));
    } else if (selectedIds.length < MAX_EXAMPLES) {
      onChange([...selectedIds, id]);
    }
  };

  return (
    <div data-testid="example-picker" style={{ display: "flex", flexDirection: "column", gap: 10, minHeight: 0, flex: 1 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <button type="button" className="btn sm ghost" onClick={onDone}>
          <ArrowLeft size={13} /> Back
        </button>
        <strong style={{ fontSize: 13.5 }}>
          Pick examples for {groupName.trim() || "group"}
        </strong>
        <span style={{ fontSize: 12, color: "var(--fg-mute)", marginLeft: "auto" }}>
          <span className="mono" style={{ color: "var(--fg)" }}>{selectedIds.length}</span> / {MAX_EXAMPLES} selected
        </span>
      </div>

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <input
          className="input"
          autoFocus
          placeholder="Search filename or caption…"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          style={{ flex: "1 1 180px" }}
        />
        {subfolders.length > 1 && (
          <select
            className="select"
            aria-label="Filter examples by subfolder"
            value={filterSubfolder ? subfolder : "__all__"}
            onChange={(e) => {
              if (e.target.value === "__all__") {
                setFilterSubfolder(false);
                setSubfolder("");
              } else {
                setFilterSubfolder(true);
                setSubfolder(e.target.value);
              }
              setPage(0);
            }}
            style={{ width: "auto", maxWidth: 200 }}
          >
            <option value="__all__">All subfolders</option>
            {subfolders.map((sf) => (
              <option key={sf.path} value={sf.path}>
                {sf.path || "(root)"} ({sf.image_count})
              </option>
            ))}
          </select>
        )}
        <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--fg-mute)", cursor: "pointer" }}>
          <input
            type="checkbox"
            checked={vectorsOnly}
            onChange={(e) => { setVectorsOnly(e.target.checked); setPage(0); }}
          />
          Only images with CLIP vectors
        </label>
      </div>

      <div style={{ flex: 1, overflowY: "auto", minHeight: 220, maxHeight: 420, padding: 2 }}>
        {isLoading && !data ? (
          <div style={{ fontSize: 13, color: "var(--fg-mute)", padding: 16 }}>Loading images…</div>
        ) : !data || data.items.length === 0 ? (
          <div style={{ fontSize: 13, color: "var(--fg-mute)", padding: 16 }}>
            No matching images{vectorsOnly ? " with a CLIP vector" : ""}.
          </div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(84px, 1fr))", gap: 6 }}>
            {data.items.map((item) => {
              const isSelected = selectedSet.has(item.id);
              const disabled = !isSelected && (selectedIds.length >= MAX_EXAMPLES || !item.has_vector);
              return (
                <button
                  key={item.id}
                  type="button"
                  data-testid="example-candidate"
                  aria-pressed={isSelected}
                  disabled={disabled}
                  title={
                    !item.has_vector
                      ? `${item.filename} — no CLIP vector`
                      : item.filename
                  }
                  onClick={() => toggle(item.id)}
                  style={{
                    position: "relative",
                    padding: 0,
                    border: isSelected ? "2px solid var(--accent)" : "1px solid var(--line)",
                    borderRadius: 6,
                    overflow: "hidden",
                    background: "var(--surface-2)",
                    cursor: disabled ? "not-allowed" : "pointer",
                    opacity: item.has_vector ? 1 : 0.45,
                    aspectRatio: "1",
                  }}
                >
                  <img
                    src={imagesApi.thumbnailUrl(item.id)}
                    alt={item.filename}
                    loading="lazy"
                    style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                  />
                  {isSelected && (
                    <span
                      style={{
                        position: "absolute",
                        top: 4,
                        right: 4,
                        width: 18,
                        height: 18,
                        borderRadius: "50%",
                        background: "var(--accent)",
                        color: "var(--on-accent)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <Check size={12} />
                    </span>
                  )}
                  {!item.has_vector && (
                    <span
                      style={{
                        position: "absolute",
                        bottom: 0,
                        left: 0,
                        right: 0,
                        fontSize: 9.5,
                        padding: "1px 3px",
                        background: "var(--surface)",
                        color: "var(--warn)",
                      }}
                    >
                      No vector
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, paddingTop: 6, borderTop: "1px solid var(--line)" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--fg-mute)" }}>
          <button type="button" className="btn sm" disabled={page <= 0} onClick={() => setPage((p) => Math.max(0, p - 1))}>Prev</button>
          <span className="mono">{page + 1} / {totalPages}</span>
          <button type="button" className="btn sm" disabled={page + 1 >= totalPages} onClick={() => setPage((p) => p + 1)}>Next</button>
          <span>· {total.toLocaleString()} images</span>
        </div>
        <button type="button" className="btn sm primary" onClick={onDone}>
          Done ({selectedIds.length})
        </button>
      </div>
    </div>
  );
}
