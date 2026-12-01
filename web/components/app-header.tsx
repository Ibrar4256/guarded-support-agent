import Link from "next/link";
import { UserButton } from "@clerk/nextjs";

export function AppHeader({ homeHref, label }: { homeHref: string; label: string }) {
  return (
    <header className="flex items-center justify-between border-b px-6 py-3">
      <Link href={homeHref} className="font-medium">
        {label}
      </Link>
      <UserButton />
    </header>
  );
}
