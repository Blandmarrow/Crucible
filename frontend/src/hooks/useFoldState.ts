import { useCallback, useState } from "react";
import { loadPersisted, savePersisted } from "../utils/persistentState";

/** Which of a page's `FoldSection`s are open, remembered per browser under `storageKey`
 *  as `{ [section]: boolean }`. A section the stored blob does not name takes `defaults`,
 *  which must be a module-level constant (it is a callback dependency). */
export function useFoldState<K extends string>(storageKey: string, defaults: Record<K, boolean>) {
  const [state, setState] = useState<Record<K, boolean>>(() => loadPersisted(storageKey, defaults));
  const isOpen = useCallback((k: K) => state[k] ?? defaults[k], [state, defaults]);
  const toggle = useCallback((k: K) => {
    setState((prev) => {
      const next = { ...prev, [k]: !(prev[k] ?? defaults[k]) };
      savePersisted(storageKey, next);
      return next;
    });
  }, [storageKey, defaults]);
  return { isOpen, toggle };
}
