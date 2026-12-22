import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { Rule, SpecialDay } from "../api/client";
import i18n from "../i18n";
import SpecialDays from "./SpecialDays";

const rule = (id: number, name: string, days: number[], enabled = true): Rule =>
  ({ id, name, days, enabled, all_groups: true, group_ids: [], mode: "limit" }) as unknown as Rule;
const RULES = [rule(1, "Bedtime", [0, 1, 2, 3, 6]), rule(2, "Weekend story", [5, 6]), rule(3, "Off", [5, 7], false)];

let calls: { url: string; method?: string; body?: unknown }[] = [];
let days: SpecialDay[] = [];

beforeEach(async () => {
  await i18n.changeLanguage("en");
  vi.useFakeTimers({ now: new Date(2026, 11, 22, 12), toFake: ["Date"] });
  calls = [];
  days = [
    { id: 1, name: "Autumn", start: "2026-10-05", end: "2026-10-16", acts_as: 5 },
    { id: 2, name: "Christmas", start: "2026-12-21", end: "2027-01-02", acts_as: 5 },
    { id: 3, name: "Trip", start: "2027-02-01", end: "2027-02-01", acts_as: 7 },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return new Response(JSON.stringify(init?.method === "GET" || !init?.method ? days : days[0]));
    }),
  );
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function show() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <SpecialDays rules={RULES} />
    </QueryClientProvider>,
  );
}

it("lists the days with the rules that apply, past ones apart", async () => {
  show();
  const running = (await screen.findByText("Christmas")).closest("li") as HTMLElement;
  expect(running).toHaveTextContent("now");
  expect(running).toHaveTextContent("Dec 21, 2026 – Jan 2, 2027 · like a Saturday");
  expect(running).toHaveTextContent("Rules that apply: Weekend story");
  // Own rules, but no enabled rule has 🏖 ticked: say that everything is allowed.
  const trip = screen.getByText("Trip").closest("li") as HTMLElement;
  expect(trip).toHaveTextContent("Feb 1, 2027 · own rules");
  expect(trip).toHaveTextContent("everything is allowed");
  expect(screen.getByText("Autumn").closest("details")).toHaveTextContent("1 past entry");
});

it("adds a vacation that follows another day's rules", async () => {
  show();
  fireEvent.click(screen.getByRole("button", { name: "New special day" }));
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Easter" } });
  fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2027-04-05" } });
  expect(screen.getByLabelText("Last day")).toHaveValue("2027-04-05"); // pulled along
  fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2027-04-16" } });
  fireEvent.change(screen.getByLabelText("Rules on these days"), { target: { value: "6" } });
  const form = screen.getByLabelText("Name").closest("form") as HTMLElement;
  expect(form).toHaveTextContent("Rules that apply: Bedtime, Weekend story");
  fireEvent.click(within(form).getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(calls.find((c) => c.method === "POST")).toEqual({
      url: "/api/admin/special-days",
      method: "POST",
      body: { name: "Easter", start: "2027-04-05", end: "2027-04-16", acts_as: 6 },
    }),
  );
  await waitFor(() => expect(screen.queryByLabelText("Name")).not.toBeInTheDocument());
});

it("edits and deletes an entry", async () => {
  vi.stubGlobal("confirm", () => true);
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Edit Trip" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.url).toBe("/api/admin/special-days/3"));
  fireEvent.click(screen.getByRole("button", { name: "Delete Christmas" }));
  await waitFor(() => expect(calls.find((c) => c.method === "DELETE")?.url).toBe("/api/admin/special-days/2"));
});
