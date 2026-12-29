import { create } from "zustand";
import type { DocViewerTarget } from "../api/docs";

interface DocViewerState {
  target: DocViewerTarget | null;
  openNonce: number;
  openDoc: (target?: DocViewerTarget) => void;
  closeDoc: () => void;
}

/** Shared state for the app-wide in-app documentation browser (`DocViewerModal`).
 *  Mounted once in `AppShell`, opened from TopBar, Analyst chat chips, and PageGuide. */
export const useDocViewerStore = create<DocViewerState>((set) => ({
  target: null,
  openNonce: 0,
  openDoc: (target) =>
    set((s) => ({
      target: target ?? { slug: "features" },
      openNonce: s.openNonce + 1,
    })),
  closeDoc: () => set({ target: null }),
}));
