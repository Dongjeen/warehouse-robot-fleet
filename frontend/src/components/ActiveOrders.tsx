import type { Order } from "../types";
import { ORDER_COLOR, ORDER_LABEL, since } from "../orderStatus";

interface Props {
  orders: Order[];
  colors: Record<string, string>;
}

/** Compact list of the orders that are not finished, oldest first. */
export function ActiveOrders({ orders, colors }: Props) {
  if (orders.length === 0) return <p className="muted">No open orders. The fake WMS sends one now and then, or make some on the Orders screen.</p>;
  const list = [...orders].sort((a, b) => b.priority - a.priority || a.id - b.id).slice(0, 8);
  return (
    <ul className="order-list">
      {list.map((o) => (
        <li key={o.id}>
          <a href={`#/orders/${o.id}`} className="order-row">
            <span className="mono">{o.location_code}</span>
            <span className="order-pill" style={{ color: ORDER_COLOR[o.status], borderColor: ORDER_COLOR[o.status] }}>
              {ORDER_LABEL[o.status]}
            </span>
            <span className="order-robot" style={{ color: o.robot_id ? colors[o.robot_id] : undefined }}>
              {o.robot_id && o.task ? o.robot_id : o.priority >= 9 ? "urgent" : "waiting"}
            </span>
            <span className="muted small">{since(o.created_at)}</span>
          </a>
        </li>
      ))}
      {orders.length > list.length && <li className="muted small">+ {orders.length - list.length} more</li>}
    </ul>
  );
}
