import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import i18n from "../i18n";
import Devices, { outputName, volumeChoices } from "./Devices";

const DEVICE = {
  id: 2,
  name: "Kids tablet",
  profile_id: 1,
  status: "active",
  app_version: "0.2.0",
  created_at: "2026-11-01T10:00:00Z",
  paired_at: "2026-11-01T10:01:00Z",
  last_seen_at: "2026-11-05T09:00:00Z",
  max_volume_percent: null,
  audio_outputs: [
    {
      id: 7,
      key: "bt:XX:XX:XX:XX:12:34",
      kind: "bluetooth",
      name: "Kids headset",
      max_volume_percent: null,
      last_seen_at: "2026-11-05T09:00:00Z",
    },
    {
      id: 8,
      key: "wired",
      kind: "wired",
      name: "",
      max_volume_percent: 100,
      last_seen_at: "2026-11-04T09:00:00Z",
    },
  ],
  pairing: null,
};

let calls: { url: string; init?: RequestInit }[] = [];

beforeEach(async () => {
  await i18n.changeLanguage("en");
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url === "/api/admin/devices")
        return new Response(JSON.stringify([DEVICE]));
      if (url === "/api/admin/devices/2")
        return new Response(
          JSON.stringify({ ...DEVICE, max_volume_percent: 60 }),
        );
      return new Response("null");
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

it("sets and clears a tablet's volume cap", async () => {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Devices />
    </QueryClientProvider>,
  );
  const select = await screen.findByLabelText(/Max volume \(speaker\)/);
  fireEvent.change(select, { target: { value: "60" } });
  await waitFor(() => {
    const patch = calls.find(
      (c) => c.url === "/api/admin/devices/2" && c.init?.method === "PATCH",
    );
    expect(JSON.parse(String(patch?.init?.body))).toEqual({
      max_volume_percent: 60,
    });
  });
  calls = [];
  fireEvent.change(select, { target: { value: "" } });
  await waitFor(() => {
    const patch = calls.find(
      (c) => c.url === "/api/admin/devices/2" && c.init?.method === "PATCH",
    );
    expect(JSON.parse(String(patch?.init?.body))).toEqual({
      max_volume_percent: null,
    });
  });
});

it("keeps an unusual cap selectable", () => {
  expect(volumeChoices(null)).toEqual([90, 80, 70, 60, 50, 40, 30, 20]);
  expect(volumeChoices(65)).toEqual([90, 80, 70, 65, 60, 50, 40, 30, 20]);
});

it("sets a cap per headphones and Bluetooth device", async () => {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Devices />
    </QueryClientProvider>,
  );
  const headset = await screen.findByLabelText(/Kids headset/);
  expect((headset as HTMLSelectElement).value).toBe("");
  // Unnamed wired headphones are named by their kind; 100 shows as "No limit".
  const wired = screen.getByLabelText(/Wired headphones/) as HTMLSelectElement;
  expect(wired.selectedOptions[0].textContent).toBe("No limit");
  fireEvent.change(headset, { target: { value: "100" } });
  await waitFor(() => {
    const patch = calls.find(
      (c) =>
        c.url === "/api/admin/devices/2/audio-outputs/7" &&
        c.init?.method === "PATCH",
    );
    expect(JSON.parse(String(patch?.init?.body))).toEqual({
      max_volume_percent: 100,
    });
  });
});

it("names an output by its kind when Android gave no name", () => {
  const t = (key: string) => key;
  expect(outputName({ name: "  ", kind: "usb" }, t)).toBe(
    "devices.outputKind.usb",
  );
  expect(outputName({ name: "JBL", kind: "bluetooth" }, t)).toBe("JBL");
});
