import { createPortal } from "react-dom";
import { DragOverlay } from "@dnd-kit/core";
import { Folder, FolderInput, MessageSquarePlus } from "lucide-react";
import type { useGalleryDnd } from "../../hooks/useGalleryDnd";
import ImageCard from "./ImageCard";

export interface GalleryDragOverlayProps {
  datasetId: string | undefined;
  dnd: Pick<ReturnType<typeof useGalleryDnd>, "activeDragImage" | "activeDragFolder" | "activeDragCount" | "dropTargetPath" | "chatTarget">;
}

export default function GalleryDragOverlay({ datasetId, dnd }: GalleryDragOverlayProps) {
  const { activeDragImage, activeDragFolder, activeDragCount, dropTargetPath, chatTarget } = dnd;
  return createPortal(
    <DragOverlay dropAnimation={null} zIndex={60}>
      {activeDragImage && (
        <div style={{ position: "relative", pointerEvents: "none" }}>
          {/* The card is card-sized and the sidebar is 180px wide, so over a folder
              row the preview sits squarely on top of the row it is about to drop
              into — the highlight underneath was unreadable, which is the whole
              complaint. Fade the picture out of the way and let the row show
              through; the chip below then says where it lands. */}
          <div style={{
            opacity: dropTargetPath !== null || chatTarget !== null ? 0.25 : 0.92,
            transition: "opacity .12s",
            boxShadow: "0 12px 32px -8px rgba(0,0,0,.6)", borderRadius: "var(--r-lg)",
          }}>
            <ImageCard image={activeDragImage} />
          </div>
          {/* Outside the faded wrapper: the count is the other thing you need to read
              at the moment of dropping. */}
          {activeDragCount > 1 && (
            <span style={{
              position: "absolute", top: -8, right: -8, zIndex: 2,
              padding: "2px 8px", borderRadius: 999,
              background: "var(--accent)", color: "var(--on-accent)",
              fontSize: 11, fontWeight: 600, fontFamily: '"Geist Mono", monospace',
            }}>
              {activeDragCount} images
            </span>
          )}
          {dropTargetPath !== null && (
            <span style={{
              position: "absolute", left: "50%", top: "50%", zIndex: 2,
              transform: "translate(-50%, -50%)", maxWidth: "94%",
              display: "flex", alignItems: "center", gap: 6,
              padding: "6px 11px", borderRadius: 999,
              background: "var(--accent)", color: "var(--on-accent)",
              fontSize: 12, fontWeight: 600,
              boxShadow: "0 6px 18px -6px rgba(0,0,0,.7)",
            }}>
              <FolderInput size={12} style={{ flexShrink: 0 }} />
              <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {dropTargetPath === "" ? "(root)" : dropTargetPath}
              </span>
            </span>
          )}
          {/* Over a chat pane: what a drop would do, in the folder chip's place. */}
          {chatTarget !== null && (
            <span data-testid="drag-chat-chip" style={{
              position: "absolute", left: "50%", top: "50%", zIndex: 2,
              transform: "translate(-50%, -50%)", maxWidth: "94%",
              display: "flex", alignItems: "center", gap: 6,
              padding: "6px 11px", borderRadius: 999,
              background: chatTarget.datasetId === datasetId ? "var(--accent)" : "var(--surface-3)",
              color: chatTarget.datasetId === datasetId ? "var(--on-accent)" : "var(--fg)",
              fontSize: 12, fontWeight: 600, whiteSpace: "nowrap",
              boxShadow: "0 6px 18px -6px rgba(0,0,0,.7)",
            }}>
              <MessageSquarePlus size={12} style={{ flexShrink: 0 }} />
              {chatTarget.datasetId === datasetId ? "Ask the analyst" : "Another dataset's chat"}
            </span>
          )}
        </div>
      )}
      {activeDragFolder && (
        <div style={{
          display: "flex", alignItems: "center", gap: 6,
          padding: "5px 10px", borderRadius: "var(--r)",
          background: "var(--surface-3)", border: "1px solid var(--accent)",
          boxShadow: "0 8px 24px -8px rgba(0,0,0,.6)",
          color: "var(--fg)", fontSize: 12.5, fontWeight: 600,
          pointerEvents: "none", opacity: 0.95, maxWidth: 220,
        }}>
          <Folder size={13} style={{ flexShrink: 0, opacity: 0.8 }} />
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {activeDragFolder.split("/").pop()}
          </span>
        </div>
      )}
    </DragOverlay>,
    document.body
  );
}
