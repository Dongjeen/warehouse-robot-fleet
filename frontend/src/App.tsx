import { useCallback, useEffect, useState } from "react";
import { Dashboard } from "./Dashboard";
import { SetupPage } from "./setup/SetupPage";
import { useLiveFleet } from "./useLiveFleet";
import type { Layout } from "./types";

const LINK_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting" } as const;
type Page = "live" | "setup";

function pageFromHash(): Page {
  return location.hash.startsWith("#/setup") ? "setup" : "live";
}

/** Two screens: the live map (#/) and the commissioning screen (#/setup). */
export default function App() {
  const live = useLiveFleet();
  const [page, setPage] = useState<Page>(pageFromHash);
  const [layout, setLayout] = useState<Layout | null>(null);
  const onLayout = useCallback((l: Layout | null) => setLayout(l), []);

  useEffect(() => {
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  return (
    <div className={`app page-${page}`}>
      <header className="topbar">
        <div className="brand">
          <img src="/robot.svg" alt="" width={28} height={28} />
          <div>
            <h1>Fleet Control</h1>
            <p>{layout ? `${layout.name} · layout v${layout.version}` : "Warehouse AMR fleet"}</p>
          </div>
        </div>
        <nav className="tabs" aria-label="Screens">
          <a href="#/" className={page === "live" ? "active" : ""}>Live map</a>
          <a href="#/setup" className={page === "setup" ? "active" : ""}>Setup</a>
        </nav>
        <span className={`link ${live.link}`}>
          <span className="link-dot" /> {LINK_TEXT[live.link]}
        </span>
      </header>
      {page === "live" ? (
        <Dashboard robots={live.robots} alertTick={live.alertTick} layoutVersion={live.layoutVersion} onLayout={onLayout} />
      ) : (
        <SetupPage setupTick={live.setupTick} />
      )}
    </div>
  );
}
