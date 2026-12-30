import { useGpuStats } from "../../hooks/useGpuStats";
import { useCpuRamStats } from "../../hooks/useCpuRamStats";
import { IcoCpu, IcoGpu, IcoRam } from "./SidebarIcons";

/* ── Hardware meter row ── */
function MeterRow({ icon, label, value, pct }: {
  icon: React.ReactNode;
  label: string;
  value: string | null;
  pct: number | null;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 10, minHeight: 23 }}>
      {icon}
      <div style={{ flex: 1, minWidth: 0 }}>
        {value != null ? (
          <>
            <div style={{ display: "flex", justifyContent: "space-between", gap: 8, fontSize: 11 }}>
              <span
                title={label}
                style={{ color: "var(--fg-mute)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0 }}
              >
                {label}
              </span>
              <span className="mono" style={{ color: "var(--fg-dim)", flexShrink: 0 }}>{value}</span>
            </div>
            <div style={{ height: 3, background: "var(--surface-3)", borderRadius: 2, overflow: "hidden", marginTop: 4 }}>
              <div style={{
                height: "100%", background: "var(--accent)",
                width: `${pct}%`, borderRadius: 2,
              }} />
            </div>
          </>
        ) : (
          <span style={{ color: "var(--fg-soft)", fontSize: 11 }}>No {label} data</span>
        )}
      </div>
    </div>
  );
}

export default function SidebarMeters() {
  const gpu = useGpuStats();
  const cpuRam = useCpuRamStats();

  return (
    <div style={{
      borderTop: "1px solid var(--line)", padding: "10px 12px",
      display: "flex", flexDirection: "column", gap: 8,
      color: "var(--fg-mute)", fontSize: 12, flexShrink: 0,
    }}>
      <MeterRow
        icon={<IcoCpu />}
        label="CPU"
        value={cpuRam ? `${cpuRam.cpu_pct.toFixed(1)}%` : null}
        pct={cpuRam ? Math.min(100, cpuRam.cpu_pct) : null}
      />
      <MeterRow
        icon={<IcoRam />}
        label="RAM"
        value={cpuRam ? `${(cpuRam.ram_used_mb / 1024).toFixed(1)} / ${(cpuRam.ram_total_mb / 1024).toFixed(1)} GB` : null}
        pct={cpuRam ? Math.min(100, (cpuRam.ram_used_mb / cpuRam.ram_total_mb) * 100) : null}
      />
      <MeterRow
        icon={<IcoGpu />}
        label={gpu?.name || "GPU"}
        value={gpu ? `${(gpu.used_mb / 1024).toFixed(1)} / ${(gpu.total_mb / 1024).toFixed(1)} GB` : null}
        pct={gpu ? Math.min(100, (gpu.used_mb / gpu.total_mb) * 100) : null}
      />
    </div>
  );
}
