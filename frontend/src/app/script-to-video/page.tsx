import { ScriptVideoForm } from "@/components/script-video-form";

import { getServerSession } from "@/server/session";

export default async function ScriptVideoPage() {
  const session = await getServerSession();
  return <ScriptVideoForm styleOwner={session?.user?.id} />;
}
