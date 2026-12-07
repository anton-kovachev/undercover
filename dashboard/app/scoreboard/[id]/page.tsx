import ScoreboardDetailPage from "./ScoreboardDetail";

export function generateStaticParams(): { id: string }[] {
  return [{ id: "latest" }];
}

export default function Page() {
  return <ScoreboardDetailPage />;
}
