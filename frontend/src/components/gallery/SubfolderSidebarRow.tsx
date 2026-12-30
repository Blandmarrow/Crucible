import type { CSSProperties } from "react";
import { ArrowRightFromLine, Copy } from "lucide-react";
import type { SubfolderInfo } from "../../types";
import type { SubfolderNode } from "../../utils/subfolderTree";
import { subfolderDragId, subfolderDropId } from "../../constants/galleryOptions";
import SubfolderRowDnd from "./SubfolderRowDnd";

/** The expand/collapse cell's box, which doubles as the row's indent. Shared by the
 *  branch row's <button> and the leaf row's inert spacer so the two cannot drift out of
 *  alignment — `box-sizing: border-box` is global, so they measure identically. */
function toggleCellStyle(depth: number): CSSProperties {
  return {
    flexShrink: 0,
    width: 8 + depth * 12 + 12,
    minHeight: 28, border: "none",
    background: "transparent",
    color: "var(--fg-mute)", fontSize: 7,
    paddingLeft: 8 + depth * 12,
    display: "flex", alignItems: "center", justifyContent: "flex-end", paddingRight: 2,
  };
}

export interface SubfolderSidebarRowProps {
  node: SubfolderNode;
  expandedPaths: Set<string>;
  activeSubfolder: string | undefined;
  renamingPath: string | null;
  renameDraft: string;
  createChildOf: string | null;
  newChildName: string;
  createPending: boolean;
  onToggleExpand: (path: string) => void;
  onSelectSubfolder: (path: string) => void;
  onOpenFolderMenu: (x: number, y: number, node: SubfolderNode) => void;
  onRenameDraftChange: (draft: string) => void;
  onCommitRename: (node: SubfolderNode) => void;
  onCancelRename: () => void;
  onToggleCreateChild: (path: string) => void;
  onNewChildNameChange: (name: string) => void;
  onCreateChild: (fullPath: string) => void;
  onCancelCreateChild: () => void;
  onMoveSubfolder: (sf: SubfolderInfo) => void;
  onCopySubfolder: (sf: SubfolderInfo) => void;
  onDeleteSubfolder: (sf: SubfolderInfo) => void;
}

