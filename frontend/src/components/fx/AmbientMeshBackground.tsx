export function AmbientMeshBackground() {
  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 -z-10 select-none transition-colors duration-200"
      style={{ backgroundColor: "var(--bg)" }}
    />
  );
}
