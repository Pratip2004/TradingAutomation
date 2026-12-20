import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { App } from "antd";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import catalog from "@/test/fixtures/catalog.json";
import templates from "@/test/fixtures/templates.json";

import { describe as describeSpec } from "../specText";
import { getIn, newLeg, setIn, STEPS, stepForPath, switchKind, withChildren, type Spec } from "./model";
import { StepBody } from "./StrategyBuilderPage";

type T_Catalog = Parameters<typeof StepBody>[0]["catalog"];
const CATALOG = catalog as unknown as T_Catalog;
const TEMPLATES = templates as Record<string, Spec>;

function renderStep(step: number, spec: Spec, onChange = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["underlyings"], [{ symbol: "NIFTY", exchange: "NSE" }, { symbol: "GOLDM", exchange: "MCX" }]);
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <App>
          <StepBody step={step} spec={spec} onChange={onChange} catalog={CATALOG} />
        </App>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onChange;
}

describe("model", () => {
  it("setIn is immutable and deletes on undefined", () => {
    const a = { x: { y: 1, z: [1, 2] } };
    const b = setIn(a, ["x", "z", 1], 5);
    expect(a.x.z[1]).toBe(2);
    expect(b.x.z[1]).toBe(5);
    expect(b.x).not.toBe(a.x);
    expect(setIn(a, ["x", "y"], undefined)).toEqual({ x: { z: [1, 2] } });
    expect(getIn(setIn({}, ["p", "q"], 3), ["p", "q"])).toBe(3);
  });

  it("maps validation paths to steps", () => {
    expect(stepForPath("name")).toBe(0);
    expect(stepForPath("schedule.entry.time")).toBe(1);
    expect(stepForPath("schedule.entry.bullish.left.ind")).toBe(2);
    expect(stepForPath("position.legs.0.strike.value")).toBe(3);
    expect(stepForPath("exits.square_off")).toBe(1);
    expect(stepForPath("exits.combined.stop.value")).toBe(4);
    expect(stepForPath("execution.chase.ticks")).toBe(5);
    expect(stepForPath("")).toBeNull();
    expect(STEPS).toHaveLength(7);
  });

  it("group helpers keep min consistent", () => {
    const r = { left: { ind: "rsi" }, op: ">", right: { ind: "value", params: { value: 50 } } };
    const g = withChildren({ any: [r, r, r], min: 3 }, [r]);
    expect(g.min).toBe(1);
    expect(switchKind(g, "all")).toEqual({ all: [r], min: null });
  });

  it("new legs get unique ids", () => {
    const legs = [newLeg([], "CE")];
    expect(newLeg(legs, "CE").id).toBe("CE2");
    expect(newLeg(legs, "FUT")).toMatchObject({ id: "FUT", action: "buy", expiry: { by: "monthly", n: 0 } });
  });
});

describe("builder round-trip (UI → JSON → UI)", () => {
  for (const [id, spec] of Object.entries(TEMPLATES)) {
    for (let step = 0; step < 6; step++) {
      it(`${id}: step ${STEPS[step]} renders without rewriting the spec`, () => {
        const frozen = JSON.stringify(spec);
        const onChange = renderStep(step, spec);
        expect(onChange).not.toHaveBeenCalled();
        expect(JSON.stringify(spec)).toBe(frozen);
      });
    }
    it(`${id}: review summary describes every leg`, () => {
      const lines = describeSpec(spec).flatMap((s) => s.lines);
      expect(lines.join("\n")).not.toContain("No legs");
    });
  }

  it("an edit changes exactly one field", () => {
    const spec = TEMPLATES.nifty_iron_condor!;
    const onChange = renderStep(3, spec);
    const lots = screen.getByLabelText("leg CE_short lots");
    fireEvent.change(lots, { target: { value: "3" } });
    fireEvent.blur(lots);
    expect(onChange).toHaveBeenCalled();
    const next = onChange.mock.calls.at(-1)![0] as Spec;
    const legs = getIn(spec, ["position", "legs"]) as { id: string }[];
    const i = legs.findIndex((l) => l.id === "CE_short");
    expect(next).toEqual(setIn(spec, ["position", "legs", i, "lots"], 3));
  });

  it("removing a leg drops only that leg", () => {
    const spec = TEMPLATES.nifty_920_short_straddle!;
    const onChange = renderStep(3, spec);
    fireEvent.click(screen.getByLabelText("remove leg PE"));
    const next = onChange.mock.calls.at(-1)![0] as Spec;
    expect(getIn(next, ["position", "legs"])).toEqual([(getIn(spec, ["position", "legs"]) as unknown[])[0]]);
    expect({ ...next, position: null }).toEqual({ ...spec, position: null });
  });

  it("the entry step shows the template's indicators", () => {
    renderStep(2, TEMPLATES.nifty_ema_cross_futures!);
    expect(screen.getByText("Bullish entry when")).toBeInTheDocument();
    expect(screen.getAllByText("ema").length).toBe(4); // ema(9)/ema(21) in bullish and bearish
  });
});
