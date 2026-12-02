import { redirect } from "next/navigation";
import { auth } from "@clerk/nextjs/server";

const ROLE_CLAIM = "role";

export default async function Home() {
  const { sessionClaims } = await auth();
  const role = sessionClaims?.[ROLE_CLAIM] as string | undefined;
  redirect(role === "reviewer" ? "/review" : "/chat");
}
