/* eslint-disable @next/next/no-img-element */
import Script from "next/script";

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

      <div id="app">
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
          {/* the chat fold: first in the file bar, shown once a viewer owns the page
              (static/css/workbench.css) */}
          <button aria-pressed="false" className="chip" hidden id="wb-toggle" type="button">
            Hide chat
          </button>
          {/* the file's name, once there is one; until then the button sits in the drop zone
              the stage draws (render/stage.js) */}
          <span id="file-label" />
          <button id="upload-btn" type="button">
            Browse files
          </button>
        </div>

        <div id="stage" />
        <div aria-label="Delivered mesh" id="workbench" />

        <div id="input-bar">
          <div id="input-inner">
            <textarea
              aria-label="Message Hexera"
              disabled
              id="chat-input"
              placeholder="Upload a geometry file to begin..."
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
