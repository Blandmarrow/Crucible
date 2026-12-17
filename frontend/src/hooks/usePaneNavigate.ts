import { useCallback } from "react";
import { useNavigate } from "react-router";
import { usePaneContext } from "../contexts/PaneContext";
import { isRoutedPane, usePaneStore } from "../store/paneStore";
import type { PaneView } from "../contexts/PaneContext";
import { viewToPath } from "../utils/paneRoute";

/** True when the history entry before this one is the app's own, so a pop stays in the
 *  app. React Router numbers its entries in `history.state.idx`: 0 for the entry a deep
 *  link, a typed URL or a new tab loads, one more for each push after it. A reload keeps
 *  the number, and the entries before it are still the app's. */
function canPopInApp(): boolean {
  const idx = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof idx === "number" && idx > 0;
}

export function usePaneNavigate() {
  const navigate = useNavigate();
  const ctx = usePaneContext();
  const setView = usePaneStore((s) => s.setView);

  // Navigate to a page — updates pane view when inside a pane, URL when not. In the
  // first pane the store moves the URL too (`setFirstPaneNavigator`), with `replace`.
  const go = useCallback(
    (url: string, view: PaneView, opts?: { replace?: boolean }) => {
      if (ctx) {
        setView(ctx.paneId, view, opts);
      } else {
        navigate(url, opts?.replace ? { replace: true } : undefined);
      }
    },
    [ctx, setView, navigate],
  );

  // Go back. Where the URL follows this page (no split view, or its first pane) and the
  // entry before is the app's, pop it, so the browser's own Back is not then one press
  // behind. Otherwise show `fallbackView` in place: a pop after a deep link would leave
  // the app, and the other panes have no history to pop.
  const back = useCallback(
    (fallbackView: PaneView) => {
      if ((!ctx || isRoutedPane(ctx.paneId)) && canPopInApp()) {
        navigate(-1);
      } else if (ctx) {
        setView(ctx.paneId, fallbackView, { replace: true });
      } else {
        const to = viewToPath(fallbackView);
        if (to) navigate(to, { replace: true });
      }
    },
    [ctx, setView, navigate],
  );

  return { go, back };
}
