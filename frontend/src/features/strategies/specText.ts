/** Human-readable descriptions of a strategy spec (engine StrategySpec v1 + IndAlgo extensions). */

export type Level = { unit: "pct" | "rupees" | "points"; value: number } | null | undefined;
export type Operand = {
  ind: string;
  params?: Record<string, unknown>;
  field?: string | null;
  tf?: string | null;
  shift?: number;
  mul?: number;
  add?: number;
};
export type Rule = { left: Operand; op: string; right: Operand };
export type Group = { all?: Condition[]; any?: Condition[]; min?: number | null };
export type Condition = Rule | Group;
export type LegSpec = {
  id: string;
  action: "buy" | "sell";
  instrument: "CE" | "PE" | "FUT";
  strike?: { by: string; value: number };
  expiry?: { by: string; n: number; skip_expiry_day?: boolean; min_days?: number };
  lots?: number;
  exits?: { target?: Level; stop?: Level; on_stop?: string } | null;
  trail?: { activate: Level; trail: Level } | null;
  reentry?: { mode: string; max: number } | null;
};

export const isRule = (c: Condition): c is Rule => "op" in c;

export function levelText(l: Level): string {
  if (!l) return "—";
  if (l.unit === "pct") return `${l.value}%`;
  if (l.unit === "rupees") return `₹${l.value.toLocaleString("en-IN")}`;
  return `${l.value} pts`;
}

export function operandText(o: Operand): string {
  if (o.ind === "value") return String(o.params?.value ?? 0);
  const params = Object.entries(o.params ?? {})
    .filter(([k]) => k !== "value")
    .map(([, v]) => String(v))
    .join(",");
  let s = o.ind.toUpperCase() + (params ? `(${params})` : "");
  if (o.field) s += `.${o.field}`;
  if (o.tf) s += ` [${o.tf}]`;
  if (o.shift) s += ` ${o.shift} bar${o.shift > 1 ? "s" : ""} ago`;
  if (o.mul !== undefined && o.mul !== 1) s += ` × ${o.mul}`;
  if (o.add) s += ` ${o.add > 0 ? "+" : "−"} ${Math.abs(o.add)}`;
  return s;
}

const OPS: Record<string, string> = {
  ">": ">",
  "<": "<",
  ">=": "≥",
  "<=": "≤",
  "==": "=",
  "!=": "≠",
  crosses_above: "crosses above",
  crosses_below: "crosses below",
};

export function conditionText(c: Condition | null | undefined): string {
  if (!c) return "—";
  if (isRule(c)) return `${operandText(c.left)} ${OPS[c.op] ?? c.op} ${operandText(c.right)}`;
  const items = c.all ?? c.any ?? [];
  const joiner = c.all ? " AND " : c.min ? ` (≥${c.min} of) ` : " OR ";
  return items.map((x) => (isRule(x) ? conditionText(x) : `(${conditionText(x)})`)).join(joiner);
}

export function strikeText(s: LegSpec["strike"]): string {
  if (!s) return "ATM";
  switch (s.by) {
    case "atm_offset":
      return s.value === 0 ? "ATM" : `ATM${s.value > 0 ? "+" : ""}${s.value}`;
    case "points":
      return `ATM ${s.value >= 0 ? "+" : ""}${s.value} pts`;
    case "pct_otm":
      return `${s.value}% OTM`;
    case "premium":
      return `premium ≈ ₹${s.value}`;
    case "delta":
      return `Δ ≈ ${s.value}`;
    default:
      return `${s.by} ${s.value}`;
  }
}

export function expiryText(e: LegSpec["expiry"]): string {
  if (!e) return "weekly #1";
  return `${e.by} #${e.n}${e.skip_expiry_day ? ", skip expiry day" : ""}`;
}

export function legText(l: LegSpec): string {
  const what = l.instrument === "FUT" ? "FUT" : `${strikeText(l.strike)} ${l.instrument}`;
  const extras: string[] = [];
  if (l.exits?.stop) extras.push(`SL ${levelText(l.exits.stop)}`);
  if (l.exits?.target) extras.push(`TGT ${levelText(l.exits.target)}`);
  if (l.trail) extras.push(`trail ${levelText(l.trail.activate)}/${levelText(l.trail.trail)}`);
  if (l.reentry) extras.push(`re-entry ${l.reentry.mode.replace("_", " ")} ×${l.reentry.max}`);
  return `${l.action.toUpperCase()} ${l.lots ?? 1}× ${what} (${expiryText(l.expiry)})${extras.length ? " — " + extras.join(", ") : ""}`;
}

type AnySpec = Record<string, unknown>;

