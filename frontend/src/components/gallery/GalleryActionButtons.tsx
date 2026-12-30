import type { RefObject } from "react";
import { MEDIA_ACCEPT } from "../../constants/mediaTypes";
import type { SubfolderInfo } from "../../types";
import type { useGalleryGridNav } from "../../hooks/useGalleryGridNav";
import type { useGalleryIngest } from "../../hooks/useGalleryIngest";
import AddImagesMenu from "./AddImagesMenu";

export interface GalleryActionButtonsProps {
  subfolders: SubfolderInfo[];
  showCreateSubfolder: boolean;
  onStartCreateSubfolder: () => void;
  onOpenLookFor: () => void;
  isCustomOrder: boolean;
  onOpenRenumber: () => void;
  selectMenuRef: RefObject<HTMLDivElement | null>;
  selectMenuTriggerRef: RefObject<HTMLButtonElement | null>;
  uploadInputRef: RefObject<HTMLInputElement | null>;
  gridNav: Pick<ReturnType<typeof useGalleryGridNav>, "selectMenuOpen" | "setSelectMenuOpen" | "selectingAll" | "pageAllSelected" | "hasMoreThanPage" | "selectAllMatching">;
  ingest: Pick<ReturnType<typeof useGalleryIngest>, "uploadSubfolder" | "setUploadSubfolder" | "uploading" | "rescan" | "handleUpload" | "runRescan">;
  pageImageCount: number;
  totalCount: number | undefined;
  onClearDatasetSelection: () => void;
  onSelectPage: () => void;
  onDeselectPage: () => void;
  onOpenImport: () => void;
}

export default function GalleryActionButtons({
  selectMenuRef,
  selectMenuTriggerRef,
  uploadInputRef,
  gridNav,
  ingest,
  ...props
}: GalleryActionButtonsProps) {
  const { pageAllSelected, hasMoreThanPage, selectMenuOpen, setSelectMenuOpen, selectingAll, selectAllMatching } = gridNav;
  const { pageImageCount, totalCount } = props;

  return (
    <div style={{
      flex: "0 0 auto",
      display: "flex", alignItems: "center", gap: 10,
      flexWrap: "wrap", justifyContent: "center",
    }}>
      {props.subfolders.length === 0 && !props.showCreateSubfolder && (
        <button
          className="btn ghost sm"
          onClick={props.onStartCreateSubfolder}
          style={{ whiteSpace: "nowrap" }}
        >
          <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M8 2v12M2 8h12"/>
          </svg>
          Subfolder
        </button>
      )}

      <button
        className="btn ghost sm"
        onClick={props.onOpenLookFor}
        title="Ask a vision model which images show something you describe"
        style={{ whiteSpace: "nowrap" }}
        data-testid="look-for-btn"
      >
        Look for…
      </button>

      {props.isCustomOrder && (
        <button
          className="btn ghost sm"
          onClick={props.onOpenRenumber}
          title="Rename files sequentially in current custom order"
          style={{ whiteSpace: "nowrap" }}
        >
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6">
            <path d="M3 4h2M3 8h4M3 12h6M9 2v4l2-2M13 10a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0zM13 10v4"/>
          </svg>
          Renumber
        </button>
      )}

      {/* "Select all" means every image the filters match — the dataset, or the
          subfolder if one is active — not the page that happens to be on screen.
          Page-only lives in the caret menu, because wanting exactly the visible
          50 is the rarer intent and the one that has an alternative (drag or
          shift-click). Both are additive: see `selectMany` in the store. */}
      <div ref={selectMenuRef} style={{ position: "relative", display: "flex" }}>
        <button
          className="btn ghost sm"
          data-testid="select-all-btn"
          disabled={selectingAll || pageImageCount === 0}
          title={pageAllSelected
            ? "Deselect every image selected in this dataset"
            : hasMoreThanPage
              ? `Select all ${totalCount!.toLocaleString()} images matching the current filters`
              : "Select every image matching the current filters"}
          onClick={() => (pageAllSelected ? props.onClearDatasetSelection() : selectAllMatching())}
          style={hasMoreThanPage ? { borderTopRightRadius: 0, borderBottomRightRadius: 0 } : undefined}
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
            <rect x="2.5" y="2.5" width="11" height="11" rx="1.5"/>
          </svg>
          {selectingAll ? "Selecting…" : pageAllSelected ? "Deselect all" : "Select all"}
        </button>
        {hasMoreThanPage && (
          <button
            className="btn ghost sm"
            data-testid="select-all-menu-btn"
            ref={selectMenuTriggerRef}
            aria-label="Select all options"
            aria-expanded={selectMenuOpen}
            onClick={() => setSelectMenuOpen((o) => !o)}
            style={{ padding: "0 5px", marginLeft: -1, borderTopLeftRadius: 0, borderBottomLeftRadius: 0 }}
          >
            <svg width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M3 6l5 5 5-5"/>
            </svg>
          </button>
        )}
        {selectMenuOpen && (
          <div
            data-testid="select-all-menu"
            style={{
              position: "absolute", top: "calc(100% + 4px)", right: 0, zIndex: 1000,
              background: "var(--surface-2)", border: "1px solid var(--line-2)",
              borderRadius: "var(--r)", boxShadow: "var(--shadow-lg)",
              minWidth: 210, padding: "4px 0", whiteSpace: "nowrap",
            }}
          >
            {[
              {
                label: `All ${totalCount?.toLocaleString()} matching filters`,
                onClick: selectAllMatching,
              },
              pageAllSelected
                ? { label: `Deselect this page (${pageImageCount})`, onClick: props.onDeselectPage }
                : { label: `This page only (${pageImageCount})`, onClick: props.onSelectPage },
            ].map((a) => (
              <button
                key={a.label}
                onClick={() => { a.onClick(); setSelectMenuOpen(false); }}
                style={{
                  display: "block", width: "100%", padding: "7px 14px", fontSize: 13,
                  background: "none", border: "none", color: "var(--fg)",
                  cursor: "pointer", textAlign: "left",
                }}
                onMouseEnter={(e) => (e.currentTarget.style.background = "var(--surface-3)")}
                onMouseLeave={(e) => (e.currentTarget.style.background = "none")}
              >
                {a.label}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* The file input lives here, not in the panel: the panel unmounts when it
          closes, and a chooser must report back to a mounted input. Being here also
          keeps it ahead of the empty state's own input in the DOM. */}
      <input
        ref={uploadInputRef}
        type="file"
        multiple
        accept={MEDIA_ACCEPT}
        style={{ display: "none" }}
        onChange={(e) => e.target.files && ingest.handleUpload(e.target.files)}
      />
      <AddImagesMenu
        subfolders={props.subfolders.filter((sf) => sf.path !== "").map((sf) => sf.path)}
        uploadSubfolder={ingest.uploadSubfolder}
        onUploadSubfolder={ingest.setUploadSubfolder}
        uploading={ingest.uploading}
        rescanning={ingest.rescan !== null}
        onUpload={() => uploadInputRef.current?.click()}
        onImport={props.onOpenImport}
        onRescan={() => ingest.runRescan(true)}
      />
    </div>
  );
}
