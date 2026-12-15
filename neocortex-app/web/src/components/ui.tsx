import type { ReactNode } from "react";
import type { Kind } from "../format";

export const Pill = ({ kind = "gray", children, title }: { kind?: Kind; children: ReactNode; title?: string }) => (
  <span className={`nc-pill nc-pill--${kind}`} title={title}>
    {children}
  </span>
);

export const Spinner = ({ size = 14 }: { size?: number }) => (
  <span className="nc-spin" style={{ width: size, height: size }} role="status" aria-label="Working" />
);

export const Logo = ({ size = 30 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
    <rect width="32" height="32" rx="8" fill="currentColor" />
    <path d="M10 23V9h3l6 9V9h3v14h-3l-6-9v9z" fill="var(--paper)" />
  </svg>
);
