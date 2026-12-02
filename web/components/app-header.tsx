import Link from "next/link";
import { ShieldCheck } from "lucide-react";
import { UserButton } from "@clerk/nextjs";

export function AppHeader({ homeHref, label }: { homeHref: string; label: string }) {
  return (
    <header className="bg-background/80 flex shrink-0 items-center justify-between border-b px-6 py-3 backdrop-blur">
      <Link href={homeHref} className="flex items-center gap-2 font-medium">
        <ShieldCheck className="text-primary size-5" />
        {label}
      </Link>
      <UserButton />
    </header>
  );
}
