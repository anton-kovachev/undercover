export function PageHeader({
  title,
  description,
}: Readonly<{ title: string; description: string }>) {
  return (
    <header className="page-header">
      <h1>{title}</h1>
      <p className="tagline">{description}</p>
    </header>
  );
}
