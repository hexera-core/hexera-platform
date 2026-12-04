import React from "react";

import { DashboardNotice } from "@/app/_components/dashboard-notice";
import { NOT_FOUND_BACK, NOT_FOUND_BODY, NOT_FOUND_TITLE } from "@/app/_components/not-found-words";

/** A notFound() raised inside the dashboard: drawn in the dashboard layout, so the sidebar stays and
 *  the user keeps every way round the console. */
export default function DashboardNotFound() {
  return (
    <div className="page">
      <DashboardNotice action={NOT_FOUND_BACK} body={NOT_FOUND_BODY} title={NOT_FOUND_TITLE} />
    </div>
  );
}
