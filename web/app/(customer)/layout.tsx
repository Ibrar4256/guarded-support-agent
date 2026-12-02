import { auth } from "@clerk/nextjs/server";
import { redirect } from "next/navigation";
import { AppHeader } from "@/components/app-header";

const ROLE_CLAIM = "role";

export default async function CustomerLayout({ children }: { children: React.ReactNode }) {
  const { userId, sessionClaims, redirectToSignIn } = await auth();
  if (!userId) {
    return redirectToSignIn();
  }
  // The agent API re-checks the role on every request regardless (ADR-003);
  // this redirect only improves the UX for the wrong role's screen.
  if (sessionClaims?.[ROLE_CLAIM] === "reviewer") {
    redirect("/review");
  }

  return (
    <div className="bg-muted/30 flex min-h-0 flex-1 flex-col">
      <AppHeader homeHref="/chat" label="Support chat" />
      {children}
    </div>
  );
}