/** Sections of label → lines for a review screen. */
export function describe(spec: AnySpec): { title: string; lines: string[] }[] {
  const sched = (spec.schedule ?? {}) as Record<string, unknown>;
  const entry = (sched.entry ?? {}) as Record<string, unknown>;
  const pos = (spec.position ?? {}) as { legs?: LegSpec[]; bullish?: LegSpec[]; bearish?: LegSpec[]; bearish_mirror?: boolean };
  const exits = (spec.exits ?? {}) as Record<string, unknown>;
  const combined = (exits.combined ?? {}) as { target?: Level; stop?: Level; trailing?: { activate: Level; trail: Level } | null };
  const exec = (spec.execution ?? {}) as Record<string, unknown>;
  const sizing = (spec.sizing ?? {}) as Record<string, unknown>;
  const risk = (spec.risk ?? {}) as Record<string, unknown>;
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  const basics = [
    `${spec.underlying} on ${spec.exchange ?? "NSE"} · ${spec.timeframe} candles · ATM from ${spec.price_source ?? "spot"}`,
    `${spec.lots ?? 1} strategy lot(s)`,
  ];
  const schedule: string[] = [];
  if (entry.type === "time") {
    const times = (entry.times as string[] | undefined)?.length ? (entry.times as string[]) : [entry.time ?? "09:20"];
    schedule.push(`Enter at ${times.join(", ")}`);
  } else {
    if (entry.signal) schedule.push(`Enter when ${conditionText(entry.signal as Condition)}`);
    if (entry.bullish) schedule.push(`Bullish when ${conditionText(entry.bullish as Condition)}`);
    if (entry.bearish) schedule.push(`Bearish when ${conditionText(entry.bearish as Condition)}`);
    const win = [entry.window_start && `from ${entry.window_start}`, entry.last_entry && `last entry ${entry.last_entry}`].filter(Boolean);
    if (win.length) schedule.push(`Window: ${win.join(", ")}`);
  }
  if (entry.filter) schedule.push(`Only if ${conditionText(entry.filter as Condition)}`);
  const wd = sched.weekdays as number[] | null | undefined;
  if (wd?.length) schedule.push(`Days: ${wd.map((d) => days[d]).join(", ")}`);
  const dte = sched.dte as number[] | null | undefined;
  if (dte?.length) schedule.push(`DTE: ${dte.join(", ")}`);
  schedule.push(`Max ${sched.max_trades_per_day ?? 1} trade(s)/day${sched.reentry_after_stop ? `, re-enter after stop ×${sched.reentry_after_stop}` : ""}`);

  const legs: string[] = [];
  if (pos.legs?.length) legs.push(...pos.legs.map(legText));
  if (pos.bullish?.length) legs.push(...pos.bullish.map((l) => `Bullish: ${legText(l)}`));
  if (pos.bearish?.length) legs.push(...pos.bearish.map((l) => `Bearish: ${legText(l)}`));
  else if (pos.bearish_mirror) legs.push("Bearish: mirror of the bullish legs");

  const ex: string[] = [];
  if (combined.stop) ex.push(`Combined stop ${levelText(combined.stop)}`);
  if (combined.target) ex.push(`Combined target ${levelText(combined.target)}`);
  if (combined.trailing) ex.push(`Trail: after ${levelText(combined.trailing.activate)}, by ${levelText(combined.trailing.trail)}`);
  const perLeg = exits.per_leg as { stop?: Level; target?: Level } | null | undefined;
  if (perLeg?.stop || perLeg?.target) ex.push(`Every leg: SL ${levelText(perLeg.stop)}, TGT ${levelText(perLeg.target)}`);
  if (exits.exit_signal) ex.push(`Exit when ${conditionText(exits.exit_signal as Condition)}`);
  if (exits.exit_on_opposite_signal) ex.push("Exit (and reverse) on the opposite signal");
  ex.push(`Square off at ${exits.square_off ?? "15:10"} · evaluated ${((exits.evaluation as { mode?: string }) ?? {}).mode ?? "intrabar"}`);
  if (risk.max_loss_per_day) ex.push(`Strategy max loss/day ₹${Number(risk.max_loss_per_day).toLocaleString("en-IN")}`);

  const execution = [
    `Entry ${exec.entry_order ?? "MARKET"}, exit ${exec.exit_order ?? "MARKET"} · ${exec.product ?? "INTRADAY"}`,
    `Exits by ${exec.exit_execution ?? "engine"}${exec.hedge_first === false ? "" : " · hedges first"}`,
    `Sizing: ${sizing.mode ?? "fixed_lots"}${sizing.risk_pct ? ` ${sizing.risk_pct}% risk` : ""}${sizing.capital_pct ? ` ${sizing.capital_pct}% of capital` : ""}`,
  ];

  return [
    { title: "Basics", lines: basics },
    { title: "Schedule & entry", lines: schedule },
    { title: "Position", lines: legs.length ? legs : ["No legs"] },
    { title: "Exits & risk", lines: ex },
    { title: "Execution", lines: execution },
  ];
}
