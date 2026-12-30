import { Link, NavLink, useMatch } from "react-router";
import CrucibleMark from "../common/CrucibleMark";
import { releaseNotesUrl, useAppVersion } from "../../hooks/useAppVersion";
import { useSidebarData } from "../../hooks/useSidebarData";
import { useErrorConsoleStore } from "../../store/errorConsoleStore";
import { useUiPrefsStore } from "../../store/uiPrefsStore";
import { isInOverlay, isTextEntryTarget } from "../../utils/keyboard";
import NavItem from "./SidebarNavItem";
import SidebarDatasetNav from "./SidebarDatasetNav";
import SidebarMeters from "./SidebarMeters";
import {
  IcoBooru,
  IcoDatasets,
  IcoFileBrowser,
  IcoGallery,
  IcoLogs,
  IcoSettings,
} from "./SidebarIcons";

export default function Sidebar() {
  const match = useMatch("/datasets/:datasetId/*");
  const datasetId = match?.params?.datasetId;
  const rest = match?.params?.["*"] ?? "";
  const currentSegment = rest.split("/")[0] || "gallery";

  const errorCount = useErrorConsoleStore((s) => s.errors.length);
  const appVersion = useAppVersion();
  const showBooruInSidebar = useUiPrefsStore((s) => s.showBooruInSidebar);
  const sidebarData = useSidebarData(datasetId);
  const { datasets, datasetsFetched, recentDatasets } = sidebarData;

  return (
    <aside style={{
      background: "var(--surface-1)",
      borderRight: "1px solid var(--line)",
      display: "flex", flexDirection: "column",
      height: "100%", minWidth: 0, minHeight: 0, overflow: "hidden",
    }}>
      {/* Brand (49px, exact 5x5 CrucibleMark + stacked Crucible / v{appVersion}) */}
      <div style={{
        padding: "0 16px",
        display: "grid",
        gridTemplateColumns: "auto 1fr",
        gridTemplateRows: "auto auto",
        columnGap: 10,
        alignContent: "center",
        borderBottom: "1px solid var(--line)",
        height: 49,
        flexShrink: 0,
      }}>
        <Link
          to="/datasets"
          tabIndex={-1}
          aria-hidden="true"
          style={{
            gridColumn: 1,
            gridRow: "1 / span 2",
            alignSelf: "center",
            display: "flex",
            textDecoration: "none",
          }}
        >
          <CrucibleMark size={22} />
        </Link>
        <Link
          to="/datasets"
          data-testid="sidebar-brand-link"
          style={{
            gridColumn: 2,
            gridRow: 1,
            justifySelf: "start",
            fontWeight: 600,
            letterSpacing: "-0.01em",
            fontSize: 14,
            lineHeight: 1.2,
            color: "var(--fg)",
            textDecoration: "none",
          }}
        >
          Crucible
        </Link>
        <div style={{
          gridColumn: 2,
          gridRow: 2,
          color: "var(--fg-dim)",
          fontSize: 11,
          marginTop: 1,
          letterSpacing: ".02em",
          fontFamily: "Geist Mono, monospace",
          minHeight: 14,
          lineHeight: 1.25,
        }}>
          {appVersion && (
            <a
              href={releaseNotesUrl(appVersion)}
              target="_blank"
              rel="noreferrer"
              title={`Crucible ${appVersion}: open the release notes on GitHub`}
              data-testid="sidebar-version"
              style={{ color: "inherit", textDecoration: "none" }}
              onMouseEnter={(e) => { e.currentTarget.style.textDecoration = "underline"; }}
              onMouseLeave={(e) => { e.currentTarget.style.textDecoration = "none"; }}
            >
              v{appVersion}
            </a>
          )}
        </div>
      </div>

      {/* Primary navigation: fixed top Datasets landmark + scrollable middle + pinned bottom Utility Dock */}
      <nav
        aria-label="Primary navigation"
        onKeyDown={(e) => {
          if (e.ctrlKey || e.metaKey || e.altKey || isTextEntryTarget(e) || isInOverlay(e)) return;
          if (e.key === "ArrowRight") {
            const pane = document.querySelector<HTMLElement>('[data-testid="pane-leaf"][data-active="true"]');
            const root = pane ?? document.querySelector<HTMLElement>("main");
            if (!root) return;
            const isVisible = (el: HTMLElement | null): el is HTMLElement =>
              !!el && !el.closest("[inert], [aria-hidden='true']") && el.getClientRects().length > 0;
            const preferred = [
              '[data-testid="gallery-tile"][tabindex="0"]',
              '[data-testid="fs-row"][tabindex="0"]',
              "[data-dataset-id]",
            ];
            let target: HTMLElement | null = null;
            for (const sel of preferred) {
              const candidate = root.querySelector<HTMLElement>(sel);
              if (isVisible(candidate)) {
                target = candidate;
                break;
              }
            }
            if (!target) {
              const fallback = Array.from(
                root.querySelectorAll<HTMLElement>(
                  'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]',
                ),
              );
              target = fallback.find(isVisible) ?? null;
            }
            if (target) {
              e.preventDefault();
              target.focus();
              target.scrollIntoView({ block: "nearest" });
            }
            return;
          }
          if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
          const items = Array.from(
            e.currentTarget.querySelectorAll<HTMLElement>(
              'a[href], button:not(:disabled):not([data-sidebar-roving="skip"])',
            ),
          ).filter((el) => !el.closest('[role="dialog"], [role="menu"]') && el.getClientRects().length > 0);
          if (items.length === 0) return;
          const active = document.activeElement as HTMLElement | null;
          const idx = active ? items.indexOf(active) : -1;
          if (idx === -1) return;
          e.preventDefault();
          let nextIdx = idx;
          if (e.key === "ArrowDown") nextIdx = (idx + 1) % items.length;
          else if (e.key === "ArrowUp") nextIdx = (idx - 1 + items.length) % items.length;
          else if (e.key === "Home") nextIdx = 0;
          else if (e.key === "End") nextIdx = items.length - 1;
          items[nextIdx]?.focus();
          items[nextIdx]?.scrollIntoView({ block: "nearest" });
        }}
        style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}
      >
        {/* Top landmark (identical Y across Global and Dataset views) */}
        <div style={{ padding: "8px 8px 4px 10px", flexShrink: 0 }}>
          <NavItem
            to="/datasets"
            icon={<IcoDatasets />}
            label="Datasets"
            tail={datasetsFetched && datasets ? datasets.length.toLocaleString() : undefined}
            testId="sidebar-datasets-link"
          />
        </div>

        {/* Scrollable body: Global RECENT DATASETS vs Dataset Switcher + 4 lifecycle groups */}
        <div style={{ padding: "0 8px 10px 10px", display: "flex", flexDirection: "column", gap: 1, flex: 1, overflowY: "auto", minHeight: 0 }}>
          {!datasetId ? (
            recentDatasets.length > 0 && (
              <div data-testid="sidebar-recent-datasets">
                <div className="sidebar-group-h" style={{ marginTop: 6 }}>
                  Recent datasets
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 1 }}>
                  {recentDatasets.map((ds) => (
                    <NavItem
                      key={ds.id}
                      to={`/datasets/${ds.id}/gallery`}
                      icon={<IcoGallery />}
                      label={ds.name}
                      tail={ds.image_count.toLocaleString()}
                      testId={`sidebar-recent-${ds.id}`}
                    />
                  ))}
                </div>
              </div>
            )
          ) : (
            <SidebarDatasetNav
              datasetId={datasetId}
              currentSegment={currentSegment}
              data={sidebarData}
            />
          )}
        </div>

        {/* Consistent pinned bottom Utility Dock (identical on Global and Dataset views) */}
        <div
          className={showBooruInSidebar ? "sidebar-dock cols-4" : "sidebar-dock cols-3"}
          data-testid="sidebar-utility-dock"
        >
          {showBooruInSidebar && (
            <NavLink
              to="/booru"
              aria-label="Booru Browser"
              title="Booru Browser"
              className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
              data-testid="dock-booru"
            >
              <IcoBooru />
              <span>Booru</span>
            </NavLink>
          )}
          <NavLink
            to="/file-browser"
            aria-label="File Browser"
            title="File Browser"
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-files"
          >
            <IcoFileBrowser />
            <span>Files</span>
          </NavLink>
          <NavLink
            to="/logs"
            aria-label={errorCount > 0 ? `Logs (${errorCount} errors)` : "Logs"}
            title={errorCount > 0 ? `Logs (${errorCount} error${errorCount === 1 ? "" : "s"})` : "Logs"}
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-logs"
          >
            <IcoLogs />
            <span>Logs</span>
            {errorCount > 0 && <span className="sidebar-dock-dot" data-testid="sidebar-logs-error-dot" />}
          </NavLink>
          <NavLink
            to="/settings"
            aria-label="Settings"
            title="Settings"
            className={({ isActive }) => `sidebar-dock-item${isActive ? " active" : ""}`}
            data-testid="dock-settings"
          >
            <IcoSettings />
            <span>Settings</span>
          </NavLink>
        </div>
      </nav>

      {/* Hardware stats footer */}
      <SidebarMeters />
    </aside>
  );
}
