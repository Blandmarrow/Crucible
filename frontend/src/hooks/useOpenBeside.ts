import { useCallback } from "react";
import { useNavigate } from "react-router";
import { usePaneContext } from "../contexts/PaneContext";
import type { PaneView } from "../contexts/PaneContext";
import { neighbourLeafId, usePaneStore } from "../store/paneStore";

/**
 * Open a page *beside* the current one. In split view that is the neighbouring
 * pane (`neighbourLeafId`), which then becomes the active pane, so whatever asked
 * for it stays on screen: the gallery that opened a comparison, or the comparison
 * that opened an image's detail view. With one pane, or outside split view, it
 * behaves like `usePaneNavigate().go`.
 *
 * `opts.replace` applies to the routed case only, as with `go`.
 *
 * `opts.split` is for a page that must stay on screen whatever the layout, the
 * analyst chat: with no neighbour to open in, a new pane is split off this one (and
 * split view turned on if it is off) instead of this page being replaced. A chat that
 * navigated itself away was gone, and reopening Analyst showed the newest chat, not
 * the one being read.
 */
export function useOpenBeside() {
  const navigate = useNavigate();
  const ctx = usePaneContext();

  return useCallback(
    (url: string, view: PaneView, opts?: { replace?: boolean; split?: boolean }) => {
      const store = usePaneStore.getState();
      const neighbour = ctx ? neighbourLeafId(store.layout, ctx.paneId) : null;
      let target: string;
      if (neighbour) {
        target = neighbour;
        store.setView(target, view);
      } else if (opts?.split) {
        // `openBeside` splits when there is no neighbour to use, and from outside a
        // pane (routed mode) it turns split view on with this page in the first pane.
        target = store.openBeside(ctx?.paneId ?? null, view);
      } else if (ctx) {
        target = ctx.paneId;
        store.setView(target, view);
      } else {
        navigate(url, opts?.replace ? { replace: true } : undefined);
        return;
      }
      // After the click has finished bubbling: the calling pane's wrapper
      // (`PaneContainer`) makes *itself* active on click, and set now, that would
      // run second and win, leaving the opened page's key guards dead until the
      // user clicked it. React dispatches the whole bubble inside one native
      // listener, so a microtask lands after it.
      queueMicrotask(() => usePaneStore.getState().setActivePaneId(target));
    },
    [ctx, navigate],
  );
}
