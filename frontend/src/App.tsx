import { useCallback, useEffect, useState } from "react";
import { Dashboard } from "./Dashboard";
import { SetupPage } from "./setup/SetupPage";
import { OrdersPage } from "./OrdersPage";
import { AuditPage } from "./AuditPage";
import { RobotPage } from "./RobotPage";
import { LinesPage } from "./lines/LinesPage";
import { LoginPage } from "./LoginPage";
import { useLiveFleet } from "./useLiveFleet";
import { api } from "./api";
import { can, currentUser, logout, onAuthChange, refresh, type User } from "./auth";
import type { Layout } from "./types";

const LINK_TEXT = { connecting: "Connecting", live: "Live", reconnecting: "Reconnecting" } as const;
type Page = "live" | "orders" | "setup" | "audit" | "robot" | "lines";

function pageFromHash(): Page {
  if (location.hash.startsWith("#/setup")) return "setup";
  if (location.hash.startsWith("#/robots/")) return "robot";
  if (location.hash.startsWith("#/orders")) return "orders";
  if (location.hash.startsWith("#/audit")) return "audit";
  if (location.hash.startsWith("#/lines")) return "lines";
  return "live";
}

function robotFromHash(): string | null {
  const m = location.hash.match(/^#\/robots\/([A-Za-z0-9_-]{1,32})/);
  return m ? m[1] : null;
}

function lineFromHash(): string | null {
  const m = location.hash.match(/^#\/lines\/(PKG-[A-Za-z0-9_-]{1,28})/);
  return m ? m[1] : null;
}

function orderFromHash(): number | null {
  const m = location.hash.match(/^#\/orders\/(\d+)/);
  return m ? Number(m[1]) : null;
}

/** Login gate, then the screens: live map (#/), orders, packaging lines, setup and audit log (admin only). */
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
  const [robotId, setRobotId] = useState<string | null>(robotFromHash);
  const [lineId, setLineId] = useState<string | null>(lineFromHash);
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
      setRobotId(robotFromHash());
      setLineId(lineFromHash());
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const shown: Page = ((page === "setup" || page === "audit") && !admin) || (page === "robot" && !robotId) ? "live" : page;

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
          <a href="#/" className={shown === "live" || shown === "robot" ? "active" : ""}>Live map</a>
          <a href="#/orders" className={shown === "orders" ? "active" : ""}>Orders</a>
          <a href="#/lines" className={shown === "lines" ? "active" : ""}>Lines</a>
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
          orderUpdates={live.orderUpdates} orderTick={live.orderTick} fleet={live.fleet} onFleet={live.setFleet}
          canOperate={can("operator", user)} />
      )}
      {shown === "robot" && robotId && (
        <RobotPage robotId={robotId} live={live.robots[robotId]} alertTick={live.alertTick} opsTick={live.opsTick}
          canOperate={can("operator", user)} />
      )}
      {shown === "orders" && (
        <OrdersPage orderUpdates={live.orderUpdates} orderTick={live.orderTick} selectedId={orderId}
          canEdit={can("operator", user)} />
      )}
      {shown === "lines" && (
        <LinesPage selected={lineId} alertTick={live.alertTick} canOperate={can("operator", user)} isAdmin={admin} />
      )}
      {shown === "setup" && <SetupPage setupTick={live.setupTick} />}
      {shown === "audit" && <AuditPage tick={live.setupTick + live.alertTick} />}
    </div>
  );
}
