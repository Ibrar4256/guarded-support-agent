import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Off: every page here (ADR-032 Part 1) fetches per-request, gated by the
  // signed-in user's own data — nothing is meant to be statically cached.
  cacheComponents: false,
  agentRules: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
