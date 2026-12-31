/**
 * Login state for the whole app.
 *
 * The access token (15 min) lives only in this module's memory: not in localStorage, where any
 * injected script could read it, and gone when the tab closes. The refresh token is an HttpOnly
 * cookie the browser sends only to /api/auth; JavaScript never sees it. On page load we ask
 * /api/auth/refresh for a new access token, so a reload doesn't log you out.
 */
export type Role = "viewer" | "operator" | "admin";
export interface User {
  username: string;
  role: Role;
}
interface Session {
  token: string;
  user: User;
  expiresAt: number; // ms
}

const RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2 };
const CLIENT_HEADER = { "X-Fleet-Client": "dashboard" }; // refresh/logout need it (a cross-site form can't add it)

let session: Session | null = null;
let refreshing: Promise<Session | null> | null = null;
let timer: number | undefined;
const listeners = new Set<(u: User | null) => void>();

export function currentUser(): User | null {
  return session?.user ?? null;
}

export function can(role: Role, user: User | null = currentUser()): boolean {
  return !!user && RANK[user.role] >= RANK[role];
}

export function onAuthChange(fn: (u: User | null) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function set(next: Session | null) {
  const changed = (session?.user.username ?? null) !== (next?.user.username ?? null) || session?.user.role !== next?.user.role;
  session = next;
  window.clearTimeout(timer);
  if (next) {
    // renew one minute before it runs out, so requests never meet an expired token
    timer = window.setTimeout(() => void refresh(), Math.max(5_000, next.expiresAt - Date.now() - 60_000));
  }
  if (changed) listeners.forEach((fn) => fn(next?.user ?? null));
}

function fromResponse(data: { access_token: string; expires_in: number; user: User }): Session {
  return { token: data.access_token, user: data.user, expiresAt: Date.now() + data.expires_in * 1000 };
}

export async function login(username: string, password: string): Promise<void> {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 429) throw new Error("Too many wrong passwords. Try again in a few minutes.");
    throw new Error(typeof data.detail === "string" ? data.detail : "Login failed");
  }
  set(fromResponse(data));
}

/** New access token from the refresh cookie. One request at a time, shared by all callers. */
export function refresh(): Promise<Session | null> {
  if (!refreshing) {
    refreshing = fetch("/api/auth/refresh", { method: "POST", headers: CLIENT_HEADER })
      .then(async (res) => {
        const next = res.ok ? fromResponse(await res.json()) : null;
        set(next);
        return next;
      })
      .catch(() => session) // network trouble: keep what we have, try again later
      .finally(() => {
        refreshing = null;
      });
  }
  return refreshing;
}

export async function logout(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST", headers: CLIENT_HEADER }).catch(() => undefined);
  set(null);
}

/** A valid access token, refreshed first if it is about to run out. */
export async function accessToken(): Promise<string | null> {
  if (session && session.expiresAt - Date.now() > 30_000) return session.token;
  return (await refresh())?.token ?? null;
}

/** fetch() with the access token. On 401 it refreshes once and tries again. */
export async function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  const withToken = async (token: string | null) => {
    const headers = new Headers(init.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(url, { ...init, headers });
  };
  let res = await withToken(await accessToken());
  if (res.status === 401) {
    const next = await refresh();
    if (next) res = await withToken(next.token);
  }
  return res;
}
