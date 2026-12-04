import React from "react";

import {
  AUTO_LABEL,
  REPAIR_INTRO,
  type RepairSettings,
  scopeLine,
} from "@/app/_components/repair-settings";

type RepairSettingsViewProps = {
  saved: RepairSettings;
  /** the switch as set now (the saved value until the user flips it) */
  on: boolean;
  busy: boolean;
  error: string | null;
  onToggle?: (on: boolean) => void;
};

/**
 * THE CAD REPAIR SETTING, AS DRAWN: the intro, one labelled switch, and - for a member who is not an admin - the
 * line that says who may change it. No hooks: the page's client
 * panel holds the state, and this renders the same markup on the server, in the browser and in a test.
 */
export function RepairSettingsView({ busy, error, on, onToggle, saved }: RepairSettingsViewProps) {
  const locked = saved.can_change === false;
  return (
    <div className="repair-settings">
      <p className="page__sub">{REPAIR_INTRO}</p>
      <label className="repair-settings__switch" htmlFor="repair-auto-accept">
        <input
          checked={on}
          disabled={locked || busy}
          id="repair-auto-accept"
          onChange={(event) => onToggle?.(event.target.checked)}
          type="checkbox"
        />
        <span>{AUTO_LABEL}</span>
      </label>
      {/* kept in the page even when empty, so "Saving…" is announced when it appears */}
      <p className="page__sub" role="status">
        {busy ? "Saving…" : scopeLine(saved)}
      </p>
      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
