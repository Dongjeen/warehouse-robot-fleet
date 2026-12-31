import { useCallback, useEffect, useState } from "react";
import { Dashboard } from "./Dashboard";
import { SetupPage } from "./setup/SetupPage";
import { OrdersPage } from "./OrdersPage";
import { useLiveFleet } from "./useLiveFleet";
import type { Layout } from "./types";

const LINK_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting" } as const;
type Page = "live" | "orders" | "setup";

function pageFromHash(): Page {
  if (location.hash.startsWith("#/setup")) return "setup";
  if (location.hash.startsWith("#/orders")) return "orders";
  return "live";
}

function orderFromHash(): number | null {
  const m = location.hash.match(/^#\/orders\/(\d+)/);
  return m ? Number(m[1]) : null;
}

/** Two screens: the live map (#/) and the commissioning screen (#/setup). */
export default function App() {
  const live = useLiveFleet();
  const [page, setPage] = useState<Page>(pageFromHash);
  const [orderId, setOrderId] = useState<number | null>(orderFromHash);
  const [layout, setLayout] = useState<Layout | null>(null);
  const onLayout = useCallback((l: Layout | null) => setLayout(l), []);

  // header shows the published layout on every screen (the live map also reports it via onLayout)
  useEffect(() => {
    fetch("/api/layout").then((r) => (r.ok ? r.json() : null)).then(setLayout).catch(() => undefined);
  }, [live.layoutVersion]);

  useEffect(() => {
    const onHash = () => {
      setPage(pageFromHash());
      setOrderId(orderFromHash());
    };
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
          <a href="#/orders" className={page === "orders" ? "active" : ""}>Orders</a>
          <a href="#/setup" className={page === "setup" ? "active" : ""}>Setup</a>
        </nav>
        <span className={`link ${live.link}`}>
          <span className="link-dot" /> {LINK_TEXT[live.link]}
        </span>
      </header>
      {page === "live" && (
        <Dashboard robots={live.robots} alertTick={live.alertTick} layoutVersion={live.layoutVersion} onLayout={onLayout}
          orderUpdates={live.orderUpdates} orderTick={live.orderTick} />
      )}
      {page === "orders" && <OrdersPage orderUpdates={live.orderUpdates} orderTick={live.orderTick} selectedId={orderId} />}
      {page === "setup" && <SetupPage setupTick={live.setupTick} />}
    </div>
  );
}
