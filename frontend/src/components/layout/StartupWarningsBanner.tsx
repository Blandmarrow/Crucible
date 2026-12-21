import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, X } from "lucide-react";
import { settingsApi, type StartupWarning } from "../../api/settings";

function warningKey(w: StartupWarning): string {
  return `${w.code}:${w.message}`;
}

/** Surfacing non-fatal startup refusals (such as a skipped dataset relocation after
 *  moving the install folder) so the user sees the exact dataset and path instead of
 *  mysterious 403 tiles. Renders nothing when the server booted cleanly. */
export default function StartupWarningsBanner() {
  const [dismissed, setDismissed] = useState<Set<string>>(() => new Set());
  const { data } = useQuery({
    queryKey: ["app-health"],
    queryFn: settingsApi.getHealth,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const visible = (data?.startup_warnings ?? []).filter((w) => !dismissed.has(warningKey(w)));
  if (visible.length === 0) return null;

  return (
    <div
      role="alert"
      data-testid="startup-warnings-banner"
      style={{
        display: "flex",
        flexDirection: "column",
        gap: 6,
        padding: "8px 16px",
        background: "var(--warn-bg)",
        borderBottom: "1px solid var(--warn)",
        color: "var(--fg)",
        fontSize: 12.5,
      }}
    >
      {visible.map((w) => {
        const key = warningKey(w);
        return (
          <div
            key={key}
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: 10,
            }}
          >
            <AlertTriangle
              size={15}
              style={{ color: "var(--warn)", flexShrink: 0, marginTop: 2 }}
              aria-hidden="true"
            />
            <div style={{ flex: 1, minWidth: 0, lineHeight: 1.45 }}>
              <div style={{ fontWeight: 600, color: "var(--warn)" }}>{w.title}</div>
              <div style={{ wordBreak: "break-word" }}>{w.message}</div>
              {w.hint && (
                <div style={{ color: "var(--fg-mute)", marginTop: 2 }}>{w.hint}</div>
              )}
            </div>
            <button
              type="button"
              className="icon-btn"
              aria-label="Dismiss warning"
              title="Dismiss for this session"
              onClick={() =>
                setDismissed((prev) => {
                  const next = new Set(prev);
                  next.add(key);
                  return next;
                })
              }
              style={{ flexShrink: 0 }}
            >
              <X size={14} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
