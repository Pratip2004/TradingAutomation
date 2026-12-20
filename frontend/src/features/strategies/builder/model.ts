/** Pure helpers for the strategy builder: the spec JSON is the single source of truth. */

import type { Condition, Group, LegSpec, Operand, Rule } from "../specText";

export type Spec = Record<string, unknown>;
export type Path = (string | number)[];

/** Immutable set; `undefined` deletes an object key. Missing containers are created. */
export function setIn<T>(obj: T, path: Path, value: unknown): T {
  if (path.length === 0) return value as T;
  const [head, ...rest] = path as [string | number, ...Path];
  const base: unknown = obj ?? (typeof head === "number" ? [] : {});
  if (Array.isArray(base)) {
    const copy = [...base];
    copy[head as number] = setIn(copy[head as number], rest, value);
    return copy as T;
  }
  const rec = { ...(base as Record<string, unknown>) };
  const next = setIn(rec[head], rest, value);
  if (next === undefined) delete rec[head];
  else rec[head] = next;
  return rec as T;
}

export function getIn(obj: unknown, path: Path): unknown {
  let cur: unknown = obj;
  for (const k of path) {
    if (cur === null || cur === undefined) return undefined;
    cur = (cur as Record<string | number, unknown>)[k];
  }
  return cur;
}

// ---------------------------------------------------------------- steps

export const STEPS = [
  "Basics",
  "Schedule",
  "Entry conditions",
  "Instruments",
  "Exits & risk",
  "Execution",
  "Review",
] as const;

const CONDITION_KEYS = new Set(["signal", "bullish", "bearish", "filter", "type"]);

/** Which wizard step owns a validation path like "schedule.entry.bullish.left.ind". */
export function stepForPath(path: string): number | null {
  if (!path) return null;
  const p = path.split(".");
  switch (p[0]) {
    case "name":
    case "description":
    case "underlying":
    case "exchange":
    case "price_source":
    case "timeframe":
    case "lots":
    case "lot_size":
    case "tags":
      return 0;
    case "schedule":
      return p[1] === "entry" && p[2] && CONDITION_KEYS.has(p[2]) && p[2] !== "type" ? 2 : 1;
    case "position":
      return 3;
    case "exits":
      return p[1] === "square_off" ? 1 : 4;
    case "risk":
    case "sizing":
      return 4;
    case "execution":
    case "costs":
    case "holding":
      return 5;
    default:
      return null;
  }
}

// ---------------------------------------------------------------- defaults

export const blankSpec = (): Spec => ({
  name: "Untitled strategy",
  underlying: "NIFTY",
  exchange: "NSE",
  price_source: "spot",
  timeframe: "5m",
  lots: 1,
  tags: [],
  schedule: { entry: { type: "time", time: "09:20" }, max_trades_per_day: 1 },
  position: { legs: [{ id: "CE", action: "sell", instrument: "CE" }] },
  exits: { combined: { stop: { unit: "pct", value: 30 } }, square_off: "15:10" },
});

export function nextLegId(legs: LegSpec[], base: string): string {
  const ids = new Set(legs.map((l) => l.id));
  if (!ids.has(base)) return base;
  for (let i = 2; ; i++) if (!ids.has(`${base}${i}`)) return `${base}${i}`;
}

export function newLeg(legs: LegSpec[], instrument: LegSpec["instrument"] = "CE"): LegSpec {
  const leg: LegSpec = { id: nextLegId(legs, instrument), action: "sell", instrument, lots: 1 };
  if (instrument === "FUT") {
    leg.action = "buy";
    leg.expiry = { by: "monthly", n: 0 };
  } else {
    leg.strike = { by: "atm_offset", value: 0 };
    leg.expiry = { by: "weekly", n: 0 };
  }
  return leg;
}

export const newRule = (): Rule => ({
  left: { ind: "ema", params: { period: 9 } },
  op: "crosses_above",
  right: { ind: "ema", params: { period: 21 } },
});

export const isGroup = (c: Condition): c is Group => !("op" in c);

/** Children of a group, whichever of all/any holds them. */
export const children = (g: Group): Condition[] => g.all ?? g.any ?? [];

export function withChildren(g: Group, items: Condition[]): Group {
  const kind = g.any ? "any" : "all";
  const out: Group = { ...g, [kind]: items };
  if (out.min && out.min > items.length) out.min = items.length || null;
  return out;
}

export function switchKind(g: Group, kind: "all" | "any"): Group {
  const items = children(g);
  const out: Group = { ...g };
  delete out.all;
  delete out.any;
  out[kind] = items;
  if (kind === "all") out.min = null;
  return out;
}

/** A fresh operand: params stay empty so the catalog defaults apply (shown as placeholders). */
export const operandFor = (ind: string): Operand =>
  ind === "value" ? { ind, params: { value: 0 } } : { ind };

/** "09:20" sanity for time inputs. */
export const isHHMM = (s: string) => /^([01]\d|2[0-3]):[0-5]\d$/.test(s);

// ---------------------------------------------------------------- option chain → builder

export type ChainLeg = {
  action: "buy" | "sell";
  instrument: "CE" | "PE";
  offset: number; // strikes from ATM
  expiry: "weekly" | "monthly";
  n: number;
};

export const encodeChainLeg = (l: ChainLeg) => [l.action, l.instrument, l.offset, l.expiry, l.n].join(",");

export function decodeChainLeg(s: string): ChainLeg | null {
  const [action, instrument, offset, expiry, n] = s.split(",");
  if ((action !== "buy" && action !== "sell") || (instrument !== "CE" && instrument !== "PE")) return null;
  if (expiry !== "weekly" && expiry !== "monthly") return null;
  const o = Number(offset);
  const k = Number(n);
  if (!Number.isInteger(o) || !Number.isInteger(k) || k < 0 || k > 3) return null;
  return { action, instrument, offset: o, expiry, n: k };
}

/** `/strategies/new?underlying=NIFTY&exchange=NSE&leg=sell,CE,2,weekly,0&leg=…` → a starting spec. */
export function specFromChain(params: URLSearchParams): Spec | null {
  const legs = params.getAll("leg").map(decodeChainLeg).filter((l): l is ChainLeg => l !== null);
  const underlying = params.get("underlying");
  if (!underlying || !legs.length) return null;
  const exchange = params.get("exchange") ?? "NSE";
  const out: LegSpec[] = [];
  for (const l of legs) {
    const leg = newLeg(out, l.instrument);
    leg.action = l.action;
    leg.strike = { by: "atm_offset", value: l.offset };
    leg.expiry = { by: l.expiry, n: l.n };
    out.push(leg);
  }
  return {
    ...blankSpec(),
    name: `${underlying.toUpperCase()} ${out.length}-leg options`,
    underlying: underlying.toUpperCase(),
    exchange,
    price_source: exchange === "MCX" ? "futures" : "spot",
    position: { legs: out },
  };
}
