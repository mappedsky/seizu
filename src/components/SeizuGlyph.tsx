import { useTheme } from '@mui/material/styles';
import { hueFor } from 'src/theme/brand';

/** The Seizu mark at icon size, drawn as the favicon draws it.
 *
 * The full mark's constellation is dropped, as the brand asks below 24px.
 * Decorative, so it always sits beside a label.
 */
export default function SeizuGlyph({ size = 20 }: { size?: number }) {
  const { mode } = useTheme().palette;
  return (
    <svg
      aria-hidden
      viewBox="0 0 140 140"
      width={size}
      height={size}
      style={{ display: 'block', flexShrink: 0 }}
    >
      <circle
        cx={70}
        cy={70}
        r={50}
        fill="none"
        stroke={hueFor('starlight', mode)}
        strokeWidth={10}
      />
      <circle cx={70} cy={70} r={18} fill={hueFor('ember', mode)} />
    </svg>
  );
}
