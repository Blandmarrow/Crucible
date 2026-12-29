import { createContext, useContext, useMemo } from "react";
import type { ChatRefs, FilterRef, ImageRef } from "../../api/chats";

/** The numbers a chat gave images and filters (docs/dev/analyst/refs.md), indexed for
 *  the reply's chips. Only a number the server gave out has an entry, so a number the
 *  model made up stays as typed. */
export interface ChatRefIndex {
  datasetId: string;
  images: Map<number, ImageRef>;
  filters: Map<number, FilterRef>;
  /** Open a cited Crucible user guide in `DocViewerModal`. */
  onOpenDoc?: (slug: string, anchor?: string) => void;
}

const ChatRefsContext = createContext<ChatRefIndex | null>(null);

export const ChatRefsProvider = ChatRefsContext.Provider;

export function useChatRefIndex(
  datasetId: string,
  refs: ChatRefs | undefined,
  onOpenDoc?: (slug: string, anchor?: string) => void,
): ChatRefIndex {
  return useMemo(() => ({
    datasetId,
    images: new Map((refs?.images ?? []).map((r) => [r.n, r])),
    filters: new Map((refs?.filters ?? []).map((r) => [r.n, r])),
    onOpenDoc,
  }), [datasetId, refs, onOpenDoc]);
}

export function useChatRefs(): ChatRefIndex | null {
  return useContext(ChatRefsContext);
}
