import { ChevronDown, ChevronRight, PanelRight } from "lucide-react";
import SidebarVersionPanel from "../versioning/SidebarVersionPanel";
import { useOpenChatBeside } from "../../hooks/useOpenChatBeside";
import type { SidebarData } from "../../hooks/useSidebarData";
import DatasetSwitcherRow from "./DatasetSwitcherRow";
import NavItem from "./SidebarNavItem";
import {
  IcoBulkEdit,
  IcoCaptioning,
  IcoChat,
  IcoComfy,
  IcoConsolidate,
  IcoExport,
  IcoGallery,
  IcoHealth,
  IcoQuality,
  IcoRuns,
  IcoStats,
  IcoTraining,
  IcoVersions,
} from "./SidebarIcons";

interface Props {
  datasetId: string;
  currentSegment: string;
  data: SidebarData;
}

export default function SidebarDatasetNav({ datasetId, currentSegment, data }: Props) {
  const openChatBeside = useOpenChatBeside();
  const {
    datasets,
    dataset,
    branches,
    activeBranch,
    imgCount,
    healthOpenCount,
    healthTailColor,
    analystActive,
    automateCollapsed,
    toggleAutomate,
    runsActiveOrPausedCount,
    runsHasPaused,
    runsHasRunning,
    trainingRunCount,
  } = data;

  return (
    <>
      {/* Compact Dataset + Version switcher card */}
      <div className="sidebar-card" data-testid="sidebar-dataset-card">
        <DatasetSwitcherRow
          datasetId={datasetId}
          activeName={dataset?.name ?? "…"}
          datasets={datasets ?? []}
          currentSegment={currentSegment}
        />
        {activeBranch && (
          <SidebarVersionPanel
            key={datasetId}
            datasetId={datasetId}
            branches={branches}
            activeBranch={activeBranch}
            currentBranchId={dataset?.current_branch_id ?? undefined}
            embedded
          />
        )}
      </div>

      {/* Group 1: CURATE */}
      <div className="sidebar-group-h" data-testid="sidebar-group-curate">Curate</div>
      <NavItem
        to={`/datasets/${datasetId}/gallery`}
        icon={<IcoGallery />}
        label="Gallery"
        tail={imgCount != null ? imgCount.toLocaleString() : undefined}
      />
      <NavItem to={`/datasets/${datasetId}/quality`} icon={<IcoQuality />} label="Score images" />
      <NavItem to={`/datasets/${datasetId}/stats`} icon={<IcoStats />} label="Stats" />
      <NavItem
        to={`/datasets/${datasetId}/health`}
        icon={<IcoHealth />}
        label="Health"
        tail={healthOpenCount > 0 ? healthOpenCount.toLocaleString() : undefined}
        tailColor={healthOpenCount > 0 ? healthTailColor : undefined}
        testId="sidebar-health-link"
      />
      <div style={{ position: "relative" }}>
        <NavItem
          to={`/datasets/${datasetId}/chat`}
          icon={<IcoChat />}
          label="Analyst"
          pulseDot={analystActive}
          rightPad={34}
        />
        <button
          type="button"
          className="icon-btn"
          aria-label="Open the analyst beside this page"
          title="Open the analyst beside this page"
          data-sidebar-roving="skip"
          onClick={() => openChatBeside(datasetId)}
          style={{ position: "absolute", right: 4, top: "50%", transform: "translateY(-50%)", width: 26, height: 26 }}
        >
          <PanelRight size={14} />
        </button>
      </div>

      {/* Group 2: REFINE */}
      <div className="sidebar-group-h" data-testid="sidebar-group-refine">Refine</div>
      <NavItem to={`/datasets/${datasetId}/captioning`} icon={<IcoCaptioning />} label="Captioning" />
      <NavItem to={`/datasets/${datasetId}/bulk-edit`} icon={<IcoBulkEdit />} label="Bulk Edit" />
      <NavItem to={`/datasets/${datasetId}/consolidate`} icon={<IcoConsolidate />} label="Consolidate Tags" />

      {/* Group 3: AUTOMATE (collapsible, persisted in localStorage) */}
      <button
        type="button"
        className="sidebar-group-h sidebar-group-btn"
        aria-expanded={!automateCollapsed}
        data-testid="sidebar-group-automate"
        onClick={toggleAutomate}
      >
        <span style={{ flex: 1 }}>Automate</span>
        {automateCollapsed && (runsHasRunning || runsHasPaused) && (
          <span
            className={runsHasPaused ? "sidebar-warn-dot" : "sidebar-pulse-dot"}
            data-testid="sidebar-automate-collapsed-dot"
            title={runsHasPaused ? "Active or paused runs/plans" : "Runs or plans running"}
          />
        )}
        {automateCollapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
      </button>
      {!automateCollapsed && (
        <>
          <NavItem to={`/datasets/${datasetId}/comfy`} icon={<IcoComfy />} label="ComfyUI" />
          <NavItem
            to={`/datasets/${datasetId}/runs`}
            icon={<IcoRuns />}
            label="Runs"
            tail={runsActiveOrPausedCount > 0 ? runsActiveOrPausedCount.toLocaleString() : undefined}
            tailColor={runsHasPaused ? "var(--warn)" : runsHasRunning ? "var(--accent-text)" : undefined}
            testId="sidebar-runs-link"
          />
        </>
      )}

      {/* Group 4: SHIP & ITERATE */}
      <div className="sidebar-group-h" data-testid="sidebar-group-ship">Ship &amp; Iterate</div>
      <NavItem to={`/datasets/${datasetId}/versions`} icon={<IcoVersions />} label="Versions" />
      <NavItem to={`/datasets/${datasetId}/export`} icon={<IcoExport />} label="Export" />
      <NavItem
        to={`/datasets/${datasetId}/training`}
        icon={<IcoTraining />}
        label="Training"
        tail={trainingRunCount > 0 ? trainingRunCount.toLocaleString() : undefined}
        testId="sidebar-training-link"
      />
    </>
  );
}
