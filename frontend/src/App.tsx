import { lazy, useCallback, useEffect, useState, Suspense } from "react";
import { BrowserRouter, Routes, Route, Navigate, useLocation, useNavigate, useParams } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "react-hot-toast";

import Sidebar from "./components/layout/Sidebar";
import TopBar from "./components/layout/TopBar";
import StartupWarningsBanner from "./components/layout/StartupWarningsBanner";
import {
  DatasetsPage,
  GalleryPage,
  ImageDetailPage,
  VideoDetailPage,
  CaptioningPage,
  QualityPage,
  StatsPage,
  HealthPage,
  ChatPage,
  ExportPage,
  TrainingPage,
  BulkEditPage,
  TagConsolidatePage,
  BooruPage,
  FileBrowserPage,
  SettingsPage,
  VersionsPage,
  ComfyPage,
  RunsPage,
  LogsPage,
  ComparePage,
} from "./pages/lazyPages";
import PaneContainer from "./components/pane/PaneContainer";
import ErrorBoundary from "./components/common/ErrorBoundary";
import ErrorConsole from "./components/common/ErrorConsole";
import KeyboardShortcutsModal from "./components/common/KeyboardShortcutsModal";
import FileDropGuard from "./components/common/FileDropGuard";

const DocViewerModal = lazy(() => import("./components/common/DocViewerModal"));
import { useGlobalShortcuts } from "./hooks/useGlobalShortcuts";
import { setFirstPaneNavigator, usePaneStore } from "./store/paneStore";
import { routeToView, viewToPath } from "./utils/paneRoute";
import { useChatStore } from "./store/chatStore";
import { useDocViewerStore } from "./store/docViewerStore";
import { resolveCurrentPageDoc } from "./constants/docsCatalog";

/** Shared fallback while a lazily-loaded page chunk is in flight. */
const pageFallback = <div style={{ padding: 40, color: "var(--fg-mute)" }}>Loading…</div>;

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 30_000 },
  },
});

/** Pages with no pane form (no `PageType`): split view steps aside for them, or they
 *  could not be reached at all while it is on, and a restored layout keeps it on. */
function isRoutedOnly(pathname: string): boolean {
  return /^\/(settings|logs)(\/|$)/.test(pathname);
}

/** The path `FirstPaneUrl` last moved the URL to. The first pane already shows it, so
 *  `RouteSyncer` lets that one change pass without a sync, which would otherwise seed
 *  the routed chat over the one the pane picked. */
let paneEcho: string | null = null;

/** "/datasets/x/" and "/datasets/x" are one page. */
function trimPath(path: string): string {
  return path.replace(/\/+$/, "") || "/";
}

function RouteSyncer() {
  const location = useLocation();
  const { enabled, syncFromRoute } = usePaneStore();
  useEffect(() => {
    const echo = paneEcho;
    paneEcho = null;
    if (echo !== null && trimPath(location.pathname) === echo) return;
    if (!enabled || isRoutedOnly(location.pathname)) return;
    const view = routeToView(location.pathname);
    // The routed chat page's chat, carried into its pane as split view takes over.
    if (view.page === "chat" && view.datasetId) view.chatId = useChatStore.getState().openChat[view.datasetId];
    syncFromRoute(view);
  }, [location.pathname, enabled, syncFromRoute]);
  return null;
}

/** The other half of `RouteSyncer`. The first pane is the routed one, so when the store
 *  changes its view (a click inside it, its header's pickers, closing the pane before
 *  it) the URL follows. Without this the Sidebar, which reads the dataset from the URL,
 *  stayed on the previous dataset, and a reload put the pane back there. A view on the
 *  path the URL already shows changes nothing here: what differs is state the route
 *  does not carry. */
function FirstPaneUrl() {
  const navigate = useNavigate();
  useEffect(() => {
    setFirstPaneNavigator((view, replace) => {
      const to = viewToPath(view);
      if (!to) return;
      const path = to.split("?")[0];
      if (path === trimPath(window.location.pathname)) {
        // The same page: only the query can differ (Compare's ids, kept current as
        // panes are removed). Replace it; the path, and so RouteSyncer, is unmoved.
        if (to.includes("?") && to !== path + window.location.search) navigate(to, { replace: true });
        return;
      }
      paneEcho = path;
      navigate(to, replace ? { replace: true } : undefined);
    });
    return () => setFirstPaneNavigator(null);
  }, [navigate]);
  return null;
}

/** Remounts routed pages that seed per-dataset state at mount (matching
 *  `PageRenderer.tsx`) when `:datasetId` changes in place. */
