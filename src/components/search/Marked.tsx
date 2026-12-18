import { Box } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';

import type { SearchSegment } from 'src/hooks/useSearch';
import { brand, tones } from 'src/theme/brand';

/**
 * Text with the words the search matched marked in the brand's ember: filled
 * in body text and code, underlined in a name so it keeps its own colour.
 */
export default function Marked({
  segments,
  inTitle = false,
}: {
  segments: SearchSegment[];
  inTitle?: boolean;
}) {
  const theme = useTheme();
  const dark = theme.palette.mode === 'dark';
  const ember = dark ? brand.ember : tones.ember[700];
  const markSx = inTitle
    ? {
        color: 'inherit',
        bgcolor: 'transparent',
        textDecoration: 'underline',
        textDecorationColor: ember,
        textDecorationThickness: 2,
        textUnderlineOffset: '4px',
      }
    : {
        color: dark ? brand.ember : tones.ember[900],
        bgcolor: dark ? alpha(brand.ember, 0.16) : tones.ember[100],
        boxShadow: `0 1px 0 ${dark ? alpha(brand.ember, 0.55) : tones.ember[400]}`,
        borderRadius: '2px',
        px: '1px',
        fontWeight: 600,
      };
  return (
    <>
      {segments.map((segment, index) =>
        segment.matched ? (
          <Box
            // Segments are positional, and their order never changes in place.
            // eslint-disable-next-line @eslint-react/no-array-index-key
            key={index}
            component="mark"
            sx={markSx}
          >
            {segment.text}
          </Box>
        ) : (
          // eslint-disable-next-line @eslint-react/no-array-index-key
          <span key={index}>{segment.text}</span>
        ),
      )}
    </>
  );
}

/** A value's segments, or the plain value as one unmatched run. */
export function segmentsOr(
  segments: SearchSegment[] | undefined,
  value: string,
): SearchSegment[] {
  return segments?.length ? segments : [{ text: value, matched: false }];
}
