import { clerkMiddleware } from "@clerk/nextjs/server";

// Clerk now recommends resource-based auth checks per page/layout over
// middleware path matching (createRouteMatcher is deprecated): this file
// only attaches Clerk's request context. The actual sign-in requirement and
// role-gated redirect (ADR-032 Part 4) live in each route group's layout.
export default clerkMiddleware();

export const config = {
  matcher: [
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)(.*)",
  ],
};
