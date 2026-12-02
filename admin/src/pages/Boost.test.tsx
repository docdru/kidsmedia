import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import i18n from "../i18n";
import Boost, { minutesLeft } from "./Boost";

const GROUPS = [
  { id: 1, name: "Stories", kind: "audiobook" },
  { id: 2, name: "Cartoons", kind: "video" },
];

let calls: { url: string; init?: RequestInit }[] = [];
let state: unknown = { boost: null };

function running(minutes: number) {
  const now = Date.now();
  return {
    boost: {
      id: 3,
      all_groups: false,
      group_ids: [1],
      minutes,
      created_at: new Date(now).toISOString(),
      ends_at: new Date(now + minutes * 60_000).toISOString(),
    },
  };
}

beforeEach(async () => {
  await i18n.changeLanguage("en");
  calls = [];
  state = { boost: null };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url === "/api/admin/groups") return new Response(JSON.stringify(GROUPS));
      if (url === "/api/admin/boost") {
        if (init?.method === "POST") state = running(JSON.parse(String(init.body)).minutes);
        if (init?.method === "DELETE") state = { boost: null };
        return new Response(JSON.stringify(state));
      }
      return new Response("[]");
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Boost />
    </QueryClientProvider>,
  );
}

it("allows chosen groups for a chosen time", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: /Allow now/ }));
  fireEvent.click(screen.getByRole("button", { name: "60 min" }));
  fireEvent.click(screen.getByLabelText("Everything"));
  fireEvent.click(await screen.findByLabelText("Stories"));
  fireEvent.click(screen.getByRole("button", { name: "Allow for 60 minutes" }));

  await screen.findByText(/Allowed · 60 min left/);
  const post = calls.find((c) => c.url === "/api/admin/boost" && c.init?.method === "POST");
  expect(JSON.parse(String(post?.init?.body))).toEqual({ minutes: 60, all_groups: false, group_ids: [1] });
});

it("needs a group when not everything", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: /Allow now/ }));
  fireEvent.click(screen.getByLabelText("Everything"));
  expect(screen.getByRole("button", { name: "Allow for 30 minutes" })).toBeDisabled();
});

it("shows a running boost and stops it", async () => {
  state = running(24);
  show();
  await screen.findByText(/Allowed · 24 min left/);
  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
  await screen.findByRole("button", { name: /Allow now/ });
  await waitFor(() => expect(calls.some((c) => c.init?.method === "DELETE")).toBe(true));
});

it("rounds the time left", () => {
  expect(minutesLeft("2026-11-07T14:50:00Z", Date.parse("2026-11-07T14:25:30Z"))).toBe(25);
  expect(minutesLeft("2026-11-07T14:50:00Z", Date.parse("2026-11-07T14:51:00Z"))).toBe(1);
});
