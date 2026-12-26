export function AmbientMeshBackground() {
  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 select-none bg-[var(--surface-canvas)] transition-colors duration-200"
    />
  );
}
