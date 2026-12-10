/** Lumora's pixel mark: a blocky "L" with a spark in the corner. */
export function LogoMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 8 8" shapeRendering="crispEdges" aria-hidden="true">
      <rect width="8" height="8" rx="1.5" fill="var(--accent)" />
      <path fill="#fff" d="M2 2h1v3h3v1H2z" />
      <path fill="#fff" d="M5 2h1v1H5z" />
    </svg>
  );
}

/** The large mark above the chat greeting. */
export function HeroMark() {
  return (
    <svg width="60" height="42" viewBox="0 0 10 7" shapeRendering="crispEdges" aria-hidden="true">
      <path fill="var(--accent)" d="M0 0h2v5h4v2H0zM7 0h2v2H7zM4 2h2v2H4zM8 3h2v4H8z" />
    </svg>
  );
}
