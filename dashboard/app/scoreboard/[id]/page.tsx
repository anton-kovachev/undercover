import ScoreboardDetailPage from "./ScoreboardDetail";

export function generateStaticParams(): { id: string }[] {
  return [{ id: "latest" }];
}

export default async function Page({
  params,
}: Readonly<{ params: Promise<{ id: string }> }>) {
  const { id } = await params;
  return <ScoreboardDetailPage evaluationId={id} />;
}
