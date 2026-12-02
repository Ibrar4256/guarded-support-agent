import Link from "next/link";
import { ShieldCheck } from "lucide-react";
import { UserButton } from "@clerk/nextjs";

export type HeaderLink = { href: string; label: string };

export function AppHeader({
  homeHref,
  label,
  links = [],
}: {
  homeHref: string;
  label: string;
  links?: HeaderLink[];
}) {
  return (
    <header className="bg-background/80 flex shrink-0 items-center justify-between border-b px-6 py-3 backdrop-blur">
      <div className="flex items-center gap-6">
        <Link href={homeHref} className="flex items-center gap-2 font-medium">
          <ShieldCheck className="text-primary size-5" />
          {label}
        </Link>
        {links.length > 0 && (
          <nav className="text-muted-foreground flex items-center gap-4 text-sm">
            {links.map((link) => (
              <Link key={link.href} href={link.href} className="hover:text-foreground">
                {link.label}
              </Link>
            ))}
          </nav>
        )}
      </div>
      <UserButton />
    </header>
  );
}
