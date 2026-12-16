import { useCallback } from "react";
import { useLocation } from "react-router";
import { usePaneContext } from "../contexts/PaneContext";
import { findLeafWhere, firstLeafId, usePaneStore } from "../store/paneStore";

/**
 * Open a dataset's analyst chat beside the current page (M12 phase 2e): in the
 * neighbouring pane, or in a new pane split off this one, turning split view on if it
 * is off. A pane already showing that dataset's chat is focused instead, so the action
 * never stacks a second chat. Works from inside a pane and from outside one (the
 * sidebar), where "this one" is the active pane.
 */
export function useOpenChatBeside() {
  const ctx = usePaneContext();
  const { pathname } = useLocation();
  return useCallback(
    (datasetId: string) => {
      const store = usePaneStore.getState();
      // Already reading this dataset's chat, routed: there is nothing to open beside.
      if (!store.enabled && pathname.startsWith(`/datasets/${datasetId}/chat`)) return;
      // With split view off, panes the user arranged are kept and come back
      // (`openBeside`), so a chat among them is the one to focus, on the chat it was
      // showing. Not the first pane's: that one is about to be given to the routed page.
      const kept = store.enabled || store.layout.type === "split";
      const open = kept
        ? findLeafWhere(store.layout, (v) => v.page === "chat" && v.datasetId === datasetId,
                        store.enabled ? undefined : firstLeafId(store.layout))
        : null;
      if (open && !store.enabled) store.setEnabled(true);
      const target = open ? open.id : store.openBeside(ctx?.paneId ?? null, { page: "chat", datasetId });
      // After the click has finished bubbling, as in `useOpenBeside`: the calling pane's
      // wrapper makes itself active on click, and would otherwise win.
      queueMicrotask(() => usePaneStore.getState().setActivePaneId(target));
    },
    [ctx, pathname],
  );
}
