import {
  CodeOutlined,
  DeleteOutlined,
  MoreOutlined,
  PlusOutlined,
  SettingOutlined,
} from "@ant-design/icons";
import { useQuery } from "@tanstack/react-query";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Drawer,
  Dropdown,
  Empty,
  Form,
  Input,
  InputNumber,
  Popover,
  Radio,
  Segmented,
  Select,
  Skeleton,
  Space,
  Steps,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";

import type { S } from "@/api/client";
import {
  useCatalog,
  useSaveStrategy,
  useStrategy,
  useStrategyVersion,
  useTemplates,
  useUnderlyings,
  validateSpec,
} from "@/api/hooks";
import { Mono } from "@/components/shared/Mono";
import { PageTitle } from "@/components/shared/PageTitle";
import { SectionCard } from "@/components/shared/SectionCard";
import { BacktestButton } from "@/features/backtest/BacktestButton";

import { DeployButton } from "../DeployButton";
import { describe, type Condition, type Group, type LegSpec, type Level, type Operand, type Rule } from "../specText";
import {
  blankSpec,
  children,
  getIn,
  isGroup,
  newLeg,
  newRule,
  operandFor,
  setIn,
  specFromChain,
  STEPS,
  stepForPath,
  switchKind,
  withChildren,
  type Path,
  type Spec,
} from "./model";

const { Text } = Typography;

// ---------------------------------------------------------------- types & constants

type T_Indicator = S["IndicatorOut"];
type T_Validation = S["Validation"];
type T_Builder = { spec: Spec; set: (path: Path, value: unknown) => void; catalog: T_Indicator[] };

const TIMEFRAMES = ["1m", "3m", "5m", "10m", "15m", "30m", "60m", "1d", "1w"];
const TF_OPTIONS = TIMEFRAMES.map((t) => ({ value: t, label: t }));
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];
const OPS = [
  { value: ">", label: ">" },
  { value: "<", label: "<" },
  { value: ">=", label: "≥" },
  { value: "<=", label: "≤" },
  { value: "==", label: "=" },
  { value: "!=", label: "≠" },
  { value: "crosses_above", label: "crosses above" },
  { value: "crosses_below", label: "crosses below" },
];
const STRIKE_BY = [
  { value: "atm_offset", label: "ATM ± strikes" },
  { value: "points", label: "ATM ± points" },
  { value: "pct_otm", label: "% OTM" },
  { value: "premium", label: "Closest premium" },
  { value: "delta", label: "Closest delta" },
];
const STRIKE_STEP: Record<string, number> = { atm_offset: 1, points: 50, pct_otm: 0.5, premium: 5, delta: 0.05 };
const SOURCES = ["open", "high", "low", "close", "hl2", "hlc3", "ohlc4"].map((s) => ({ value: s, label: s }));
const UNITS = [
  { value: "pct", label: "%" },
  { value: "rupees", label: "₹" },
  { value: "points", label: "pts" },
];
const MONO = { fontFamily: "'JetBrains Mono', ui-monospace, monospace", fontSize: 12, color: "#3F3F46" };

// ---------------------------------------------------------------- context

const BuilderCtx = createContext<T_Builder | null>(null);

function useB(): T_Builder {
  const b = useContext(BuilderCtx);
  if (!b) throw new Error("builder context missing");
  return b;
}

function useField<T>(path: Path): [T, (v: T | undefined) => void] {
  const { spec, set } = useB();
  return [getIn(spec, path) as T, (v) => set(path, v)];
}

// ---------------------------------------------------------------- small inputs

function LevelInput({ value, onChange, placeholder }: { value: Level; onChange: (l: Level) => void; placeholder?: string }) {
  const unit = value?.unit ?? "pct";
  return (
    <Space.Compact className="w-full">
      <InputNumber
        className="!w-full"
        min={0}
        placeholder={placeholder ?? "off"}
        value={value?.value ?? null}
        onChange={(v) => onChange(v ? { unit, value: Number(v) } : null)}
      />
      <Select
        className="!w-[68px]"
        value={unit}
        options={UNITS}
        onChange={(u) => onChange(value ? { ...value, unit: u } : null)}
      />
    </Space.Compact>
  );
}

function TimeInput({ value, onChange, placeholder }: { value?: string; onChange: (v: string) => void; placeholder?: string }) {
  return <Input className="!w-[96px]" style={MONO} placeholder={placeholder ?? "HH:MM"} value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
}

function Hint({ children: c }: { children: ReactNode }) {
  return (
    <Text type="secondary" className="text-xs block">
      {c}
    </Text>
  );
}

// ---------------------------------------------------------------- conditions

function OperandEditor({ value, onChange }: { value: Operand; onChange: (o: Operand) => void }) {
  const { catalog } = useB();
  const d = catalog.find((c) => c.name === value.ind);
  const options = useMemo(() => {
    const cats = new Map<string, { value: string; label: ReactNode }[]>();
    for (const c of catalog) {
      const label = c.runtime_supported ? c.name : `${c.name} (not in paper/live yet)`;
      cats.set(c.category, [...(cats.get(c.category) ?? []), { value: c.name, label }]);
    }
    return [...cats].map(([label, opts]) => ({ label, options: opts }));
  }, [catalog]);
  const params = value.params ?? {};
  const setParam = (k: string, v: unknown) => {
    const next = setIn(params, [k], v === null || v === "" ? undefined : v);
    onChange({ ...value, params: next });
  };
  const advanced = Boolean(value.tf || value.shift || (value.mul !== undefined && value.mul !== 1) || value.add);

  return (
    <div className="flex items-center gap-1 flex-wrap">
      <Select
        size="small"
        showSearch
        popupMatchSelectWidth={260}
        className="!min-w-[120px]"
        value={value.ind}
        options={options}
        onChange={(ind: string) => onChange(operandFor(ind))}
        title={d?.description}
      />
      {value.ind === "value" ? (
        <InputNumber size="small" className="!w-[96px]" value={Number(params.value ?? 0)} onChange={(v) => setParam("value", v ?? 0)} />
      ) : (
        Object.entries(d?.params ?? {}).map(([k, def]) =>
          k === "source" ? (
            <Tooltip key={k} title={k}>
              <Select
                size="small"
                className="!w-[84px]"
                allowClear
                placeholder={String(def)}
                value={(params[k] as string | undefined) ?? undefined}
                options={SOURCES}
                onChange={(v) => setParam(k, v)}
              />
            </Tooltip>
          ) : typeof def === "number" ? (
            <Tooltip key={k} title={k}>
              <InputNumber
                size="small"
                className="!w-[72px]"
                placeholder={`${k} ${def}`}
                value={(params[k] as number | undefined) ?? null}
                onChange={(v) => setParam(k, v)}
              />
            </Tooltip>
          ) : (
            <Tooltip key={k} title={k}>
              <Input size="small" className="!w-[84px]" placeholder={String(def)} value={String(params[k] ?? "")} onChange={(e) => setParam(k, e.target.value)} />
            </Tooltip>
          ),
        )
      )}
      {d && d.fields.length > 0 && (
        <Select
          size="small"
          className="!w-[96px]"
          allowClear
          placeholder={d.fields[0]}
          value={value.field ?? undefined}
          options={d.fields.map((f) => ({ value: f, label: f }))}
          onChange={(f) => onChange({ ...value, field: f ?? null })}
        />
      )}
      {value.ind !== "value" && (
        <Popover
          trigger="click"
          title="Timeframe, offset and scaling"
          content={
            <div className="grid grid-cols-2 gap-2 w-[260px]">
              <div>
                <Hint>Timeframe</Hint>
                <Select size="small" className="!w-full" allowClear placeholder="strategy's" value={value.tf ?? undefined} options={TF_OPTIONS} onChange={(tf) => onChange({ ...value, tf: tf ?? null })} />
              </div>
              <div>
                <Hint>Bars ago</Hint>
                <InputNumber size="small" className="!w-full" min={0} max={500} value={value.shift ?? 0} onChange={(v) => onChange({ ...value, shift: v ?? 0 })} />
              </div>
              <div>
                <Hint>× multiplier</Hint>
                <InputNumber size="small" className="!w-full" value={value.mul ?? 1} onChange={(v) => onChange({ ...value, mul: v ?? 1 })} />
              </div>
              <div>
                <Hint>+ add</Hint>
                <InputNumber size="small" className="!w-full" value={value.add ?? 0} onChange={(v) => onChange({ ...value, add: v ?? 0 })} />
              </div>
            </div>
          }
        >
          <Button size="small" type={advanced ? "primary" : "text"} ghost={advanced} icon={<SettingOutlined />} aria-label="operand options" />
        </Popover>
      )}
    </div>
  );
}

