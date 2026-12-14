import type { Metadata } from "next";

import { FirebaseConfigScript } from "@/lib/firebase/config-script";

import "./globals.css";

export const metadata: Metadata = {
  description: "Hexera public console",
  // THE TAB ICON. Without one the browser asks for /favicon.ico on the first page of every visit,
  // and the console has none: a 404 in the browser console on every first load. The brand mark the
  // sidebar and the sign-in header show is the icon, set in its black tile so it reads on any tab bar.
  icons: { icon: "/static/assets/icon.png" },
  title: "Hexera Console",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      {/* Injected HERE rather than per page: `beforeInteractive` is only honoured from the root
          layout in the App Router, and every page that touches the Firebase SDK - the three auth
          pages and the console's own verification banner - needs the config before hydration. */}
      <FirebaseConfigScript />
      <body>{children}</body>
    </html>
  );
}
