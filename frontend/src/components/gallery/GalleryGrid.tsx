import type { RefObject } from "react";
import { SortableContext, rectSortingStrategy } from "@dnd-kit/sortable";
import type { ImageListItem } from "../../types";
import type { useGalleryGridNav } from "../../hooks/useGalleryGridNav";
import type { useGalleryIngest } from "../../hooks/useGalleryIngest";
import { SortableImageCard } from "./ImageCard";

export interface GalleryGridProps {
  scrollRef: RefObject<HTMLDivElement | null>;
  gridRef: RefObject<HTMLDivElement | null>;
  ingest: Pick<ReturnType<typeof useGalleryIngest>, "isDragOver" | "handleDragEnter" | "handleDragLeave" | "handleDrop">;
  gridNav: Pick<ReturnType<typeof useGalleryGridNav>, "pageAllSelected" | "allMatchingSelected" | "selectingAll" | "selectAllMatching" | "handleSelect" | "safeFocusedIndex" | "handleTileFocus" | "registerTileRef" | "handleGridKeyDown" | "totalPages">;
  totalCount: number | undefined;
  onClearDatasetSelection: () => void;
  isLoading: boolean;
  images: ImageListItem[];
  onTriggerUpload: () => void;
  isCustomOrder: boolean;
  onShowGenMeta: (image: ImageListItem) => void;
  page: number;
  pageSize: number;
  onPrevPage: () => void;
  onNextPage: () => void;
  onScroll?: (scrollTop: number) => void;
}

export default function GalleryGrid({ scrollRef, gridRef, ingest, gridNav, ...props }: GalleryGridProps) {
  const { images, isCustomOrder, page, pageSize, totalCount } = props;
  const { totalPages } = gridNav;
  const hasNext = totalPages !== undefined ? page < totalPages : images.length === pageSize;

  // Cards are draggable in every sort mode (so they can be dropped on a
  // subfolder row); only sort-reordering is gated on custom order.
  const grid = (
    <div
      ref={gridRef}
      data-testid="gallery-grid"
      onKeyDown={gridNav.handleGridKeyDown}
      style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 12 }}
    >
      {images.map((img, idx) => (
        <SortableImageCard
          key={img.id}
          image={img}
          sortable={isCustomOrder}
          onShowGenMeta={img.has_generation_metadata ? props.onShowGenMeta : undefined}
          onSelect={gridNav.handleSelect}
          index={idx}
          isFocusedTile={idx === gridNav.safeFocusedIndex}
          onTileFocus={gridNav.handleTileFocus}
          registerTileRef={gridNav.registerTileRef}
        />
      ))}
    </div>
  );

  return (
    <div style={{ flex: 1, minHeight: 0, minWidth: 0, position: "relative" }}>
      {ingest.isDragOver && (
        <div style={{
          position: "absolute", inset: 0, zIndex: 10, pointerEvents: "none",
          background: "rgba(0,0,0,0.55)", border: "2px dashed var(--accent)",
          borderRadius: "var(--r-lg)",
          display: "flex", alignItems: "center", justifyContent: "center",
        }}>
          <div style={{ textAlign: "center" }}>
            <svg width="40" height="40" viewBox="0 0 16 16" fill="none" stroke="var(--accent)" strokeWidth="1.2">
              <path d="M8 10V2M5 5l3-3 3 3M2.5 13.5h11"/>
            </svg>
            <p style={{ margin: "12px 0 0", color: "var(--accent)", fontSize: 15, fontWeight: 600 }}>
              Drop images to upload
            </p>
          </div>
        </div>
      )}
      <div
        ref={scrollRef}
        style={{ height: "100%", overflowY: "auto", padding: "18px 28px" }}
        onScroll={(e) => props.onScroll?.(e.currentTarget.scrollTop)}
        onDragEnter={ingest.handleDragEnter}
        onDragOver={(e) => e.preventDefault()}
        onDragLeave={ingest.handleDragLeave}
        onDrop={ingest.handleDrop}
      >
        {/* Select-all-matching offer. Appears once the whole page is selected and
            there is more behind the filters than fits on it — Gmail's pattern.
            The toolbar button reaches the whole set directly now, so this row is
            the follow-up for the paths that select a page: "This page only" from
            the caret menu, a drag, a shift-click range, or checking every tile. */}
        {gridNav.pageAllSelected && totalCount !== undefined && totalCount > images.length && (
          <div
            data-testid="select-all-matching"
            style={{
              display: "flex", alignItems: "center", justifyContent: "center", gap: 6,
              flexWrap: "wrap", marginBottom: 12, padding: "7px 12px",
              borderRadius: "var(--r-md)", border: "1px solid var(--line)",
              background: "var(--surface-1)", fontSize: 12, color: "var(--fg-mute)",
            }}
          >
            {gridNav.allMatchingSelected ? (
              <>
                <span>All {totalCount.toLocaleString()} matching images selected —</span>
                {/* This dataset's ids only: the store is module-global, so a bare
                    `clear()` here would empty the other pane's selection too. */}
                <button className="link-btn" onClick={props.onClearDatasetSelection}>Clear selection</button>
              </>
            ) : (
              <>
                <span>All {images.length.toLocaleString()} on this page selected —</span>
                <button className="link-btn" disabled={gridNav.selectingAll} onClick={gridNav.selectAllMatching}>
                  {gridNav.selectingAll
                    ? "Selecting…"
                    : `Select all ${totalCount.toLocaleString()} matching filters`}
                </button>
              </>
            )}
          </div>
        )}

        {props.isLoading ? (
          <div style={{ textAlign: "center", marginTop: 80, color: "var(--fg-mute)" }}>Loading…</div>
        ) : images.length === 0 ? (
          <div className="empty-state">
            <p>No images found. Upload or adjust filters.</p>
            <button type="button" className="btn primary" onClick={props.onTriggerUpload}>
              Upload images
            </button>
          </div>
        ) : isCustomOrder ? (
          <SortableContext items={images.map((i) => i.id)} strategy={rectSortingStrategy}>
            {grid}
          </SortableContext>
        ) : (
          grid
        )}

        {/* Pagination. `totalPages` comes from the count query; the old
            "a full page means there is probably another" heuristic stays as the
            fallback for the first paint, so the row does not flicker in. */}
        {(page > 1 || hasNext) && (
          <div style={{ display: "flex", justifyContent: "center", gap: 12, marginTop: 24 }}>
            {page > 1 && <button className="btn" onClick={props.onPrevPage}>← Previous</button>}
            <span style={{ alignSelf: "center", fontSize: 12, color: "var(--fg-mute)" }}>
              {totalPages !== undefined && totalCount !== undefined
                ? `Page ${page} of ${totalPages} · ${totalCount.toLocaleString()} image${totalCount !== 1 ? "s" : ""}`
                : `Page ${page}`}
            </span>
            {hasNext && <button className="btn" onClick={props.onNextPage}>Next →</button>}
          </div>
        )}
      </div>
    </div>
  );
}
