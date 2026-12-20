import type { components } from "./schema";

export type S = components["schemas"];

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail: unknown,
  ) {
    super(message);
  }
}

function csrf(): string {
  const m = document.cookie.match(/(?:^|;\s*)ia_csrf=([^;]+)/);
  return m?.[1] ? decodeURIComponent(m[1]) : "";
}

function messageOf(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (typeof d === "object" && d && "msg" in d ? String(d.msg) : String(d)))
      .join("; ");
  }
  if (detail && typeof detail === "object") {
    const o = detail as Record<string, unknown>;
    if (typeof o.message === "string") {
      const reasons = Array.isArray(o.reasons) ? `: ${o.reasons.join("; ")}` : "";
      return o.message + reasons;
    }
    if (Array.isArray(o.errors)) {
      return o.errors
        .map((e) => (e && typeof e === "object" && "message" in e ? String(e.message) : ""))
        .filter(Boolean)
        .join("; ");
    }
  }
  return fallback;
}

export let onUnauthorized: () => void = () => undefined;
export function setOnUnauthorized(fn: () => void): void {
  onUnauthorized = fn;
}

export async function api<T>(
  path: string,
  init: { method?: string; body?: unknown; query?: Record<string, unknown> } = {},
): Promise<T> {
  const method = init.method ?? "GET";
  const qs = init.query
    ? "?" +
      new URLSearchParams(
        Object.entries(init.query)
          .filter(([, v]) => v !== undefined && v !== null && v !== "")
          .map(([k, v]) => [k, String(v)]),
      ).toString()
    : "";
  const headers: Record<string, string> = {};
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = csrf();
  const res = await fetch(path + qs, {
    method,
    headers,
    credentials: "same-origin",
    body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
  });
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  const data: unknown = text ? JSON.parse(text) : undefined;
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/api/auth/login")) onUnauthorized();
    const detail = (data as { detail?: unknown } | undefined)?.detail;
    throw new ApiError(res.status, messageOf(detail, res.statusText), detail);
  }
  return data as T;
}
