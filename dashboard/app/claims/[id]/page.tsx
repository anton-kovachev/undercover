import { ClaimView } from "../../../components/ClaimView";

export default async function ClaimPage({
  params,
}: Readonly<{ params: Promise<{ id: string }> }>) {
  const { id } = await params;
  return <ClaimView claimId={id} />;
}
