/* eslint-disable @next/next/no-img-element, @next/next/no-html-link-for-pages */
import Script from "next/script";

import { FIRST_PAINT } from "./first-paint";
import { sessionScript } from "./session-script";
import { WorkbenchGuard } from "./workbench-guard";

export function Workbench({
  bootJobId,
  ownerId,
}: {
  bootJobId: string | null;
  ownerId: string;
}) {
  const publicApiBaseUrl = process.env.NEXT_PUBLIC_HEXERA_API_BASE_URL ?? "";

  return (
    <>
      {/* THE SESSION FACTS main.js BOOTS FROM, as a plain inline <script> - not next/script.
          `beforeInteractive` is honoured only from the root layout. Anywhere else Next renders it
          as a push onto `self.__next_s`, a queue its runtime drains ONCE when its own async chunk
          runs; from a page in the streamed body the push lands after the drain and never executes,
          so every global here stayed undefined. Everything else fell back and kept working - the
          run went to the URL as ?job=, the deep link read it back - except the WebSocket origin:
          unset means "this host", the console cannot serve a socket, and the browser dialled it
          every 30 seconds for the whole run (503 in 2 ms, each time). The timeline stayed empty,
          live and on replay, and a failed run showed no reason. A plain script runs where it is
          parsed, which is before main.js - loaded by Next after hydration. */}
      <script
        dangerouslySetInnerHTML={{
          __html: sessionScript({ bootJobId, ownerId, publicApiBaseUrl }),
        }}
        id="hexera-console-session"
      />

      <div id="lb">
        <img alt="" id="lb-img" />
      </div>

      {/* THE FIRST PAINT IS THE WORKSPACE (Areen, 18 Dec): the chat, the top row and the empty view are in the page
          itself; main.js fills them in and never draws another layout. The same markup as ui/index.html. The attributes
          the first-paint script may change are marked, so React leaves them as it finds them. */}
      <div className={bootJobId ? "wb ws-app" : "wb intake ws-app"} id="app" suppressHydrationWarning>
        <header>
          <div className="h-spacer" />
          {/* quiet while connected: it shows only when the connection is actually down */}
          <div aria-live="polite" className="chip chip-status" data-state="checking" id="api-status" role="status">
            <div className="dot" id="dot" />
            <span id="api-lbl">Checking connection</span>
          </div>
        </header>

        <div aria-live="polite" id="notice" role="status" />

        <div id="upload-bar">
          <input
            aria-label="Upload a geometry file"
            className="sr-only"
            data-accept-from-capabilities=""
            id="step-file-input"
            type="file"
          />
          {/* the chat fold: first in the file bar (static/css/workbench.css) */}
          <button aria-pressed="false" className="chip" id="wb-toggle" type="button">
            Hide chat
          </button>
          {/* the file's name, once there is one; the top row's crumbs show it */}
          <span id="file-label" />
        </div>

        <div id="stage" />
        <div aria-label="Delivered mesh" className="ws-on" id="workbench">
          <div className="ws-top" data-start="1">
            <div className="ws-crumbs-host">
              <nav aria-label="Where you are" className="ws-crumbs">
                <a className="ws-cr" href="/runs">
                  Projects
                </a>
                <span aria-hidden="true" className="ws-cr-sep">
                  /
                </span>
                <span className="ws-cr ws-cr-part is-plain">New part</span>
              </nav>
            </div>
          </div>
          <section
            aria-label="Your part"
            className="start-view"
            data-opening={bootJobId ? "1" : undefined}
            data-state={bootJobId ? "busy" : "new"}
            suppressHydrationWarning
          >
            <div className="stv-ask">
              <svg
                aria-hidden="true"
                className="stv-mark"
                fill="none"
                stroke="currentColor"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth="1.5"
                viewBox="0 0 24 24"
              >
                <path d="M12 15V4M8 8l4-4 4 4M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4" />
              </svg>
              <p className="stv-lead">
                Drop your part here, or{" "}
                <button className="stv-browse" id="start-browse" type="button">
                  browse
                </button>
              </p>
              <p className="stv-err" role="alert" />
              <div id="start-formats" />
            </div>
            <p aria-live="polite" className="stv-now" role="status">
              Opening your part…
            </p>
            <p className="stv-fail">This page did not load in full. Reload it to try again.</p>
          </section>
        </div>
        <script dangerouslySetInnerHTML={{ __html: FIRST_PAINT }} id="hexera-first-paint" />

        <div id="input-bar">
          <div id="input-inner">
            <button aria-label="Add your part" className="attach-clip" disabled type="button" />
            <textarea
              aria-label="Message Hexera"
              disabled
              id="chat-input"
              placeholder="Message Opus"
              rows={1}
            />
            <button disabled id="send-btn" type="button">
              Send
            </button>
          </div>
        </div>
      </div>

      <WorkbenchGuard />
      <Script src="/static/js/main.js" strategy="afterInteractive" type="module" />
      <Script src="/static/js/shell/refit.js" strategy="afterInteractive" type="module" />
    </>
  );
}
