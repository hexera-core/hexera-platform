// Responsibility: Play a list of chat push messages ({status: "view" | "card" | "study" | "worker", ...}, contract 8.7)
//                 into the page as if the chat stream had sent them, one every `gapMs`.
// Boundaries: it goes through the same door as the stream (registry.emitPush), so onPush listeners cannot tell the two
//             apart. Each package keeps its own event lists in its own folder; none live here.
import { emitPush } from "../workspace/registry.js";

/** Feed `events` to onPush in order, `gapMs` apart (the first after one gap). Resolves with how many were delivered
 *  once the last has gone; stop() ends the play early. */
export function play(events, { gapMs = 400 } = {}) {
  let stopped = false;
  const done = (async () => {
    let n = 0;
    for (const ev of events || []) {
      await new Promise((r) => setTimeout(r, Math.max(0, gapMs)));
      if (stopped) break;
      if (emitPush(ev)) n += 1;
    }
    return n;
  })();
  done.stop = () => { stopped = true; };
  return done;
}
