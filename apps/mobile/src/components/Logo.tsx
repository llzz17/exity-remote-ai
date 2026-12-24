import { useId } from 'react';

interface LogoMarkProps {
  size?: number;
  className?: string;
  /** Soft lime glow behind the mark. */
  glow?: boolean;
}

/** EXITY brand mark: graphite rounded square, acid-lime stylised X, cyan nodes. */
export function LogoMark({ size = 36, className, glow = true }: LogoMarkProps) {
  const raw = useId();
  const id = raw.replace(/[^a-zA-Z0-9_-]/g, '');
  const bg = `ex-bg-${id}`;
  const lime = `ex-lime-${id}`;
  const halo = `ex-glow-${id}`;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 512 512"
      className={className}
      aria-hidden="true"
      focusable="false"
    >
      <defs>
        <linearGradient id={bg} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#1B2027" />
          <stop offset="0.55" stopColor="#0E1115" />
          <stop offset="1" stopColor="#07090B" />
        </linearGradient>
        <linearGradient id={lime} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#E4FF8F" />
          <stop offset="0.45" stopColor="#C8FF3D" />
          <stop offset="1" stopColor="#8FE61F" />
        </linearGradient>
        <radialGradient id={halo} cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#C8FF3D" stopOpacity="0.26" />
          <stop offset="1" stopColor="#C8FF3D" stopOpacity="0" />
        </radialGradient>
      </defs>
      <rect x="16" y="16" width="480" height="480" rx="112" fill={`url(#${bg})`} />
      <rect
        x="16.5"
        y="16.5"
        width="479"
        height="479"
        rx="111.5"
        fill="none"
        stroke="rgba(255,255,255,0.10)"
        strokeWidth="3"
      />
      {glow ? <circle cx="256" cy="256" r="196" fill={`url(#${halo})`} /> : null}
      <path d="M140 120 L232 120 L372 392 L280 392 Z" fill={`url(#${lime})`} />
      <path d="M372 120 L280 120 L140 392 L232 392 Z" fill={`url(#${lime})`} />
      <path
        d="M236 120 L280 120 L304 170 L292 232 L258 300 L240 252 L292 170 Z"
        fill="#07090B"
        opacity="0.94"
      />
      <circle cx="372" cy="120" r="13" fill="#5FE3FF" />
      <circle cx="140" cy="392" r="9" fill="#5FE3FF" opacity="0.8" />
    </svg>
  );
}

interface LogoProps {
  size?: number;
  compact?: boolean;
  className?: string;
}

/** Mark + "EXITY" wordmark + "REMOTE AI" micro tag. */
export function Logo({ size = 34, compact = false, className }: LogoProps) {
  return (
    <div className={`brand ${className ?? ''}`}>
      <LogoMark size={size} className="brand-mark" />
      <div className="brand-text">
        <span className="brand-name">EXITY</span>
        {compact ? null : <span className="brand-tag">REMOTE AI</span>}
      </div>
    </div>
  );
}
