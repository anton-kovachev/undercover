import { ClaimView } from "../../../components/ClaimView";

export function generateStaticParams(): { id: string }[] {
  return [
    ...Array.from({ length: 25 }, (_, index) => ({
      id: `CLM-${String(1001 + index)}`,
    })),
    { id: "CLM-1901" },
  ];
}

export default async function ClaimPage({
  params,
}: Readonly<{ params: Promise<{ id: string }> }>) {
  const { id } = await params;
  return <ClaimView claimId={id} />;
}
