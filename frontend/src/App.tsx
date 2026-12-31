import { useCallback, useEffect, useState } from "react";
import { Dashboard } from "./Dashboard";
import { SetupPage } from "./setup/SetupPage";
import { OrdersPage } from "./OrdersPage";
import { AuditPage } from "./AuditPage";
import { LoginPage } from "./LoginPage";
import { useLiveFleet } from "./useLiveFleet";
import { api } from "./api";
import { can, currentUser, logout, onAuthChange, refresh, type User } from "./auth";
import type { Layout } from "./types";

const LINK_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting" } as const;
type Page = "live" | "orders" | "setup" | "audit";

function pageFromHash(): Page {
  if (location.hash.startsWith("#/setup")) return "setup";
  if (location.hash.startsWith("#/orders")) return "orders";
  if (location.hash.startsWith("#/audit")) return "audit";
  return "live";
}

function orderFromHash(): number | null {
  const m = location.hash.match(/^#\/orders\/(\d+)/);
  return m ? Number(m[1]) : null;
}

/** Login gate, then the screens: live map (#/), orders, setup and audit log (admin only). */
export default function App() {
  const [user, setUser] = useState<User | null>(currentUser);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    const off = onAuthChange(setUser);
    // a reload keeps you logged in: the refresh cookie gets a new access token
    refresh().finally(() => setChecked(true));
    return off;
  }, []);

  if (!checked) return <main className="login"><p className="muted">Loading…</p></main>;
  if (!user) return <LoginPage />;
  return <Shell user={user} />;
}

function Shell({ user }: { user: User }) {
  const live = useLiveFleet();
  const [page, setPage] = useState<Page>(pageFromHash);
  const [orderId, setOrderId] = useState<number | null>(orderFromHash);
  const [layout, setLayout] = useState<Layout | null>(null);
  const onLayout = useCallback((l: Layout | null) => setLayout(l), []);
  const admin = can("admin", user);

  // header shows the published layout on every screen (the live map also reports it via onLayout)
  useEffect(() => {
    api.get<Layout>("/api/layout").then(setLayout).catch(() => undefined);
  }, [live.layoutVersion]);

  useEffect(() => {
    const onHash = () => {
      setPage(pageFromHash());
      setOrderId(orderFromHash());
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const shown: Page = (page === "setup" || page === "audit") && !admin ? "live" : page;

  return (
    <div className={`app page-${shown}`}>
      <header className="topbar">
        <div className="brand">
          <img src="/robot.svg" alt="" width={28} height={28} />
          <div>
            <h1>Fleet Control</h1>
            <p>{layout ? `${layout.name} · layout v${layout.version}` : "Warehouse AMR fleet"}</p>
          </div>
        </div>
        <nav className="tabs" aria-label="Screens">
          <a href="#/" className={shown === "live" ? "active" : ""}>Live map</a>
          <a href="#/orders" className={shown === "orders" ? "active" : ""}>Orders</a>
          {admin && <a href="#/setup" className={shown === "setup" ? "active" : ""}>Setup</a>}
          {admin && <a href="#/audit" className={shown === "audit" ? "active" : ""}>Audit</a>}
        </nav>
        <span className={`link ${live.link}`}>
          <span className="link-dot" /> {LINK_TEXT[live.link]}
        </span>
        <span className="user">
          <span className={`role ${user.role}`}>{user.role}</span> {user.username}
          <button className="link-btn" onClick={() => void logout()}>Log out</button>
        </span>
      </header>
      {shown === "live" && (
        <Dashboard robots={live.robots} alertTick={live.alertTick} layoutVersion={live.layoutVersion} onLayout={onLayout}
          orderUpdates={live.orderUpdates} orderTick={live.orderTick} />
      )}
      {shown === "orders" && (
        <OrdersPage orderUpdates={live.orderUpdates} orderTick={live.orderTick} selectedId={orderId}
          canEdit={can("operator", user)} />
      )}
      {shown === "setup" && <SetupPage setupTick={live.setupTick} />}
      {shown === "audit" && <AuditPage tick={live.setupTick + live.alertTick} />}
    </div>
  );
}