function RuleRow({ value, onChange, onRemove }: { value: Rule; onChange: (r: Rule) => void; onRemove: () => void }) {
  return (
    <div className="flex items-center gap-2 flex-wrap bg-zinc-50 border border-zinc-200 rounded-lg px-2 py-1.5">
      <OperandEditor value={value.left} onChange={(left) => onChange({ ...value, left })} />
      <Select size="small" className="!w-[130px]" value={value.op} options={OPS} onChange={(op) => onChange({ ...value, op })} />
      <OperandEditor value={value.right} onChange={(right) => onChange({ ...value, right })} />
      <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={onRemove} aria-label="remove condition" />
    </div>
  );
}

function GroupEditor({ value, onChange, onRemove, depth }: { value: Group; onChange: (g: Group) => void; onRemove: () => void; depth: number }) {
  const items = children(value);
  const kind = value.any ? "any" : "all";
  const setItem = (i: number, c: Condition | null) =>
    c === null
      ? items.length === 1
        ? onRemove()
        : onChange(withChildren(value, items.filter((_, j) => j !== i)))
      : onChange(withChildren(value, items.map((x, j) => (j === i ? c : x))));
  return (
    <div className={`space-y-2 ${depth ? "border-l-2 border-blue-200 pl-3" : ""}`}>
      <div className="flex items-center gap-2">
        <Segmented
          size="small"
          value={kind}
          options={[
            { value: "all", label: "ALL of (AND)" },
            { value: "any", label: "ANY of (OR)" },
          ]}
          onChange={(k) => onChange(switchKind(value, k as "all" | "any"))}
        />
        {kind === "any" && (
          <Space size={4}>
            <Text type="secondary" className="text-xs">
              at least
            </Text>
            <InputNumber size="small" className="!w-[60px]" min={1} max={items.length} placeholder="1" value={value.min ?? null} onChange={(m) => onChange({ ...value, min: m ?? null })} />
          </Space>
        )}
        {depth > 0 && <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={onRemove} aria-label="remove group" />}
      </div>
      {items.map((c, i) =>
        isGroup(c) ? (
          <GroupEditor key={i} value={c} depth={depth + 1} onChange={(g) => setItem(i, g)} onRemove={() => setItem(i, null)} />
        ) : (
          <RuleRow key={i} value={c} onChange={(r) => setItem(i, r)} onRemove={() => setItem(i, null)} />
        ),
      )}
      <Space size={4}>
        <Button size="small" icon={<PlusOutlined />} onClick={() => onChange(withChildren(value, [...items, newRule()]))}>
          Condition
        </Button>
        <Button size="small" icon={<PlusOutlined />} onClick={() => onChange(withChildren(value, [...items, { any: [newRule()] }]))}>
          Group
        </Button>
      </Space>
    </div>
  );
}

function ConditionEditor({ value, onChange }: { value: Condition; onChange: (c: Condition | null) => void }) {
  if (isGroup(value)) return <GroupEditor value={value} depth={0} onChange={onChange} onRemove={() => onChange(null)} />;
  return (
    <div className="space-y-2">
      <RuleRow value={value} onChange={onChange} onRemove={() => onChange(null)} />
      <Space size={4}>
        <Button size="small" icon={<PlusOutlined />} onClick={() => onChange({ all: [value, newRule()] })}>
          AND
        </Button>
        <Button size="small" icon={<PlusOutlined />} onClick={() => onChange({ any: [value, newRule()] })}>
          OR
        </Button>
      </Space>
    </div>
  );
}