export default function SubfolderSidebarRow(props: SubfolderSidebarRowProps) {
  const {
    node,
    expandedPaths,
    activeSubfolder,
    renamingPath,
    renameDraft,
    createChildOf,
    newChildName,
    createPending,
    onToggleExpand,
    onSelectSubfolder,
    onOpenFolderMenu,
    onRenameDraftChange,
    onCommitRename,
    onCancelRename,
    onToggleCreateChild,
    onNewChildNameChange,
    onCreateChild,
    onCancelCreateChild,
    onMoveSubfolder,
    onCopySubfolder,
    onDeleteSubfolder,
  } = props;

  const isExpanded = expandedPaths.has(node.path);
  const isActive = activeSubfolder === node.path;
  const hasChildren = node.children.length > 0;
  const isRenaming = renamingPath === node.path;

  return (
    <div>
      <SubfolderRowDnd dropId={subfolderDropId(node.path)} dragId={subfolderDragId(node.path)}>
      {({ setNodeRef, setActivatorNodeRef, listeners, attributes, isOver, isDragging }) => (
      <div
        ref={setNodeRef}
        className="subfolder-row"
        // A right-press never starts a drag: PointerSensor.activators bails on
        // event.button !== 0, so the menu and the draggable coexist untouched.
        onContextMenu={(e) => {
          e.preventDefault();
          e.stopPropagation();
          onOpenFolderMenu(e.clientX, e.clientY, node);
        }}
        style={{
          display: "flex", alignItems: "center",
          borderRadius: "var(--r)",
          // A drop target must not look like the selected row: both used to be the
          // same neutral `--surface-3`, so the only cue that this row was the target
          // was a 1px ring, on a row the drag preview was covering.
          background: isOver ? "var(--accent-glow)" : isActive ? "var(--surface-3)" : "transparent",
          boxShadow: isOver ? "inset 0 0 0 2px var(--accent)" : "none",
          opacity: isDragging ? 0.4 : 1,
        }}
      >
        {/* expand/collapse toggle (doubles as the row's indent). Its glyph is the whole of
            its content, so without a label it is a nameless button to a screen reader — and
            to a test looking for a stable handle on it. A leaf has nothing to expand, so it
            renders the same box as an inert spacer rather than an empty, focusable, no-op
            button; the box is shared through toggleCellStyle so the two cannot drift. */}
        {hasChildren ? (
          <button
            type="button"
            aria-label={`${isExpanded ? "Collapse" : "Expand"} ${node.path}`}
            aria-expanded={isExpanded}
            onClick={(e) => {
              e.stopPropagation();
              onToggleExpand(node.path);
            }}
            style={{ ...toggleCellStyle(node.depth), cursor: "pointer" }}
          >{isExpanded ? "▼" : "▶"}</button>
        ) : (
          <span aria-hidden="true" style={toggleCellStyle(node.depth)} />
        )}

        {isRenaming ? (
          /* Inline, not a modal: the in-row input keeps the tree indentation visible,
             so it is obvious which folder is being renamed. Single-segment by
             construction — separators are stripped on input rather than rejected on
             submit, so typing "a/b" yields "ab" and this control can never *move* a
             folder by accident. The four hover buttons are hidden while it is open
             (× sits one pixel from Enter). */
          <input
            className="input"
            style={{ flex: 1, minWidth: 0, fontSize: 12, padding: "3px 6px", marginRight: 4 }}
            value={renameDraft}
            autoFocus
            onFocus={(e) => e.currentTarget.select()}
            onChange={(e) => onRenameDraftChange(e.target.value.replace(/[\\/]/g, ""))}
            onBlur={onCancelRename}
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => {
              if (e.key === "Enter") onCommitRename(node);
              if (e.key === "Escape") {
                // Defensive: GalleryPage has no Escape handler of its own today.
                e.stopPropagation();
                onCancelRename();
              }
            }}
          />
        ) : (
        <>
        {/* label + count — also the drag activator. Listeners go *here*, not on the
            row: the hover buttons below are siblings of the activator, so a pointerdown
            on × never reaches them, and PointerSensor.activators has no
            interactive-element filter. onClick still fires thanks to the 8 px
            activationConstraint, the same contract the image cards rely on. */}
        <button
          ref={setActivatorNodeRef}
          data-subfolder-nav="true"
          {...listeners}
          {...attributes}
          onClick={() => onSelectSubfolder(node.path)}
          title={node.path}
          style={{
            display: "flex", alignItems: "center", justifyContent: "space-between",
            flex: 1, minWidth: 0, padding: "5px 4px",
            border: "none", cursor: "pointer", textAlign: "left",
            background: "transparent",
            color: isActive ? "var(--accent-text)" : "var(--fg)",
            fontSize: 12.5, fontWeight: isActive ? 600 : 400,
          }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", flex: 1 }}>{node.label}</span>
          <span style={{ fontSize: 11, color: "var(--fg-mute)", marginLeft: 4, flexShrink: 0 }}>{node.totalCount || ""}</span>
        </button>

        {/* hover actions */}
        <button
          className="subfolder-add-child-btn"
          title={`Add subfolder inside "${node.path}"`}
          onClick={(e) => {
            e.stopPropagation();
            onToggleCreateChild(node.path);
          }}
        >+</button>
        <button
          className="subfolder-action-btn subfolder-move-btn"
          title={`Move "${node.path}" to another dataset`}
          onClick={(e) => { e.stopPropagation(); onMoveSubfolder(node); }}
        ><ArrowRightFromLine size={11} /></button>
        <button
          className="subfolder-action-btn subfolder-copy-btn"
          title={`Copy "${node.path}" to another dataset`}
          onClick={(e) => { e.stopPropagation(); onCopySubfolder(node); }}
        ><Copy size={11} /></button>
        <button
          className="subfolder-delete-btn"
          title={`Delete "${node.path}"`}
          onClick={(e) => { e.stopPropagation(); onDeleteSubfolder(node); }}
          style={{
            flexShrink: 0, width: 18, height: 18, padding: 0,
            border: "none", cursor: "pointer", borderRadius: "var(--r)",
            background: "transparent", color: "var(--fg-mute)",
            fontSize: 13, lineHeight: 1, display: "flex", alignItems: "center", justifyContent: "center",
            marginRight: 4,
          }}
        >×</button>
        </>
        )}
      </div>
      )}
      </SubfolderRowDnd>

      {/* inline child-create form */}
      {createChildOf === node.path && (
        <div style={{ padding: `2px 6px 6px ${8 + (node.depth + 1) * 12 + 12}px` }}>
          <div style={{ fontSize: 10, color: "var(--fg-mute)", marginBottom: 2 }}>{node.path}/</div>
          <input
            className="input"
            style={{ width: "100%", fontSize: 12, padding: "3px 6px" }}
            placeholder="child-name"
            value={newChildName}
            onChange={(e) => onNewChildNameChange(e.target.value)}
            autoFocus
            onKeyDown={(e) => {
              if (e.key === "Enter" && newChildName.trim())
                onCreateChild(node.path + "/" + newChildName.trim());
              if (e.key === "Escape") onCancelCreateChild();
            }}
          />
          <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
            <button
              className="btn sm"
              style={{ flex: 1, fontSize: 11 }}
              disabled={!newChildName.trim() || createPending}
              onClick={() => onCreateChild(node.path + "/" + newChildName.trim())}
            >Create</button>
            <button
              className="btn ghost sm"
              style={{ fontSize: 11 }}
              onClick={onCancelCreateChild}
            >✕</button>
          </div>
        </div>
      )}

      {/* children */}
      {hasChildren && isExpanded && node.children.map((child) => (
        <SubfolderSidebarRow
          key={child.path}
          {...props}
          node={child}
        />
      ))}
    </div>
  );
}
