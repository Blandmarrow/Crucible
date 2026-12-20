import { useEffect, useRef } from "react";
import { useLocation, useMatch, useNavigate } from "react-router";
import { GO_CHORD_BY_KEY } from "../constants/shortcuts";
import { currentPaneView, listLeafIds, usePaneStore } from "../store/paneStore";
import { hasOpenModal, isInOverlay, isTextEntryTarget } from "../utils/keyboard";

const CHORD_TIMEOUT_MS = 800;

function isRoutedOnly(pathname: string): boolean {
  return /^\/(settings|logs)(\/|$)/.test(pathname);
}

/**
 * App-wide keyboard shortcuts mounted once inside `<BrowserRouter>`:
 * - `?`: toggle the Keyboard Shortcuts modal
 * - `Backquote` (`§` on Nordic/ISO, `` ` `` on US — the key above Tab): cycle active
 *   split pane forward (`Shift` reverses direction) and move DOM focus into that pane
 * - `g` + <key> within 800 ms: navigate to global or active-dataset pages.
 *   The first `g` arms on `window` bubble (after `document`-level page handlers like
 *   `ImageDetailPage`'s label hotkeys have had a chance to call `e.preventDefault()`),
 *   while the second key of an already-armed chord resolves on `window` capture so a
 *   chord like `g f` always beats a label hotkey bound to `f`.
 */
export function useGlobalShortcuts(onToggleHelp: () => void) {
  const navigate = useNavigate();
  const location = useLocation();
  const dsMatch = useMatch("/datasets/:datasetId/*");
  const urlDatasetId = dsMatch?.params?.datasetId;

  const pendingGRef = useRef(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const clearChord = () => {
      pendingGRef.current = false;
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };

    // Capture phase: resolve the second key of an already-armed `g` chord before
    // page-level handlers (such as label hotkeys on `document`) can consume it.
    const onCaptureKeyDown = (e: KeyboardEvent) => {
      if (!pendingGRef.current) return;
      if (isTextEntryTarget(e) || isInOverlay(e) || hasOpenModal()) {
        clearChord();
        return;
      }
      // Bare modifier key (e.g. Shift before `?`) shouldn't consume a chord target;
      // clear only on a real key.
      if (e.key === "Shift" || e.key === "Control" || e.key === "Meta" || e.key === "Alt") return;

      clearChord();
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const target = GO_CHORD_BY_KEY[e.key.toLowerCase()];
      if (!target) return;

      const store = usePaneStore.getState();
      const inSplit = store.enabled && !isRoutedOnly(location.pathname);

      if (target.routedOnlyPath) {
        e.preventDefault();
        navigate(target.routedOnlyPath);
        return;
      }

      if (target.globalPath && target.page) {
        e.preventDefault();
        if (inSplit) {
          store.setView(store.activePaneId, { page: target.page });
        } else {
          navigate(target.globalPath);
        }
        return;
      }

      if (target.datasetSegment && target.page) {
        const activePaneDs = inSplit ? currentPaneView(store.activePaneId)?.datasetId : undefined;
        const dsId = activePaneDs ?? urlDatasetId;
        if (!dsId) return;
        e.preventDefault();
        if (inSplit) {
          store.setView(store.activePaneId, { page: target.page, datasetId: dsId });
        } else {
          navigate(`/datasets/${dsId}/${target.datasetSegment}`);
        }
      }
    };

    // Bubble phase: runs after element and `document` handlers, so `e.defaultPrevented`
    // is already set if a label hotkey bound to `g` claimed the event.
    const onBubbleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (isTextEntryTarget(e) || isInOverlay(e) || hasOpenModal()) {
        clearChord();
        return;
      }

      // `?` opens the keyboard shortcuts cheat sheet.
      if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        clearChord();
        e.preventDefault();
        onToggleHelp();
        return;
      }

      // Physical Backquote key (`§` on Nordic/ISO, `` ` `` on US — directly above Tab):
      // cycle active split pane when split view has 2+ panes.
      if (e.code === "Backquote" && !e.ctrlKey && !e.metaKey && !e.altKey) {
        clearChord();
        const store = usePaneStore.getState();
        if (!store.enabled || isRoutedOnly(location.pathname)) return;
        const leaves = listLeafIds(store.layout);
        if (leaves.length < 2) return;
        e.preventDefault();
        const curIdx = Math.max(0, leaves.indexOf(store.activePaneId));
        const delta = e.shiftKey ? -1 : 1;
        const nextId = leaves[(curIdx + delta + leaves.length) % leaves.length];
        store.setActivePaneId(nextId);
        const paneEl = document.querySelector<HTMLElement>(`[data-pane-id="${nextId}"]`);
        paneEl?.focus({ preventScroll: true });
        return;
      }

      // First key of a `g` chord.
      if (
        e.key.toLowerCase() === "g" &&
        !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey &&
        !e.repeat
      ) {
        pendingGRef.current = true;
        if (timerRef.current !== null) clearTimeout(timerRef.current);
        timerRef.current = setTimeout(clearChord, CHORD_TIMEOUT_MS);
      }
    };

    window.addEventListener("keydown", onCaptureKeyDown, true);
    window.addEventListener("keydown", onBubbleKeyDown);
    return () => {
      clearChord();
      window.removeEventListener("keydown", onCaptureKeyDown, true);
      window.removeEventListener("keydown", onBubbleKeyDown);
    };
  }, [navigate, location.pathname, urlDatasetId, onToggleHelp]);
}