function DatasetKeyedRoute({ Component }: { Component: React.ComponentType }) {
  const { datasetId } = useParams<{ datasetId: string }>();
  return (
    <ErrorBoundary key={datasetId}>
      <Component />
    </ErrorBoundary>
  );
}

function MainContent() {
  const { enabled, layout } = usePaneStore();
  const location = useLocation();

  if (enabled && !isRoutedOnly(location.pathname)) {
    return (
      <div style={{ flex: 1, overflow: "hidden", display: "flex", flexDirection: "column" }}>
        <PaneContainer node={layout} isOnly={layout.type === "leaf"} />
      </div>
    );
  }

  return (
    <main style={{ flex: 1, overflowY: "auto" }}>
      <Suspense fallback={pageFallback}>
      <Routes>
        <Route path="/" element={<Navigate to="/datasets" replace />} />
        <Route path="/datasets" element={<ErrorBoundary><DatasetsPage /></ErrorBoundary>} />
        <Route path="/booru" element={<ErrorBoundary><BooruPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/gallery" element={<DatasetKeyedRoute Component={GalleryPage} />} />
        <Route path="/datasets/:datasetId/image/:imageId" element={<ErrorBoundary><ImageDetailPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/video/:videoId" element={<ErrorBoundary><VideoDetailPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/captioning" element={<ErrorBoundary><CaptioningPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/quality" element={<ErrorBoundary><QualityPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/stats" element={<ErrorBoundary><StatsPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/health" element={<ErrorBoundary><HealthPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/chat" element={<ErrorBoundary><ChatPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/export" element={<ErrorBoundary><ExportPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/training" element={<ErrorBoundary><TrainingPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/bulk-edit" element={<ErrorBoundary><BulkEditPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/consolidate" element={<DatasetKeyedRoute Component={TagConsolidatePage} />} />
        <Route path="/datasets/:datasetId/versions" element={<DatasetKeyedRoute Component={VersionsPage} />} />
        <Route path="/datasets/:datasetId/comfy" element={<ErrorBoundary><ComfyPage /></ErrorBoundary>} />
        <Route path="/datasets/:datasetId/runs" element={<ErrorBoundary><RunsPage /></ErrorBoundary>} />
        <Route path="/file-browser" element={<ErrorBoundary><FileBrowserPage /></ErrorBoundary>} />
        <Route path="/compare" element={<ErrorBoundary><ComparePage /></ErrorBoundary>} />
        <Route path="/settings" element={<ErrorBoundary><SettingsPage /></ErrorBoundary>} />
        <Route path="/logs" element={<ErrorBoundary><LogsPage /></ErrorBoundary>} />
      </Routes>
      </Suspense>
    </main>
  );
}

function AppShell() {
  const location = useLocation();
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const toggleShortcuts = useCallback(() => setShortcutsOpen((v) => !v), []);
  useGlobalShortcuts(toggleShortcuts);

  const openDocTarget = useDocViewerStore((s) => s.target);
  const openDocNonce = useDocViewerStore((s) => s.openNonce);
  const openDoc = useDocViewerStore((s) => s.openDoc);
  const closeDoc = useDocViewerStore((s) => s.closeDoc);
  const handleOpenDocs = useCallback(
    () => openDoc(resolveCurrentPageDoc(location.pathname)),
    [openDoc, location.pathname],
  );

  return (
    <>
      <RouteSyncer />
      <FirstPaneUrl />
      <FileDropGuard />
      <div style={{ "--sidebar-w": "240px", display: "grid", gridTemplateColumns: "var(--sidebar-w) 1fr", gridTemplateRows: "minmax(0, 1fr)", height: "100vh", overflow: "hidden" } as any}>
        <Sidebar />
        <div style={{ display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0, overflow: "hidden" }}>
          <TopBar onOpenDocs={handleOpenDocs} onOpenShortcuts={() => setShortcutsOpen(true)} />
          <StartupWarningsBanner />
          <MainContent />
        </div>
      </div>
      {shortcutsOpen && <KeyboardShortcutsModal onClose={() => setShortcutsOpen(false)} />}
      {openDocTarget && (
        <ErrorBoundary>
          <Suspense fallback={null}>
            <DocViewerModal key={openDocNonce} initial={openDocTarget} onClose={closeDoc} />
          </Suspense>
        </ErrorBoundary>
      )}
      <ErrorConsole />
      <Toaster
        position="bottom-right"
        toastOptions={{
          style: { background: "var(--surface-2)", color: "var(--fg)", border: "1px solid var(--line-2)" },
        }}
      />
    </>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