/** A labelled, optional condition stored at `path` (null/absent = not used). */
function ConditionField({ path, label, help, optional = true }: { path: Path; label: string; help?: string; optional?: boolean }) {
  const [c, setC] = useField<Condition | null | undefined>(path);
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <Text className="text-[13px] font-medium block">{label}</Text>
          {help && <Hint>{help}</Hint>}
        </div>
        {c && optional && (
          <Button size="small" type="link" danger onClick={() => setC(null)}>
            Remove
          </Button>
        )}
      </div>
      {c ? (
        <ConditionEditor value={c} onChange={(v) => setC(v)} />
      ) : (
        <Button size="small" type="dashed" icon={<PlusOutlined />} onClick={() => setC(newRule())}>
          Add condition
        </Button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- legs

function LegMore({ leg, onChange }: { leg: LegSpec; onChange: (l: LegSpec) => void }) {
  const trail = leg.trail;
  const re = leg.reentry;
  const active = Boolean(trail || re || leg.expiry?.skip_expiry_day || leg.expiry?.min_days);
  return (
    <Popover
      trigger="click"
      placement="left"
      title={`Leg ${leg.id}: more`}
      content={
        <div className="space-y-3 w-[300px]">
          <div>
            <div className="flex items-center justify-between">
              <Text className="text-xs font-medium">Trailing stop (IndAlgo)</Text>
              <Switch size="small" checked={Boolean(trail)} onChange={(on) => onChange({ ...leg, trail: on ? { activate: { unit: "pct", value: 20 }, trail: { unit: "pct", value: 10 } } : null })} />
            </div>
            {trail && (
              <div className="grid grid-cols-2 gap-2 mt-1">
                <div>
                  <Hint>Activate at profit</Hint>
                  <LevelInput value={trail.activate} onChange={(l) => l && onChange({ ...leg, trail: { ...trail, activate: l } })} />
                </div>
                <div>
                  <Hint>Trail by</Hint>
                  <LevelInput value={trail.trail} onChange={(l) => l && onChange({ ...leg, trail: { ...trail, trail: l } })} />
                </div>
              </div>
            )}
          </div>
          <div>
            <div className="flex items-center justify-between">
              <Text className="text-xs font-medium">Re-entry after stop (IndAlgo)</Text>
              <Switch size="small" checked={Boolean(re)} onChange={(on) => onChange({ ...leg, reentry: on ? { mode: "same_strike", max: 1 } : null })} />
            </div>
            {re && (
              <div className="grid grid-cols-2 gap-2 mt-1">
                <Select
                  size="small"
                  value={re.mode}
                  options={[
                    { value: "same_strike", label: "Same strike" },
                    { value: "new_strike", label: "New strike" },
                  ]}
                  onChange={(mode) => onChange({ ...leg, reentry: { ...re, mode } })}
                />
                <InputNumber size="small" min={1} max={10} addonBefore="max" value={re.max} onChange={(max) => onChange({ ...leg, reentry: { ...re, max: max ?? 1 } })} />
              </div>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2">
            <Checkbox
              checked={Boolean(leg.expiry?.skip_expiry_day)}
              onChange={(e) => onChange(setIn(leg, ["expiry", "skip_expiry_day"], e.target.checked))}
            >
              <Text className="text-xs">Skip expiry day</Text>
            </Checkbox>
            <InputNumber
              size="small"
              min={0}
              max={40}
              addonBefore="min days"
              value={leg.expiry?.min_days ?? 0}
              onChange={(v) => onChange(setIn(leg, ["expiry", "min_days"], v ?? 0))}
            />
          </div>
        </div>
      }
    >
      <Button size="small" type={active ? "primary" : "text"} ghost={active} icon={<MoreOutlined />} aria-label={`leg ${leg.id} options`} />
    </Popover>
  );
}

function LegsTable({ path, title }: { path: Path; title?: string }) {
  const [legs = [], setLegs] = useField<LegSpec[] | null | undefined>(path);
  const list = legs ?? [];
  const put = (i: number, l: LegSpec) => setLegs(list.map((x, j) => (j === i ? l : x)));
  const exits = (l: LegSpec) => l.exits ?? { target: null, stop: null };
  const setExit = (i: number, l: LegSpec, k: "stop" | "target", v: Level) => {
    const e = { ...exits(l), [k]: v };
    put(i, { ...l, exits: e.stop || e.target ? e : null });
  };

  return (
    <div className="space-y-2">
      {title && <Text className="text-[13px] font-medium block">{title}</Text>}
      <Table<LegSpec>
        size="small"
        rowKey={(l) => String(list.indexOf(l))}
        pagination={false}
        dataSource={list}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No legs yet" /> }}
        scroll={{ x: 1100 }}
        columns={[
          {
            title: "ID",
            width: 96,
            render: (_, l, i) => <Input size="small" style={MONO} value={l.id} maxLength={20} onChange={(e) => put(i, { ...l, id: e.target.value })} />,
          },
          {
            title: "Side",
            width: 88,
            render: (_, l, i) => (
              <Select
                size="small"
                className="!w-full"
                value={l.action}
                options={[
                  { value: "buy", label: <Text style={{ color: "#16A34A" }}>BUY</Text> },
                  { value: "sell", label: <Text style={{ color: "#DC2626" }}>SELL</Text> },
                ]}
                onChange={(action) => put(i, { ...l, action })}
              />
            ),
          },
          {
            title: "Type",
            width: 80,
            render: (_, l, i) => (
              <Select
                size="small"
                className="!w-full"
                value={l.instrument}
                options={["CE", "PE", "FUT"].map((v) => ({ value: v, label: v }))}
                onChange={(instrument: LegSpec["instrument"]) =>
                  put(i, instrument === "FUT" ? { ...l, instrument, strike: undefined } : { ...l, instrument })
                }
              />
            ),
          },
          {
            title: "Strike",
            width: 230,
            render: (_, l, i) =>
              l.instrument === "FUT" ? (
                <Text type="secondary">—</Text>
              ) : (
                <Space.Compact className="w-full">
                  <Select
                    size="small"
                    className="!w-[140px]"
                    value={l.strike?.by ?? "atm_offset"}
                    options={STRIKE_BY}
                    onChange={(by) => put(i, { ...l, strike: { by, value: by === "delta" ? 0.3 : by === "premium" ? 50 : 0 } })}
                  />
                  <InputNumber
                    size="small"
                    className="!w-[90px]"
                    step={STRIKE_STEP[l.strike?.by ?? "atm_offset"]}
                    value={l.strike?.value ?? 0}
                    onChange={(v) => put(i, { ...l, strike: { by: l.strike?.by ?? "atm_offset", value: v ?? 0 } })}
                  />
                </Space.Compact>
              ),
          },
          {
            title: "Expiry",
            width: 190,
            render: (_, l, i) => (
              <Space.Compact className="w-full">
                <Select
                  size="small"
                  className="!w-[100px]"
                  value={l.expiry?.by ?? "weekly"}
                  options={[
                    { value: "weekly", label: "Weekly" },
                    { value: "monthly", label: "Monthly" },
                  ]}
                  onChange={(by) => put(i, setIn(l, ["expiry", "by"], by))}
                />
                <Select
                  size="small"
                  className="!w-[90px]"
                  value={l.expiry?.n ?? 0}
                  options={[0, 1, 2, 3].map((n) => ({ value: n, label: ["Current", "Next", "+2", "+3"][n] }))}
                  onChange={(n) => put(i, setIn(l, ["expiry", "n"], n))}
                />
              </Space.Compact>
            ),
          },
          {
            title: "Lots",
            width: 70,
            render: (_, l, i) => (
              <InputNumber size="small" className="!w-full" min={1} max={100} aria-label={`leg ${l.id} lots`} value={l.lots ?? 1} onChange={(v) => put(i, { ...l, lots: v ?? 1 })} />
            ),
          },
          { title: "Stop loss", width: 150, render: (_, l, i) => <LevelInput value={exits(l).stop} onChange={(v) => setExit(i, l, "stop", v)} /> },
          { title: "Target", width: 150, render: (_, l, i) => <LevelInput value={exits(l).target} onChange={(v) => setExit(i, l, "target", v)} /> },
          {
            title: "",
            width: 72,
            fixed: "right",
            render: (_, l, i) => (
              <Space size={0}>
                <LegMore leg={l} onChange={(x) => put(i, x)} />
                <Button size="small" type="text" danger icon={<DeleteOutlined />} aria-label={`remove leg ${l.id}`} onClick={() => setLegs(list.filter((_, j) => j !== i))} />
              </Space>
            ),
          },
        ]}
      />
      <Dropdown
        menu={{
          items: (["CE", "PE", "FUT"] as const).map((k) => ({ key: k, label: k === "FUT" ? "Futures leg" : `${k} option leg` })),
          onClick: ({ key }) => setLegs([...list, newLeg(list, key as LegSpec["instrument"])]),
        }}
      >
        <Button size="small" type="dashed" icon={<PlusOutlined />}>
          Add leg
        </Button>
      </Dropdown>
    </div>
  );
}

// ---------------------------------------------------------------- steps

function BasicsStep() {
  const { spec, set } = useB();
  const underlyings = useUnderlyings();
  const exchange = String(spec.exchange ?? "NSE");
  const options = (underlyings.data ?? []).map((u) => ({ value: `${u.symbol}|${u.exchange}`, label: `${u.symbol} · ${u.exchange}` }));
  const current = `${String(spec.underlying)}|${exchange}`;
  if (!options.some((o) => o.value === current)) options.unshift({ value: current, label: `${String(spec.underlying)} · ${exchange}` });
  const pickUnderlying = (v: string) => {
    const [symbol, ex] = v.split("|") as [string, string];
    let next = setIn(spec, ["underlying"], symbol);
    next = setIn(next, ["exchange"], ex);
    if (ex === "MCX") next = setIn(next, ["price_source"], "futures");
    set([], next);
  };
  return (
    <Form layout="vertical" requiredMark={false}>
      <div className="grid grid-cols-2 gap-x-4">
        <Form.Item label="Name">
          <Input value={String(spec.name ?? "")} maxLength={120} onChange={(e) => set(["name"], e.target.value)} />
        </Form.Item>
        <Form.Item label="Tags">
          <Select mode="tags" value={(spec.tags as string[] | undefined) ?? []} onChange={(t) => set(["tags"], t)} placeholder="intraday, selling…" />
        </Form.Item>
      </div>
      <Form.Item label="Description">
        <Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} value={String(spec.description ?? "")} onChange={(e) => set(["description"], e.target.value)} />
      </Form.Item>
      <div className="grid grid-cols-3 gap-x-4">
        <Form.Item label="Underlying" extra="Any root with live derivatives in today's instruments master.">
          <Select showSearch loading={underlyings.isLoading} value={current} options={options} onChange={pickUnderlying} />
        </Form.Item>
        <Form.Item label="Exchange">
          <Select
            value={exchange}
            options={["NSE", "BSE", "MCX"].map((e) => ({ value: e, label: e }))}
            onChange={(e) => {
              const next = setIn(spec, ["exchange"], e);
              set([], e === "MCX" ? setIn(next, ["price_source"], "futures") : next);
            }}
          />
        </Form.Item>
        <Form.Item label="ATM reference" extra={exchange === "MCX" ? "MCX has no spot: futures only." : undefined}>
          <Select
            disabled={exchange === "MCX"}
            value={String(spec.price_source ?? "spot")}
            options={[
              { value: "spot", label: "Spot / index" },
              { value: "futures", label: "Futures" },
            ]}
            onChange={(v) => set(["price_source"], v)}
          />
        </Form.Item>
        <Form.Item label="Timeframe" extra="Bar size for signals.">
          <Select value={String(spec.timeframe ?? "5m")} options={TF_OPTIONS} onChange={(v) => set(["timeframe"], v)} />
        </Form.Item>
        <Form.Item label="Strategy lots" extra="Multiplies every leg's lots.">
          <InputNumber className="!w-full" min={1} max={100} value={Number(spec.lots ?? 1)} onChange={(v) => set(["lots"], v ?? 1)} />
        </Form.Item>
        <Form.Item label="Lot size" extra="Empty = from the instruments master (recommended).">
          <InputNumber className="!w-full" min={1} value={(spec.lot_size as number | null | undefined) ?? null} placeholder="auto" onChange={(v) => set(["lot_size"], v ?? null)} />
        </Form.Item>
      </div>
    </Form>
  );
}

function ScheduleStep() {
  const { spec, set } = useB();
  const [entry] = useField<Record<string, unknown>>(["schedule", "entry"]);
  const type = String(entry?.type ?? "time");
  const times = ((entry?.times as string[] | null | undefined)?.length ? (entry?.times as string[]) : [String(entry?.time ?? "09:20")]);
  const weekdays = getIn(spec, ["schedule", "weekdays"]) as number[] | null | undefined;
  const dte = getIn(spec, ["schedule", "dte"]) as number[] | null | undefined;
  const setTimes = (ts: string[]) => {
    const clean = ts.map((t) => t.trim()).filter(Boolean);
    let next = setIn(spec, ["schedule", "entry", "time"], clean[0] ?? "09:20");
    next = setIn(next, ["schedule", "entry", "times"], clean.length > 1 ? clean : null);
    set([], next);
  };
  const setType = (t: string) => {
    let next = setIn(spec, ["schedule", "entry", "type"], t);
    if (t === "signal" && !getIn(spec, ["schedule", "entry", "signal"]) && !getIn(spec, ["schedule", "entry", "bullish"])) {
      next = setIn(next, ["schedule", "entry", "signal"], newRule());
    }
    set([], next);
  };
  return (
    <Form layout="vertical" requiredMark={false}>
      <div className="grid grid-cols-2 gap-x-4">
        <Form.Item label="Trading days" extra="None ticked = every trading day.">
          <Checkbox.Group
            value={weekdays ?? []}
            options={DAYS.map((d, i) => ({ value: i, label: d }))}
            onChange={(v) => set(["schedule", "weekdays"], v.length ? [...v].sort() : null)}
          />
        </Form.Item>
        <Form.Item label="Only on days-to-expiry" extra="e.g. 0 = expiry day. Empty = any DTE.">
          <Select
            mode="tags"
            value={(dte ?? []).map(String)}
            onChange={(v: string[]) => {
              const nums = v.map(Number).filter((n) => Number.isInteger(n) && n >= 0);
              set(["schedule", "dte"], nums.length ? nums : null);
            }}
          />
        </Form.Item>
      </div>
      <Form.Item label="Entry trigger">
        <Radio.Group
          value={type}
          onChange={(e) => setType(e.target.value as string)}
          options={[
            { value: "time", label: "At a fixed time" },
            { value: "signal", label: "On an indicator signal" },
          ]}
        />
      </Form.Item>
      {type === "time" ? (
        <Form.Item label="Entry time(s)" extra="IST, HH:MM. Several times = one entry attempt at each.">
          <Select mode="tags" style={MONO} value={times} onChange={setTimes} />
        </Form.Item>
      ) : (
        <div className="grid grid-cols-3 gap-x-4">
          <Form.Item label="Window opens">
            <TimeInput value={entry?.window_start as string | undefined} onChange={(v) => set(["schedule", "entry", "window_start"], v)} />
          </Form.Item>
          <Form.Item label="Last entry">
            <TimeInput value={entry?.last_entry as string | undefined} onChange={(v) => set(["schedule", "entry", "last_entry"], v)} />
          </Form.Item>
        </div>
      )}
      <div className="grid grid-cols-3 gap-x-4">
        <Form.Item label="Max trades per day">
          <InputNumber className="!w-full" min={1} max={50} value={Number(getIn(spec, ["schedule", "max_trades_per_day"]) ?? 1)} onChange={(v) => set(["schedule", "max_trades_per_day"], v ?? 1)} />
        </Form.Item>
        <Form.Item label="Re-enter after a stop" extra="Whole-strategy re-entries per day.">
          <InputNumber className="!w-full" min={0} max={10} value={Number(getIn(spec, ["schedule", "reentry_after_stop"]) ?? 0)} onChange={(v) => set(["schedule", "reentry_after_stop"], v ?? 0)} />
        </Form.Item>
        <Form.Item label="Square off at" extra="Clamped to the exchange cut-off by the runtime." className="mb-0">
          <TimeInput value={getIn(spec, ["exits", "square_off"]) as string | undefined} onChange={(v) => set(["exits", "square_off"], v)} />
        </Form.Item>
      </div>
      <Form.Item label="Holding" className="mb-0">
        <Tag>Intraday</Tag>
        <Hint>Swing/positional holding arrives in a later phase.</Hint>
      </Form.Item>
    </Form>
  );
}

function EntryStep() {
  const { spec, set } = useB();
  const entry = (getIn(spec, ["schedule", "entry"]) ?? {}) as Record<string, unknown>;
  if (entry.type !== "signal") {
    return (
      <div className="space-y-4">
        <Alert type="info" showIcon message="Time entry" description="This strategy enters at a fixed time. You can still gate the entry with an optional filter." />
        <ConditionField path={["schedule", "entry", "filter"]} label="Only enter if (filter)" help="Evaluated on the last closed bar at entry time." />
      </div>
    );
  }
  const directional = Boolean(entry.bullish || entry.bearish);
  const setStyle = (dir: boolean) => {
    const e = { ...entry };
    if (dir) {
      e.bullish = e.signal ?? newRule();
      e.bearish = null;
      e.signal = null;
    } else {
      e.signal = e.bullish ?? newRule();
      e.bullish = null;
      e.bearish = null;
    }
    set(["schedule", "entry"], e);
  };
  return (
    <div className="space-y-5">
      <Radio.Group
        value={directional ? "dir" : "single"}
        onChange={(e) => setStyle(e.target.value === "dir")}
        options={[
          { value: "single", label: "One signal (fixed legs)" },
          { value: "dir", label: "Bullish / bearish (directional legs)" },
        ]}
      />
      {directional ? (
        <>
          <ConditionField path={["schedule", "entry", "bullish"]} label="Bullish entry when" />
          <ConditionField path={["schedule", "entry", "bearish"]} label="Bearish entry when" help="Leave empty for long-only." />
          <Hint>Directional signals take the bullish/bearish legs on the Instruments step.</Hint>
        </>
      ) : (
        <ConditionField path={["schedule", "entry", "signal"]} label="Enter when" optional={false} />
      )}
      <ConditionField path={["schedule", "entry", "filter"]} label="Filter (optional)" help="An extra gate that must also be true." />
    </div>
  );
}

function InstrumentsStep() {
  const { spec, set } = useB();
  const pos = (getIn(spec, ["position"]) ?? {}) as { legs?: LegSpec[] | null; bullish?: LegSpec[] | null; bearish?: LegSpec[] | null; bearish_mirror?: boolean };
  const directional = pos.legs == null && (pos.bullish != null || pos.bearish != null);
  const setMode = (dir: boolean) =>
    set(["position"], dir ? { legs: null, bullish: pos.legs ?? [], bearish: null, bearish_mirror: true } : { legs: pos.bullish ?? pos.legs ?? [], bullish: null, bearish: null, bearish_mirror: false });
  return (
    <div className="space-y-5">
      <Radio.Group
        value={directional ? "dir" : "fixed"}
        onChange={(e) => setMode(e.target.value === "dir")}
        options={[
          { value: "fixed", label: "Fixed legs" },
          { value: "dir", label: "Directional (bullish / bearish legs)" },
        ]}
      />
      {directional ? (
        <>
          <LegsTable path={["position", "bullish"]} title="Bullish legs" />
          <div className="flex items-center gap-2">
            <Switch checked={Boolean(pos.bearish_mirror)} onChange={(on) => set(["position", "bearish_mirror"], on)} />
            <Text className="text-[13px]">Bearish = mirror of the bullish legs (BUY↔SELL, CE↔PE)</Text>
          </div>
          {!pos.bearish_mirror && <LegsTable path={["position", "bearish"]} title="Bearish legs" />}
        </>
      ) : (
        <LegsTable path={["position", "legs"]} />
      )}
      <Hint>Buy (hedge) legs are always placed before sell legs. Lot size and freeze quantity come from the instruments master.</Hint>
    </div>
  );
}

function ExitsStep() {
  const { spec, set } = useB();
  const x = (getIn(spec, ["exits"]) ?? {}) as Record<string, unknown>;
  const combined = (x.combined ?? {}) as { target?: Level; stop?: Level; trailing?: { activate: Level; trail: Level } | null };
  const perLeg = x.per_leg as { target?: Level; stop?: Level; on_stop?: string } | null | undefined;
  const us = x.underlying_stop as Record<string, unknown> | null | undefined;
  const entry = (getIn(spec, ["schedule", "entry"]) ?? {}) as Record<string, unknown>;
  const directional = Boolean(entry.bullish || entry.bearish);
  const sizing = (getIn(spec, ["sizing"]) ?? {}) as { mode?: string; risk_pct?: number | null; capital_pct?: number | null };
  const evaluation = (x.evaluation ?? {}) as { mode?: string; every?: string };
  const hasDte = Object.keys((x.dte_overrides as object | undefined) ?? {}).length > 0;

  return (
    <div className="space-y-5">
      <SectionCard title="Combined (MTM) exits" description="On the whole position's P&L. % is of the entry premium/value.">
        <div className="grid grid-cols-3 gap-4">
          <div>
            <Hint>Stop loss</Hint>
            <LevelInput value={combined.stop} onChange={(v) => set(["exits", "combined", "stop"], v)} />
          </div>
          <div>
            <Hint>Target</Hint>
            <LevelInput value={combined.target} onChange={(v) => set(["exits", "combined", "target"], v)} />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <Hint>Trailing</Hint>
              <Switch size="small" checked={Boolean(combined.trailing)} onChange={(on) => set(["exits", "combined", "trailing"], on ? { activate: { unit: "pct", value: 20 }, trail: { unit: "pct", value: 10 } } : null)} />
            </div>
            {combined.trailing && (
              <div className="grid grid-cols-2 gap-1 mt-1">
                <LevelInput value={combined.trailing.activate} onChange={(v) => v && set(["exits", "combined", "trailing", "activate"], v)} />
                <LevelInput value={combined.trailing.trail} onChange={(v) => v && set(["exits", "combined", "trailing", "trail"], v)} />
              </div>
            )}
          </div>
        </div>
        {hasDte && <Hint>This spec has per-DTE overrides; they're kept as-is (edit them in JSON).</Hint>}
      </SectionCard>

      <SectionCard
        title="Every-leg exits"
        description="One SL/target applied to each leg. Leg-specific values on the Instruments step override it."
        extra={<Switch checked={Boolean(perLeg)} onChange={(on) => set(["exits", "per_leg"], on ? { stop: { unit: "pct", value: 25 }, target: null, on_stop: "keep_others" } : null)} />}
      >
        {perLeg ? (
          <div className="grid grid-cols-3 gap-4">
            <div>
              <Hint>Stop loss</Hint>
              <LevelInput value={perLeg.stop} onChange={(v) => set(["exits", "per_leg", "stop"], v)} />
            </div>
            <div>
              <Hint>Target</Hint>
              <LevelInput value={perLeg.target} onChange={(v) => set(["exits", "per_leg", "target"], v)} />
            </div>
            <div>
              <Hint>When a leg stops out</Hint>
              <Select
                className="!w-full"
                value={perLeg.on_stop ?? "keep_others"}
                options={[
                  { value: "keep_others", label: "Keep other legs" },
                  { value: "exit_all", label: "Exit all legs" },
                  { value: "others_to_cost", label: "Move others' SL to cost" },
                ]}
                onChange={(v) => set(["exits", "per_leg", "on_stop"], v)}
              />
            </div>
          </div>
        ) : (
          <Hint>Off.</Hint>
        )}
      </SectionCard>

      <SectionCard title="Signal & underlying exits" description="Exit on an indicator condition, on the opposite signal, or on an underlying move.">
        <div className="space-y-4">
          {directional ? (
            <>
              <ConditionField path={["exits", "exit_bullish"]} label="Exit bullish trades when" />
              <ConditionField path={["exits", "exit_bearish"]} label="Exit bearish trades when" />
              <div className="flex items-center gap-2">
                <Switch checked={Boolean(x.exit_on_opposite_signal)} onChange={(on) => set(["exits", "exit_on_opposite_signal"], on)} />
                <Text className="text-[13px]">Exit (and reverse) on the opposite entry signal</Text>
              </div>
            </>
          ) : (
            <ConditionField path={["exits", "exit_signal"]} label="Exit when" />
          )}
          <div className="grid grid-cols-3 gap-4">
            <div>
              <Hint>Exit if underlying moves (points)</Hint>
              <InputNumber className="!w-full" min={0} placeholder="off" value={(x.spot_move_points as number | null | undefined) ?? null} onChange={(v) => set(["exits", "spot_move_points"], v || null)} />
            </div>
          </div>
          <div>
            <div className="flex items-center gap-2">
              <Switch size="small" checked={Boolean(us)} onChange={(on) => set(["exits", "underlying_stop"], on ? { atr_mult: 2, atr_period: 14, tf: "1d", points: null, trail: false, target_mult: null } : null)} />
              <Text className="text-[13px]">Underlying stop (ATR or points from entry)</Text>
            </div>
            {us && (
              <div className="grid grid-cols-6 gap-2 mt-2">
                <div>
                  <Hint>ATR ×</Hint>
                  <InputNumber size="small" className="!w-full" min={0} value={(us.atr_mult as number | null) ?? null} onChange={(v) => set(["exits", "underlying_stop", "atr_mult"], v || null)} />
                </div>
                <div>
                  <Hint>ATR period</Hint>
                  <InputNumber size="small" className="!w-full" min={2} max={100} value={Number(us.atr_period ?? 14)} onChange={(v) => set(["exits", "underlying_stop", "atr_period"], v ?? 14)} />
                </div>
                <div>
                  <Hint>ATR tf</Hint>
                  <Select size="small" className="!w-full" value={String(us.tf ?? "1d")} options={TF_OPTIONS} onChange={(v) => set(["exits", "underlying_stop", "tf"], v)} />
                </div>
                <div>
                  <Hint>or points</Hint>
                  <InputNumber size="small" className="!w-full" min={0} value={(us.points as number | null) ?? null} onChange={(v) => set(["exits", "underlying_stop", "points"], v || null)} />
                </div>
                <div>
                  <Hint>Target × stop</Hint>
                  <InputNumber size="small" className="!w-full" min={0} value={(us.target_mult as number | null) ?? null} onChange={(v) => set(["exits", "underlying_stop", "target_mult"], v || null)} />
                </div>
                <div>
                  <Hint>Trail</Hint>
                  <Switch size="small" checked={Boolean(us.trail)} onChange={(on) => set(["exits", "underlying_stop", "trail"], on)} />
                </div>
              </div>
            )}
          </div>
        </div>
      </SectionCard>

      <SectionCard title="Evaluation, risk & sizing" description="How often exits are checked, the strategy's own daily loss cap and position sizing.">
        <Form layout="vertical" requiredMark={false}>
          <div className="grid grid-cols-3 gap-x-4">
            <Form.Item label="Check exits">
              <Select
                value={evaluation.mode ?? "intrabar"}
                options={[
                  { value: "intrabar", label: "Every tick (intrabar)" },
                  { value: "close", label: "On bar close" },
                ]}
                onChange={(v) => set(["exits", "evaluation", "mode"], v)}
              />
            </Form.Item>
            <Form.Item label="Bar for close checks">
              <Select disabled={evaluation.mode !== "close"} value={evaluation.every ?? "5m"} options={TF_OPTIONS} onChange={(v) => set(["exits", "evaluation", "every"], v)} />
            </Form.Item>
            <Form.Item label="P&L basis">
              <Select
                value={String(x.pnl_basis ?? "gross")}
                options={[
                  { value: "gross", label: "Gross" },
                  { value: "net", label: "Net of charges" },
                ]}
                onChange={(v) => set(["exits", "pnl_basis"], v)}
              />
            </Form.Item>
            <Form.Item label="Strategy max loss / day (₹)" extra="Also capped by the account and deployment limits.">
              <InputNumber className="!w-full" min={0} placeholder="none" value={(getIn(spec, ["risk", "max_loss_per_day"]) as number | null | undefined) ?? null} onChange={(v) => set(["risk", "max_loss_per_day"], v || null)} />
            </Form.Item>
            <Form.Item label="Sizing">
              <Select
                value={sizing.mode ?? "fixed_lots"}
                options={[
                  { value: "fixed_lots", label: "Fixed lots" },
                  { value: "risk_pct", label: "% of capital at risk" },
                  { value: "capital_pct", label: "% of capital as margin" },
                ]}
                onChange={(mode) => set(["sizing"], { mode, risk_pct: mode === "risk_pct" ? 1 : null, capital_pct: mode === "capital_pct" ? 50 : null })}
              />
            </Form.Item>
            {sizing.mode === "risk_pct" && (
              <Form.Item label="Risk per trade (% of capital)" extra="Needs a stop loss to size against.">
                <InputNumber className="!w-full" min={0.1} max={10} step={0.25} value={sizing.risk_pct ?? null} onChange={(v) => set(["sizing", "risk_pct"], v ?? null)} />
              </Form.Item>
            )}
            {sizing.mode === "capital_pct" && (
              <Form.Item label="Capital used (%)">
                <InputNumber className="!w-full" min={1} max={100} value={sizing.capital_pct ?? null} onChange={(v) => set(["sizing", "capital_pct"], v ?? null)} />
              </Form.Item>
            )}
          </div>
        </Form>
      </SectionCard>
    </div>
  );
}

function ExecutionStep() {
  const { spec, set } = useB();
  const ex = (getIn(spec, ["execution"]) ?? {}) as Record<string, unknown>;
  const chase = (ex.chase ?? {}) as Record<string, unknown>;
  const costs = (getIn(spec, ["costs"]) ?? {}) as Record<string, unknown>;
  const chasing = ex.entry_order === "LIMIT_CHASE" || ex.exit_order === "LIMIT_CHASE" || ex.entry_order === undefined;
  const opt = (vs: string[]) => vs.map((v) => ({ value: v, label: v.replace("_", " ") }));
  return (
    <Form layout="vertical" requiredMark={false}>
      <div className="grid grid-cols-3 gap-x-4">
        <Form.Item label="Entry order" extra="MARKET is sent as LIMIT with a protection band by the broker.">
          <Select value={String(ex.entry_order ?? "LIMIT_CHASE")} options={opt(["MARKET", "LIMIT", "LIMIT_CHASE"])} onChange={(v) => set(["execution", "entry_order"], v)} />
        </Form.Item>
        <Form.Item label="Exit order">
          <Select value={String(ex.exit_order ?? "LIMIT_CHASE")} options={opt(["MARKET", "LIMIT_CHASE"])} onChange={(v) => set(["execution", "exit_order"], v)} />
        </Form.Item>
        <Form.Item label="Product">
          <Select value={String(ex.product ?? "INTRADAY")} options={opt(["INTRADAY", "MARGIN"])} onChange={(v) => set(["execution", "product"], v)} />
        </Form.Item>
      </div>
      {chasing && (
        <div className="grid grid-cols-4 gap-x-4">
          <Form.Item label="Chase: ticks from LTP">
            <InputNumber className="!w-full" min={0} max={50} value={Number(chase.ticks ?? 2)} onChange={(v) => set(["execution", "chase", "ticks"], v ?? 0)} />
          </Form.Item>
          <Form.Item label="Max modifications" extra="Broker cap is 25.">
            <InputNumber className="!w-full" min={0} max={24} value={Number(chase.max_modifications ?? 5)} onChange={(v) => set(["execution", "chase", "max_modifications"], v ?? 0)} />
          </Form.Item>
          <Form.Item label="Every (seconds)">
            <InputNumber className="!w-full" min={0.5} max={60} step={0.5} value={Number(chase.interval_s ?? 3)} onChange={(v) => set(["execution", "chase", "interval_s"], v ?? 3)} />
          </Form.Item>
          <Form.Item label="Then">
            <Select value={String(chase.then ?? "MARKET")} options={opt(["MARKET", "CANCEL"])} onChange={(v) => set(["execution", "chase", "then"], v)} />
          </Form.Item>
        </div>
      )}
      <div className="grid grid-cols-3 gap-x-4">
        <Form.Item label="Exits executed by" extra={spec.exchange === "MCX" ? "MCX: broker GTT has no expiry validity, so the engine is used." : "Broker GTT keeps stops alive if IndAlgo stops."}>
          <Select
            value={String(ex.exit_execution ?? "engine")}
            options={[
              { value: "engine", label: "IndAlgo engine" },
              { value: "broker_gtt", label: "Broker GTT" },
            ]}
            onChange={(v) => set(["execution", "exit_execution"], v)}
          />
        </Form.Item>
        <Form.Item label="Hedge legs first">
          <Switch checked={ex.hedge_first !== false} onChange={(on) => set(["execution", "hedge_first"], on)} />
        </Form.Item>
      </div>
      <Text className="text-[13px] font-medium block mb-2">Backtest cost assumptions</Text>
      <div className="grid grid-cols-4 gap-x-4">
        <Form.Item label="Brokerage / order (₹)" className="mb-0">
          <InputNumber className="!w-full" min={0} value={Number(costs.brokerage_per_order ?? 10)} onChange={(v) => set(["costs", "brokerage_per_order"], v ?? 0)} />
        </Form.Item>
        <Form.Item label="Option slippage (pts)" className="mb-0">
          <InputNumber className="!w-full" min={0} step={0.25} value={Number(costs.slippage_points ?? 0.5)} onChange={(v) => set(["costs", "slippage_points"], v ?? 0)} />
        </Form.Item>
        <Form.Item label="Futures slippage (pts)" className="mb-0">
          <InputNumber className="!w-full" min={0} step={0.5} value={Number(costs.fut_slippage_points ?? 1)} onChange={(v) => set(["costs", "fut_slippage_points"], v ?? 0)} />
        </Form.Item>
        <Form.Item label="Taxes & fees" className="mb-0">
          <Switch checked={costs.taxes !== false} onChange={(on) => set(["costs", "taxes"], on)} />
        </Form.Item>
      </div>
    </Form>
  );
}

function ReviewStep({ validation, saved, onSave, saving, dirty }: { validation: T_Validation | null; saved: { id: string; version: number } | null; onSave: () => void; saving: boolean; dirty: boolean }) {
  const { spec } = useB();
  const sections = describe(spec);
  const v = validation;
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-4">
        {sections.map((s) => (
          <div key={s.title} className="bg-zinc-50 border border-zinc-200 rounded-xl p-4">
            <Text className="block text-[10px] font-medium uppercase tracking-[0.09em] mb-1" style={{ color: "#A1A1AA" }}>
              {s.title}
            </Text>
            {s.lines.map((l, i) => (
              <Text key={i} className="block text-[13px]">
                {l}
              </Text>
            ))}
          </div>
        ))}
      </div>
      {v && (
        <div className="space-y-2">
          {v.ok && v.deployable && <Alert type="success" showIcon message="Valid and deployable to paper." />}
          {v.warnings.map((w) => (
            <Alert key={w} type="warning" showIcon message={w} />
          ))}
          {v.runtime_unsupported.length > 0 && (
            <Alert type="warning" showIcon message="Saved strategies with these can't be deployed yet" description={<ul className="list-disc pl-4 m-0">{v.runtime_unsupported.map((r) => <li key={r}>{r}</li>)}</ul>} />
          )}
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap">
        <Button type="primary" loading={saving} disabled={!v?.ok || (!dirty && Boolean(saved))} onClick={onSave}>
          {saved ? (dirty ? "Save new version" : `Saved as v${saved.version}`) : "Save strategy"}
        </Button>
        {saved && !dirty && v?.deployable ? (
          <DeployButton type="default" strategy={{ id: saved.id, name: String(spec.name), latest_version: saved.version }} />
        ) : (
          <Tooltip title={!v?.deployable ? "Fix the problems above first." : "Save first: deployments run a saved version."}>
            <Button disabled>Deploy to paper</Button>
          </Tooltip>
        )}
        <BacktestButton
          source={saved && !dirty ? { strategy_id: saved.id, version: saved.version } : { spec }}
          name={String(spec.name || "Draft")}
          underlying={String(spec.underlying ?? "")}
          blockers={!v ? ["Checking the spec…"] : !v.ok ? ["Fix the problems above first."] : v.backtest_blockers}
        />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- validation

function useValidation(spec: Spec): { v: T_Validation | null; checking: boolean } {
  const [state, setState] = useState<{ v: T_Validation | null; for: Spec | null }>({ v: null, for: null });
  useEffect(() => {
    let alive = true;
    const t = setTimeout(() => {
      validateSpec(spec)
        .then((v) => alive && setState({ v, for: spec }))
        .catch((e: Error) =>
          alive &&
          setState({
            v: { ok: false, deployable: false, errors: [{ path: "", message: e.message }], warnings: [], runtime_unsupported: [], backtest_blockers: [], spec: null },
            for: spec,
          }),
        );
    }, 400);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [spec]);
  return { v: state.v, checking: state.for !== spec };
}

function StepProblems({ problems }: { problems: S["Problem"][] }) {
  if (!problems.length) return null;
  return (
    <Alert
      type="error"
      showIcon
      className="mb-4"
      message={`${problems.length} problem${problems.length > 1 ? "s" : ""} on this step`}
      description={
        <ul className="list-disc pl-4 m-0">
          {problems.map((p, i) => (
            <li key={i}>
              {p.path && <Mono>{p.path}</Mono>} {p.message}
            </li>
          ))}
        </ul>
      }
    />
  );
}

// ---------------------------------------------------------------- editor

/** The 7 steps' bodies for a spec; exported for the round-trip tests. */
export function StepBody({ step, spec, onChange, catalog, review }: { step: number; spec: Spec; onChange: (s: Spec) => void; catalog: T_Indicator[]; review?: ReactNode }) {
  const ctx = useMemo<T_Builder>(() => ({ spec, catalog, set: (path, value) => onChange(setIn(spec, path, value)) }), [spec, catalog, onChange]);
  return (
    <BuilderCtx.Provider value={ctx}>
      {step === 0 && <BasicsStep />}
      {step === 1 && <ScheduleStep />}
      {step === 2 && <EntryStep />}
      {step === 3 && <InstrumentsStep />}
      {step === 4 && <ExitsStep />}
      {step === 5 && <ExecutionStep />}
      {step === 6 && review}
    </BuilderCtx.Provider>
  );
}

function Editor({ initial, strategyId, initialVersion }: { initial: Spec; strategyId?: string; initialVersion?: number }) {
  const [spec, setSpec] = useState<Spec>(initial);
  const [step, setStep] = useState(0);
  const [json, setJson] = useState(false);
  const [saved, setSaved] = useState<{ id: string; version: number } | null>(strategyId && initialVersion ? { id: strategyId, version: initialVersion } : null);
  const [savedSpec, setSavedSpec] = useState<Spec | null>(strategyId ? initial : null);
  const catalog = useCatalog();
  const save = useSaveStrategy();
  const { message } = App.useApp();
  const { v, checking } = useValidation(spec);
  const dirty = spec !== savedSpec;

  const byStep = useMemo(() => {
    const m = new Map<number | null, S["Problem"][]>();
    for (const p of v?.errors ?? []) {
      const s = stepForPath(p.path);
      m.set(s, [...(m.get(s) ?? []), p]);
    }
    return m;
  }, [v]);

  const doSave = () =>
    save.mutate(
      { id: saved?.id, spec },
      {
        onSuccess: (r) => {
          setSaved(r);
          setSavedSpec(spec);
          message.success(`Saved v${r.version}`);
        },
        onError: (e) => message.error(e.message),
      },
    );

  const global = byStep.get(null) ?? [];
  const here = step === 6 ? (v?.errors ?? []) : (byStep.get(step) ?? []);

  return (
    <div style={{ padding: 24 }}>
      <PageTitle
        title={String(spec.name || "Untitled strategy")}
        pageTitle={[{ title: "Strategies", link: "/strategies" }, { title: strategyId ? "Edit" : "New strategy" }]}
        subtitle={
          <span>
            {saved ? `v${saved.version}${dirty ? " · unsaved changes" : " · saved"}` : "Not saved"} ·{" "}
            {checking ? "checking…" : v?.ok ? "valid" : `${v?.errors.length ?? 0} problem(s)`}
          </span>
        }
        extra={
          <>
            <Button icon={<CodeOutlined />} onClick={() => setJson(true)}>
              JSON
            </Button>
            <Button type="primary" loading={save.isPending} disabled={!v?.ok || !dirty} onClick={doSave}>
              {saved ? "Save new version" : "Save"}
            </Button>
          </>
        }
      />
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-6">
        <Steps
          size="small"
          current={step}
          onChange={setStep}
          className="mb-6"
          items={STEPS.map((t, i) => ({
            title: t,
            status: i === step ? "process" : (byStep.get(i)?.length ?? 0) > 0 ? "error" : undefined,
          }))}
        />
        <StepProblems problems={here} />
        {step !== 6 && global.length > 0 && <Alert type="warning" showIcon className="mb-4" message={global.map((p) => p.message).join(" · ")} />}
        {catalog.isLoading ? (
          <Skeleton active />
        ) : (
          <StepBody
            step={step}
            spec={spec}
            onChange={setSpec}
            catalog={catalog.data ?? []}
            review={<ReviewStep validation={v} saved={saved} onSave={doSave} saving={save.isPending} dirty={dirty} />}
          />
        )}
        <div className="flex gap-2 mt-6">
          {step < 6 && (
            <Button type="primary" onClick={() => setStep(step + 1)}>
              Next: {STEPS[step + 1]}
            </Button>
          )}
          {step > 0 && <Button onClick={() => setStep(step - 1)}>Back</Button>}
        </div>
      </div>
      <Drawer open={json} onClose={() => setJson(false)} width={560} title="Spec JSON">
        <pre className="m-0 whitespace-pre-wrap" style={MONO}>
          {JSON.stringify(spec, null, 2)}
        </pre>
      </Drawer>
    </div>
  );
}

// ---------------------------------------------------------------- page

export default function StrategyBuilderPage() {
  const { id } = useParams<{ id: string }>();
  const [params] = useSearchParams();
  const template = params.get("template");
  const nav = useNavigate();
  const strategy = useStrategy(id);
  const version = useStrategyVersion(id, strategy.data?.latest_version);
  const templates = useTemplates();
  const fromChain = useMemo(() => specFromChain(params), [params]);
  const blank = useMemo(blankSpec, []);

  const source: Spec | undefined = id
    ? version.data?.spec
    : template
      ? templates.data?.find((t) => t.id === template)?.spec
      : (fromChain ?? blank);
  const key = id
    ? `s:${id}:${version.data?.version}`
    : template
      ? `t:${template}`
      : fromChain
        ? `c:${params.toString()}`
        : "blank";
  // Normalise once (defaults filled in) so every control shows its real value.
  const normal = useQuery({
    queryKey: ["builder-normalise", key],
    queryFn: () => validateSpec(source ?? {}),
    enabled: Boolean(source),
    staleTime: Infinity,
    gcTime: 0,
  });

  if (template && templates.data && !source) {
    return (
      <div style={{ padding: 24 }}>
        <Empty description={`Unknown template “${template}”`}>
          <Button onClick={() => nav("/strategies/new")}>Start blank</Button>
        </Empty>
      </div>
    );
  }
  if (!source || normal.isLoading) {
    return (
      <div style={{ padding: 24 }}>
        <Skeleton active paragraph={{ rows: 10 }} />
      </div>
    );
  }
  const initial = (normal.data?.spec as Spec | null | undefined) ?? source;
  return <Editor key={key} initial={initial} strategyId={id} initialVersion={version.data?.version} />;
}
