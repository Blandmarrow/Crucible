/** Dropping gallery cards onto the analyst chat (M12 batch F4, docs/dev/analyst/images-chat.md
 *  § Attachments). The gallery's drag is dnd-kit inside `GalleryPage`, and a chat pane is
 *  another pane's tree, so it cannot be a droppable. Instead every chat pane marks its root
 *  with `data-chat-drop` (its dataset) and `data-chat-pane` (its pane), and the gallery
 *  hit-tests the pointer against those rects. Its `DragOverlay` is portaled to the body,
 *  so the card already travels over the chat. Plain functions, in their own module for
 *  `react-refresh/only-export-components`. */

export interface ChatZone {
  datasetId: string;
  pane: string;
  rect: DOMRect;
}

/** Every chat pane on screen, measured once: panes do not move during a drag. */
export function chatDropZones(): ChatZone[] {
  return Array.from(document.querySelectorAll<HTMLElement>("[data-chat-drop]")).map((el) => ({
    datasetId: el.dataset.chatDrop ?? "",
    pane: el.dataset.chatPane ?? "",
    rect: el.getBoundingClientRect(),
  }));
}

/** The chat pane under a point, or null. */
export function chatZoneAt(zones: ChatZone[], x: number, y: number): ChatZone | null {
  return zones.find((z) => x >= z.rect.left && x <= z.rect.right && y >= z.rect.top && y <= z.rect.bottom) ?? null;
}
