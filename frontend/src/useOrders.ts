import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import type { Order, OrderStats } from "./types";
import { ACTIVE } from "./orderStatus";

/** Order list from the REST API, kept current with the order updates from the WebSocket. */
export function useOrders(orderUpdates: Record<number, Order>, orderTick: number, query: string, refreshKey = 0) {
  const [loaded, setLoaded] = useState<Record<number, Order>>({});
  const [since, setSince] = useState<Record<number, Order>>({}); // updates seen before this load

  useEffect(() => {
    let stop = false;
    api.get<Order[]>(`/api/orders?${query}`).then((list) => {
      if (stop) return;
      setLoaded(Object.fromEntries(list.map((o) => [o.id, o])));
      setSince(orderUpdates);
    }).catch(() => undefined);
    return () => {
      stop = true;
    };
    // orderUpdates is read only at load time on purpose
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, refreshKey]);

  return useMemo(() => {
    const all = { ...loaded };
    for (const o of Object.values(orderUpdates)) {
      if (since[o.id] === o) continue; // already in the loaded list
      all[o.id] = o;
    }
    return Object.values(all).sort((a, b) => b.id - a.id);
  }, [loaded, orderUpdates, since, orderTick]);
}

export function useActiveOrders(orderUpdates: Record<number, Order>, orderTick: number) {
  const all = useOrders(orderUpdates, orderTick, "active=true&limit=200");
  return useMemo(() => all.filter((o) => ACTIVE.includes(o.status)), [all]);
}

/** Order counters, refreshed when orders change, at most once a second. */
export function useOrderStats(orderTick: number) {
  const [stats, setStats] = useState<OrderStats | null>(null);
  const last = useRef(0);
  const pending = useRef<number | undefined>(undefined);
  useEffect(() => {
    const load = () => {
      last.current = Date.now();
      pending.current = undefined;
      api.get<OrderStats>("/api/orders/stats").then(setStats).catch(() => undefined);
    };
    const wait = 1000 - (Date.now() - last.current);
    if (wait <= 0) load();
    else if (pending.current === undefined) pending.current = window.setTimeout(load, wait);
  }, [orderTick]);
  useEffect(() => () => window.clearTimeout(pending.current), []);
  return stats;
}
