import { auth } from "@clerk/nextjs/server";
import { redirect } from "next/navigation";
import { AppHeader } from "@/components/app-header";

const ROLE_CLAIM = "role";
const REVIEWER_LINKS = [
  { href: "/review", label: "Reviews" },
  { href: "/escalations", label: "Escalations" },
];

export default async function ReviewerLayout({ children }: { children: React.ReactNode }) {
  const { userId, sessionClaims, redirectToSignIn } = await auth();
  if (!userId) {
    return redirectToSignIn();
  }
  // The agent API re-checks the role on every request regardless (ADR-003);
  // this redirect only improves the UX for the wrong role's screen.
  if (sessionClaims?.[ROLE_CLAIM] === "customer") {
    redirect("/chat");
  }

  return (
    <div className="bg-muted/30 flex min-h-0 flex-1 flex-col">
      <AppHeader homeHref="/review" label="Reviewer console" links={REVIEWER_LINKS} />
      {children}
    </div>
  );
}
