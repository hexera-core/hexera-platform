import React from "react";

import { Day } from "@/app/_components/when-time";

export type Key = {
  id: string;
  name: string;
  key_prefix: string;
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
};

/** The one rule about a key's secret, said once, under the button that makes one. */
export const SHOWN_ONCE = "You see a key once, when you create it. A lost key can't be shown again: create a new one.";

/** The keys list, as drawn: no hooks, so the server, the browser and a test all draw the same text.
 *  Dates are the console's one style ("Dec 3, 2026") through Day, never the machine's locale. */
export function KeyTable({
  busy = false,
  keys,
  onRevoke,
}: {
  busy?: boolean;
  keys: Key[];
  onRevoke?: (id: string) => void;
}) {
  if (keys.length === 0) {
    return <p className="empty">No keys yet. A key lets a script start runs as you.</p>;
  }
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Name</th>
          <th>Starts with</th>
          <th>Created</th>
          <th>Last used</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {keys.map((key) => (
          <tr key={key.id}>
            <td>{key.name || <span className="cell-faint">Unnamed</span>}</td>
            <td>
              <code>{key.key_prefix}</code>
            </td>
            <td>
              <Day iso={key.created_at} />
            </td>
            <td>
              <Day empty="Never" iso={key.last_used_at} />
            </td>
            <td>
              {key.revoked_at ? (
                <span className="status status--fail">Revoked</span>
              ) : (
                <button
                  className="btn"
                  disabled={busy}
                  onClick={onRevoke ? () => onRevoke(key.id) : undefined}
                  type="button"
                >
                  Revoke
                </button>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
