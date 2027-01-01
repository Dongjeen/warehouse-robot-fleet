import { useEffect, useRef, useState } from "react";
import { accessToken, refresh } from "./auth";
import type { FleetState, LinkState, LiveMessage, Order, RobotState } from "./types";

/** Keeps a live map of robot states from the backend WebSocket, reconnecting on drops.
 * The first message on the socket is the access token (a WebSocket can't carry an
 * Authorization header, and a token in the URL would end up in proxy logs). The server closes
 * with 4401 when the token runs out; we refresh it and connect again. */
export function useLiveFleet() {
  const [robots, setRobots] = useState<Record<string, RobotState>>({});
  const [link, setLink] = useState<LinkState>("connecting");
  const [alertTick, setAlertTick] = useState(0);
  // bumps whenever a layout is published or a robot answers a config: setup screens refetch
  const [setupTick, setSetupTick] = useState(0);
  const [layoutVersion, setLayoutVersion] = useState<number | null>(null);
  // latest version of every order the WebSocket told us about (screens merge it into their lists)
  const [orderUpdates, setOrderUpdates] = useState<Record<number, Order>>({});
  const [orderTick, setOrderTick] = useState(0);
  // fleet pause and every robot's pause / maintenance flags
  const [fleet, setFleet] = useState<FleetState | null>(null);
  const [opsTick, setOpsTick] = useState(0); // bumps when a pause / maintenance flag changes
  const retry = useRef(0);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: number | undefined;
    let closed = false;

    const connect = async () => {
      const token = await accessToken();
      if (closed) return;
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws/live`);
      ws.onopen = () => {
        ws?.send(JSON.stringify({ type: "auth", token }));
      };
      ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data) as LiveMessage;
        if (msg.type === "snapshot") {
          retry.current = 0;
          setLink("live");
          setRobots(Object.fromEntries(msg.robots.map((r) => [r.robot_id, r])));
          if (msg.fleet) setFleet(msg.fleet);
          setAlertTick((t) => t + 1);
        } else if (msg.type === "robot_state") {
          setRobots((prev) => ({ ...prev, [msg.robot.robot_id]: msg.robot }));
        } else if (msg.type === "alert") {
          setAlertTick((t) => t + 1); // alert and event lists refetch
        } else if (msg.type === "event") {
          setAlertTick((t) => t + 1);
        } else if (msg.type === "fleet_control") {
          setFleet(msg.fleet);
          setOpsTick((t) => t + 1);
        } else if (msg.type === "layout_published") {
          setLayoutVersion(msg.version);
          setSetupTick((t) => t + 1);
        } else if (msg.type === "config_ack" || msg.type === "robots_changed") {
          setSetupTick((t) => t + 1);
        } else if (msg.type === "order_update") {
          setOrderUpdates((prev) => ({ ...prev, [msg.order.id]: msg.order }));
          setOrderTick((t) => t + 1);
        } else if (msg.type === "robot_removed") {
          setRobots((prev) => {
            const next = { ...prev };
            delete next[msg.robot_id];
            return next;
          });
          setSetupTick((t) => t + 1);
        }
      };
      ws.onclose = (ev) => {
        if (closed) return;
        setLink("reconnecting");
        if (ev.code === 4401) void refresh(); // token ran out: get a new one before reconnecting
        const delay = Math.min(10_000, 500 * 2 ** retry.current++);
        timer = window.setTimeout(() => void connect(), delay);
      };
    };

    void connect();
    return () => {
      closed = true;
      window.clearTimeout(timer);
      ws?.close();
    };
  }, []);

  return { robots, link, alertTick, setupTick, layoutVersion, orderUpdates, orderTick, fleet, setFleet, opsTick };
}
