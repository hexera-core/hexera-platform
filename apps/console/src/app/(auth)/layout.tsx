import { AuthStyles } from "@/app/_components/legacy-styles";
import { AuthChrome } from "@/app/_components/site-chrome";

export default function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <AuthStyles />
      {/* THE PRESS: every button shows the click landed (static/js/core/press.js, static/css/press.css) */}
      <script async src="/static/js/core/press.js" type="module" />
      <AuthChrome>{children}</AuthChrome>
    </>
  );
}
