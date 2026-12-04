import Link from "next/link";
import React from "react";

import { AuthStyles } from "@/app/_components/legacy-styles";
import { NOT_FOUND_BACK, NOT_FOUND_BODY, NOT_FOUND_TITLE } from "@/app/_components/not-found-words";
import { AuthChrome } from "@/app/_components/site-chrome";

/** Any address that matches no route. It renders in the root layout alone - no session is read and
 *  no dashboard data is fetched for a mistyped address - so it wears the signed-out pages' dark
 *  frame (the same sheets and chrome as sign-in) with one way back. */
export default function NotFound() {
  return (
    <>
      <AuthStyles />
      <AuthChrome>
        <div className="auth__panel">
          <h1 className="auth__title">{NOT_FOUND_TITLE}</h1>
          <p className="auth__sub">{NOT_FOUND_BODY}</p>
          <Link className="btn btn--gold" href={NOT_FOUND_BACK.href}>
            {NOT_FOUND_BACK.label}
          </Link>
        </div>
      </AuthChrome>
    </>
  );
}
