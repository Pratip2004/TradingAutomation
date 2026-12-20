import dayjs from "dayjs";
import timezone from "dayjs/plugin/timezone";
import utc from "dayjs/plugin/utc";

dayjs.extend(utc);
dayjs.extend(timezone);

export const IST = "Asia/Kolkata";

type Num = string | number | null | undefined;

export function toNumber(v: Num): number | null {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

const inr = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const inr0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const plain = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

/** ₹1,23,456.78 (Indian grouping). `signed` prefixes + for positive values. */
export function formatINR(v: Num, opts: { signed?: boolean; decimals?: boolean } = {}): string {
  const n = toNumber(v);
  if (n === null) return "—";
  const body = (opts.decimals === false ? inr0 : inr).format(Math.abs(n));
  const sign = n < 0 ? "-" : opts.signed && n > 0 ? "+" : "";
  return `${sign}₹${body}`;
}

export function formatNumber(v: Num): string {
  const n = toNumber(v);
  return n === null ? "—" : plain.format(n);
}

export function formatPrice(v: Num): string {
  const n = toNumber(v);
  return n === null ? "—" : inr.format(n);
}

export function pnlColor(v: Num): string | undefined {
  const n = toNumber(v);
  if (n === null || n === 0) return undefined;
  return n > 0 ? "#16A34A" : "#DC2626";
}

export function formatTime(v: string | null | undefined): string {
  return v ? dayjs(v).tz(IST).format("HH:mm:ss") : "—";
}

export function formatDateTime(v: string | null | undefined): string {
  return v ? dayjs(v).tz(IST).format("DD MMM YYYY, HH:mm") : "—";
}

export function formatDate(v: string | null | undefined): string {
  return v ? dayjs(v).tz(IST).format("DD MMM YYYY") : "—";
}

export function todayIST(): string {
  return dayjs().tz(IST).format("YYYY-MM-DD");
}
