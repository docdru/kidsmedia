import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { api, type BoostIn, type BoostState, type Group } from "../api/client";
import { errorText } from "../lib/errors";

/** Quick choices for "Allow now" (SPEC §3.6), in minutes. */
export const BOOST_MINUTES = [15, 30, 60] as const;
const MAX_MINUTES = 240;

/** Minutes from `now` until `endsAt`, rounded, at least 1 while it is running. */
export function minutesLeft(endsAt: string, now: number): number {
  return Math.max(1, Math.round((Date.parse(endsAt) - now) / 60_000));
}

function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}

/**
 * "Allow now" in the header (SPEC §3.6): lifts every rule for the chosen groups for a
 * while. While one runs, the header shows the time left and a Stop button.
 */
export default function Boost() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const now = useNow(15_000);
  const state = useQuery({
    queryKey: ["boost"],
    queryFn: () => api<BoostState>("GET", "/api/admin/boost"),
    refetchInterval: 30_000,
  });
  const changed = (data: BoostState) => {
    queryClient.setQueryData(["boost"], data);
    for (const key of ["preview", "usage"]) void queryClient.invalidateQueries({ queryKey: [key] });
  };
  const stop = useMutation({
    mutationFn: () => api<BoostState>("DELETE", "/api/admin/boost"),
    onSuccess: changed,
  });

  const running = state.data?.boost ?? null;
  // The server's state is fetched every 30 s; hide a boost as soon as it has ended here.
  const active = running && Date.parse(running.ends_at) > now ? running : null;

  return (
    <span className="boostwrap">
      {active ? (
        <span className="boost on" role="status">
          ⚡ {t("boost.running", { count: minutesLeft(active.ends_at, now) })}
          <button type="button" className="small" onClick={() => setOpen((o) => !o)}>
            {t("boost.change")}
          </button>
          <button type="button" className="small danger" onClick={() => stop.mutate()} disabled={stop.isPending}>
            {t("boost.stop")}
          </button>
        </span>
      ) : (
        <button type="button" className="boost" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
          ⚡ {t("boost.allowNow")}
        </button>
      )}
      {open && (
        <BoostPanel
          initial={active ? { all: active.all_groups, ids: active.group_ids } : null}
          onDone={(data) => {
            if (data) changed(data);
            setOpen(false);
          }}
        />
      )}
    </span>
  );
}

function BoostPanel({
  initial,
  onDone,
}: {
  initial: { all: boolean; ids: number[] } | null;
  onDone: (data: BoostState | null) => void;
}) {
  const { t } = useTranslation();
  const groups = useQuery({ queryKey: ["groups"], queryFn: () => api<Group[]>("GET", "/api/admin/groups") });
  const [minutes, setMinutes] = useState<number>(30);
  const [all, setAll] = useState(initial?.all ?? true);
  const [ids, setIds] = useState<number[]>(initial?.ids ?? []);
  const start = useMutation({
    mutationFn: (body: BoostIn) => api<BoostState>("POST", "/api/admin/boost", body),
    onSuccess: (data) => onDone(data),
  });

  const toggle = (id: number) => setIds((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));
  const valid = minutes >= 1 && minutes <= MAX_MINUTES && (all || ids.length > 0);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid) start.mutate({ minutes, all_groups: all, group_ids: all ? [] : ids });
  };

  return (
    <form className="card stack boostpanel" onSubmit={submit} aria-label={t("boost.title")}>
      <h3>⚡ {t("boost.title")}</h3>
      <p className="muted small">{t("boost.help")}</p>
      <div className="row wrap" role="group" aria-label={t("boost.howLong")}>
        {BOOST_MINUTES.map((m) => (
          <button
            key={m}
            type="button"
            className={minutes === m ? "pill on" : "pill"}
            aria-pressed={minutes === m}
            onClick={() => setMinutes(m)}
          >
            {t("boost.minutes", { count: m })}
          </button>
        ))}
        <label className="row small">
          {t("boost.other")}
          <input
            type="number"
            min={1}
            max={MAX_MINUTES}
            value={minutes}
            onChange={(e) => setMinutes(Number(e.target.value))}
            style={{ width: "5em" }}
          />
        </label>
      </div>
      <fieldset className="stack">
        <legend>{t("boost.what")}</legend>
        <label className="check">
          <input type="checkbox" checked={all} onChange={() => setAll((a) => !a)} />
          {t("boost.everything")}
        </label>
        {!all && (
          <div className="row wrap">
            {(groups.data ?? []).map((g) => (
              <label key={g.id} className="check">
                <input type="checkbox" checked={ids.includes(g.id)} onChange={() => toggle(g.id)} />
                {g.name}
              </label>
            ))}
          </div>
        )}
      </fieldset>
      {start.isError && <p className="error">{errorText(start.error, t)}</p>}
      <div className="row">
        <button type="submit" className="primary" disabled={!valid || start.isPending}>
          {t("boost.start", { count: minutes })}
        </button>
        <button type="button" onClick={() => onDone(null)}>
          {t("common.cancel")}
        </button>
      </div>
    </form>
  );
}
