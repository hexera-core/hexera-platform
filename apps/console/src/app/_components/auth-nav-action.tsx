"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import React from "react";

/** The signed-out header's one button: Sign in, except on the sign-in page itself, where it offers
 *  the other door (Create account) instead of a button to the page the user is already on. */
export function authNavAction(pathname: string | null): { href: string; label: string } {
  return pathname === "/sign-in"
    ? { href: "/sign-up", label: "Create account" }
    : { href: "/sign-in", label: "Sign in" };
}

export function AuthNavAction() {
  const action = authNavAction(usePathname());
  return (
    <Link className="btn btn--ghost cta-mono" href={action.href}>
      {action.label}
    </Link>
  );
}
