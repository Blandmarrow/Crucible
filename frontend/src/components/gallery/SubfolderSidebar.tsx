import { ArrowRightFromLine, Copy } from "lucide-react";
import type { SubfolderInfo } from "../../types";
import type { SubfolderNode } from "../../utils/subfolderTree";
import type { useGallerySubfolders } from "../../hooks/useGallerySubfolders";
import { isTextEntryTarget } from "../../utils/keyboard";
import { SIDEBAR_DROP_ID, subfolderDropId } from "../../constants/galleryOptions";
import DropZone from "./DropZone";
import SubfolderSidebarRow from "./SubfolderSidebarRow";

export interface SubfolderSidebarProps {
  subfolders: SubfolderInfo[];
  subfolderTree: SubfolderNode[];
  datasetImageCount: number | undefined;
  activeSubfolder: string | undefined;
  expandedPaths: Set<string>;
  sf: ReturnType<typeof useGallerySubfolders>;
  onSelectAll: () => void;
  onSelectRoot: () => void;
  onSelectSubfolder: (path: string) => void;
  onToggleExpand: (path: string) => void;
}

export default function SubfolderSidebar({
  subfolders,
  subfolderTree,
  datasetImageCount,
  activeSubfolder,
  expandedPaths,
  sf,
  onSelectAll,
  onSelectRoot,
  onSelectSubfolder,
  onToggleExpand,
}: SubfolderSidebarProps) {
  const {
    showCreateSubfolder, setShowCreateSubfolder, newSubfolderName, setNewSubfolderName,
    createChildOf, setCreateChildOf, newChildName, setNewChildName,
    renamingPath, setRenamingPath, renameDraft, setRenameDraft,
    createSubfolderMutation, setFolderMenu, commitRename,
    setPendingMoveSubfolder, setPendingCopySubfolder, setPendingDeleteSubfolder,
  } = sf;
  const createPending = createSubfolderMutation.isPending;
  if (subfolders.length === 0 && !showCreateSubfolder) return null;

  // Always offer a (root) drop target. list_subfolders only returns a "" row while at
  // least one image still lives there, so dragging the last one out would otherwise
  // remove the only way to drag images back to root.
  const rootEntry = subfolders.find(sf => sf.path === "") ?? { path: "", image_count: 0 };
  const isRootActive = activeSubfolder === "";

  return (
    <DropZone id={SIDEBAR_DROP_ID}>
    {({ setNodeRef }) => (
    <div
      ref={setNodeRef}
      onKeyDown={(e) => {
        if (e.ctrlKey || e.metaKey || e.altKey || isTextEntryTarget(e)) return;
        if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
        const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>('[data-subfolder-nav="true"]'));
        const active = document.activeElement as HTMLElement | null;
        const idx = active ? items.indexOf(active) : -1;
        if (idx === -1) return;
        e.preventDefault();
        const nextIdx =
          e.key === "ArrowDown" ? Math.min(items.length - 1, idx + 1)
          : e.key === "ArrowUp" ? Math.max(0, idx - 1)
          : e.key === "Home" ? 0
          : items.length - 1;
        items[nextIdx]?.focus();
        items[nextIdx]?.scrollIntoView({ block: "nearest" });
      }}
      style={{
        width: 180, flexShrink: 0, borderRight: "1px solid var(--line)",
        overflowY: "auto", padding: "10px 6px",
        background: "var(--surface-1)",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "2px 8px 6px" }}>
        <span style={{ fontSize: 10, fontWeight: 600, letterSpacing: ".08em", color: "var(--fg-mute)", textTransform: "uppercase" }}>
          Subfolders
        </span>
        <button
          className="icon-btn"
          style={{ width: 20, height: 20, fontSize: 16, lineHeight: 1 }}
          title="Create subfolder"
          onClick={() => { setShowCreateSubfolder(true); setNewSubfolderName(""); }}
        >+</button>
      </div>
      {showCreateSubfolder && (
        <div style={{ padding: "0 6px 6px" }}>
          <input
            className="input"
            style={{ width: "100%", fontSize: 12, padding: "3px 6px" }}
            placeholder="characters/poses"
            value={newSubfolderName}
            onChange={(e) => setNewSubfolderName(e.target.value)}
            autoFocus
            onKeyDown={(e) => {
              if (e.key === "Enter" && newSubfolderName.trim()) createSubfolderMutation.mutate(newSubfolderName.trim());
              if (e.key === "Escape") { setShowCreateSubfolder(false); setNewSubfolderName(""); }
            }}
          />
          <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
            <button
              className="btn sm"
              style={{ flex: 1, fontSize: 11 }}
              disabled={!newSubfolderName.trim() || createPending}
              onClick={() => createSubfolderMutation.mutate(newSubfolderName.trim())}
            >Create</button>
            <button
              className="btn ghost sm"
              style={{ fontSize: 11 }}
              onClick={() => { setShowCreateSubfolder(false); setNewSubfolderName(""); }}
            >✕</button>
          </div>
        </div>
      )}
      {/* "All" entry */}
      <button
        data-subfolder-nav="true"
        onClick={onSelectAll}
        style={{
          display: "flex", alignItems: "center", justifyContent: "space-between",
          width: "100%", padding: "5px 8px", borderRadius: "var(--r)",
          border: "none", cursor: "pointer", textAlign: "left",
          background: activeSubfolder === undefined ? "var(--surface-3)" : "transparent",
          color: activeSubfolder === undefined ? "var(--accent-text)" : "var(--fg)",
          fontSize: 12.5, fontWeight: activeSubfolder === undefined ? 600 : 400,
        }}
      >
        <span>All</span>
        <span style={{ fontSize: 11, color: "var(--fg-mute)" }}>{datasetImageCount ?? ""}</span>
      </button>
      {/* (root) entry — images with no subfolder. Rendered even when empty so it
          stays available as a drop target for dragging images back out. */}
      <DropZone id={subfolderDropId("")}>
        {({ setNodeRef, isOver }) => (
        <div
          ref={setNodeRef}
          className="subfolder-row"
          style={{
            display: "flex", alignItems: "center",
            borderRadius: "var(--r)",
            background: isOver ? "var(--accent-glow)" : isRootActive ? "var(--surface-3)" : "transparent",
            boxShadow: isOver ? "inset 0 0 0 2px var(--accent)" : "none",
          }}
        >
          <button
            onClick={onSelectRoot}
            title="(root)"
            style={{
              display: "flex", alignItems: "center", justifyContent: "space-between",
              flex: 1, minWidth: 0, padding: "5px 4px 5px 8px",
              border: "none", cursor: "pointer", textAlign: "left",
              background: "transparent",
              color: isRootActive ? "var(--accent-text)" : "var(--fg)",
              fontSize: 12.5, fontWeight: isRootActive ? 600 : 400, fontStyle: "italic",
            }}
          >
            <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}>(root)</span>
            <span style={{ fontSize: 11, color: "var(--fg-mute)", marginLeft: 4, flexShrink: 0 }}>{rootEntry.image_count}</span>
          </button>
          {rootEntry.image_count > 0 && (
            <>
                <button
                  className="subfolder-action-btn subfolder-move-btn"
                  title={`Move "(root)" to another dataset`}
                  onClick={(e) => { e.stopPropagation(); setPendingMoveSubfolder(rootEntry); }}
                ><ArrowRightFromLine size={11} /></button>
                <button
                  className="subfolder-action-btn subfolder-copy-btn"
                  title={`Copy "(root)" to another dataset`}
                  onClick={(e) => { e.stopPropagation(); setPendingCopySubfolder(rootEntry); }}
                ><Copy size={11} /></button>
              </>
            )}
          </div>
        )}
      </DropZone>
      {/* nested subfolder tree */}
      {subfolderTree.map((node) => (
        <SubfolderSidebarRow
          key={node.path}
          node={node}
          expandedPaths={expandedPaths}
          activeSubfolder={activeSubfolder}
          renamingPath={renamingPath}
          renameDraft={renameDraft}
          createChildOf={createChildOf}
          newChildName={newChildName}
          createPending={createPending}
          onToggleExpand={onToggleExpand}
          onSelectSubfolder={onSelectSubfolder}
          onOpenFolderMenu={(x, y, n) => setFolderMenu({ x, y, node: n })}
          onRenameDraftChange={setRenameDraft}
          onCommitRename={commitRename}
          onCancelRename={() => setRenamingPath(null)}
          onToggleCreateChild={(path) => { setCreateChildOf(createChildOf === path ? null : path); setNewChildName(""); }}
          onNewChildNameChange={setNewChildName}
          onCreateChild={(path) => createSubfolderMutation.mutate(path)}
          onCancelCreateChild={() => { setCreateChildOf(null); setNewChildName(""); }}
          onMoveSubfolder={setPendingMoveSubfolder}
          onCopySubfolder={setPendingCopySubfolder}
          onDeleteSubfolder={setPendingDeleteSubfolder}
        />
      ))}
    </div>
    )}
    </DropZone>
  );
}
