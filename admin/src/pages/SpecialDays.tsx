import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { api, type Rule, type SpecialDay, type SpecialDayIn } from "../api/client";
import { errorText } from "../lib/errors";
import { SPECIAL, WEEKDAYS, formatDayRange, isoDay, weekdayName } from "../lib/format";

const URL = "/api/admin/special-days";

/** Vacations and other dates that follow the rules of another day (SPEC §3.7). */
export default function SpecialDays({ rules }: { rules: Rule[] | undefined }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const days = useQuery({ queryKey: ["special-days"], queryFn: () => api<SpecialDay[]>("GET", URL) });
  const [editing, setEditing] = useState<{ id: number | null; draft: SpecialDayIn } | null>(null);
  const changed = () => {
    void queryClient.invalidateQueries({ queryKey: ["special-days"] });
    void queryClient.invalidateQueries({ queryKey: ["preview"] });
  };
  const remove = useMutation({ mutationFn: (id: number) => api<void>("DELETE", `${URL}/${id}`), onSuccess: changed });

  const today = isoDay(new Date());
  const all = days.data ?? [];
  const past = all.filter((d) => d.end < today);

  const entry = (d: SpecialDay) => (
    <li key={d.id} className="row spread wrap">
      <div className="grow">
        <SpecialDaySummary day={d} rules={rules} running={d.start <= today && today <= d.end} />
      </div>
      <div className="row">
        <button
          type="button"
          aria-label={t("special.editOne", { name: d.name })}
          onClick={() => setEditing({ id: d.id, draft: { name: d.name, start: d.start, end: d.end, acts_as: d.acts_as } })}
        >
          {t("common.edit")}
        </button>
        <button
          type="button"
          className="danger"
          aria-label={t("special.deleteOne", { name: d.name })}
          disabled={remove.isPending}
          onClick={() => {
            if (window.confirm(t("special.confirmDelete", { name: d.name }))) remove.mutate(d.id);
          }}
        >
          {t("common.delete")}
        </button>
      </div>
    </li>
  );

  return (
    <section className="card stack" aria-labelledby="special-days">
      <div className="row spread wrap">
        <h3 id="special-days">{t("special.title")}</h3>
        <button
          type="button"
          onClick={() => setEditing({ id: null, draft: { name: "", start: today, end: today, acts_as: 5 } })}
        >
          {t("special.new")}
        </button>
      </div>
      <p className="muted small">{t("special.help")}</p>
      {editing && (
        <SpecialDayForm
          key={editing.id ?? "new"}
          id={editing.id}
          initial={editing.draft}
          rules={rules}
          onDone={(saved) => {
            setEditing(null);
            if (saved) changed();
          }}
        />
      )}
      {days.isPending && <p className="muted">{t("common.loading")}</p>}
      {days.isError && <p className="error">{errorText(days.error, t)}</p>}
      {remove.error && <p className="error">{errorText(remove.error, t)}</p>}
      {all.length > past.length && <ul className="special-days">{all.filter((d) => d.end >= today).map(entry)}</ul>}
      {past.length > 0 && (
        <details>
          <summary className="muted small">{t("special.past", { count: past.length })}</summary>
          <ul className="special-days">{past.map(entry)}</ul>
        </details>
      )}
    </section>
  );
}

function SpecialDaySummary({ day, rules, running }: { day: SpecialDay; rules: Rule[] | undefined; running: boolean }) {
  const { t, i18n } = useTranslation();
  const lang = i18n.resolvedLanguage ?? "en";
  return (
    <>
      <strong>{day.name}</strong>
      {running && <span className="ok small"> · {t("special.now")}</span>}
      <br />
      <span>
        {formatDayRange(day.start, day.end, lang)} ·{" "}
        {day.acts_as === SPECIAL ? t("special.ownRules") : t("special.like", { day: weekdayName(day.acts_as, lang) })}
      </span>
      <br />
      <RulesThatApply actsAs={day.acts_as} rules={rules} />
    </>
  );
}

/** The rules in force on such a day; none means that everything is allowed. */
function RulesThatApply({ actsAs, rules }: { actsAs: number; rules: Rule[] | undefined }) {
  const { t } = useTranslation();
  if (!rules) return null;
  const names = rules.filter((r) => r.enabled !== false && r.days.includes(actsAs)).map((r) => r.name);
  if (names.length > 0) return <span className="muted small">{t("special.rules", { names: names.join(", ") })}</span>;
  return (
    <span className="error small">
      {t("special.noRules")}
      {actsAs === SPECIAL && ` ${t("special.noRulesHint")}`}
    </span>
  );
}

function SpecialDayForm({
  id,
  initial,
  rules,
  onDone,
}: {
  id: number | null;
  initial: SpecialDayIn;
  rules: Rule[] | undefined;
  onDone: (saved: boolean) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.resolvedLanguage ?? "en";
  const [day, setDay] = useState<SpecialDayIn>(initial);
  const set = (patch: Partial<SpecialDayIn>) => setDay((d) => ({ ...d, ...patch }));
  const save = useMutation({
    mutationFn: () =>
      id === null ? api<SpecialDay>("POST", URL, day) : api<SpecialDay>("PUT", `${URL}/${id}`, day),
    onSuccess: () => onDone(true),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  return (
    <form className="stack editor" onSubmit={submit}>
      <label>
        {t("special.name")}
        <input
          value={day.name}
          required
          maxLength={80}
          placeholder={t("special.namePlaceholder")}
          onChange={(e) => set({ name: e.target.value })}
        />
      </label>
      <div className="row wrap">
        <label>
          {t("special.first")}
          <input
            type="date"
            value={day.start}
            required
            // The last day never falls before the first one.
            onChange={(e) => set({ start: e.target.value, end: day.end < e.target.value ? e.target.value : day.end })}
          />
        </label>
        <label>
          {t("special.last")}
          <input type="date" value={day.end} min={day.start} required onChange={(e) => set({ end: e.target.value })} />
        </label>
        <label>
          {t("special.actsAs")}
          <select value={day.acts_as} onChange={(e) => set({ acts_as: Number(e.target.value) })}>
            {WEEKDAYS.map((d) => (
              <option key={d} value={d}>
                {t("special.like", { day: weekdayName(d, lang) })}
              </option>
            ))}
            <option value={SPECIAL}>{t("special.ownRules")}</option>
          </select>
        </label>
      </div>
      <p>
        <RulesThatApply actsAs={day.acts_as} rules={rules} />
      </p>
      <p className="muted small">{t("special.nightHelp")}</p>
      {save.error && <p className="error">{errorText(save.error, t)}</p>}
      <div className="row">
        <button type="submit" className="primary" disabled={save.isPending}>
          {t("common.save")}
        </button>
        <button type="button" onClick={() => onDone(false)}>
          {t("common.cancel")}
        </button>
      </div>
    </form>
  );
}
