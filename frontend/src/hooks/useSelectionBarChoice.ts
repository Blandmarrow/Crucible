import { useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { appDataApi, SELECTION_BAR_PATH } from "../api/appData";
import { SELECTION_BAR_QUERY_KEY } from "../constants/queryKeys";
import { serverWritesSettled, writeToServer } from "../utils/serverWriter";
import {
  DEFAULT_CHOICE, hydrateSelectionBar, toSaved, type SelectionBarChoice,
} from "../components/gallery/selectionBarActions";

/**
 * The gallery selection bar's chosen actions, one choice for every dataset and every
 * pane. The bar shows the defaults until the saved choice arrives rather than holding
 * the gallery back for it, so `loaded` is what gates editing: an edit made before the
 * saved choice is read would overwrite it.
 *
 * A save updates the cache at once, so each pane's bar follows it, and is written
 * through `writeToServer`, which orders and retries it. Reset is a DELETE, back to NULL
 * ("never saved"), so the defaults of a later build apply rather than today's.
 */
export function useSelectionBarChoice() {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: SELECTION_BAR_QUERY_KEY,
    queryFn: async () => {
      // A read before a pending write lands would put the old choice back on screen.
      await serverWritesSettled(SELECTION_BAR_PATH);
      return appDataApi.getSelectionBar();
    },
    // This browser's own edits go straight into the cache; another browser's edit
    // shows on the next load, which is all a layout preference needs.
    staleTime: Infinity,
  });

  const choice: SelectionBarChoice = useMemo(
    () => (query.isSuccess ? hydrateSelectionBar(query.data) : DEFAULT_CHOICE),
    [query.isSuccess, query.data],
  );

  const save = (next: SelectionBarChoice) => {
    const value = toSaved(next);
    qc.setQueryData(SELECTION_BAR_QUERY_KEY, value);
    writeToServer(SELECTION_BAR_PATH, "PUT", { value });
  };

  const reset = () => {
    qc.setQueryData(SELECTION_BAR_QUERY_KEY, null);
    writeToServer(SELECTION_BAR_PATH, "DELETE");
  };

  return { choice, loaded: query.isSuccess, failed: query.isError, retry: query.refetch, save, reset };
}
