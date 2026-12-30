import { useRef } from 'react';
import { Box, IconButton, Typography } from '@mui/material';
import Close from '@mui/icons-material/Close';

/** How far up the sheet is: a strip, half the graph, or nearly all of it. */
export type SheetStop = 'peek' | 'half' | 'full';

/** Height of the strip, which the chart is kept clear of. */
export const SHEET_PEEK = 72;
const HEIGHTS: Record<SheetStop, string> = {
  peek: `${SHEET_PEEK}px`,
  half: '55%',
  full: 'calc(100% - 12px)',
};
/** Movement under this many pixels is a tap. */
const TAP = 6;
/** How far ahead, in milliseconds, a flick carries the sheet. */
const FLICK_MS = 160;

/** Where a sheet let go at `height` settles; null when it is swiped away. */
export function settle(height: number, available: number): SheetStop | null {
  if (height < SHEET_PEEK * 0.6) return null;
  const stops: Array<[SheetStop, number]> = [
    ['peek', SHEET_PEEK],
    ['half', available * 0.55],
    ['full', available - 12],
  ];
  return stops.reduce((best, stop) =>
    Math.abs(stop[1] - height) < Math.abs(best[1] - height) ? stop : best,
  )[0];
}

interface Drag {
  startY: number;
  startHeight: number;
  height: number;
  /** Pixels a millisecond, upwards. */
  speed: number;
  y: number;
  time: number;
  moved: boolean;
}

/**
 * The details of what is selected, over the foot of the graph. Its header drags
 * or taps open and swipes away; its parent has to be positioned.
 */
export default function GraphDetailSheet({
  title,
  summary,
  stop,
  onStop,
  onClose,
  children,
}: {
  title: string;
  summary: string;
  stop: SheetStop;
  onStop: (stop: SheetStop) => void;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const sheetRef = useRef<HTMLElement>(null);
  const dragRef = useRef<Drag | null>(null);
  const draggedRef = useRef(false);
  const available = () => sheetRef.current?.parentElement?.clientHeight ?? 0;

  // The height follows the finger directly; the stop takes over on release.
  const release = () => {
    const sheet = sheetRef.current;
    if (sheet) {
      sheet.style.height = '';
      sheet.style.transition = '';
    }
    dragRef.current = null;
  };
  const onPointerDown = (event: React.PointerEvent<HTMLElement>) => {
    if (!event.isPrimary || event.button !== 0 || !sheetRef.current) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    const height = sheetRef.current.offsetHeight;
    draggedRef.current = false;
    dragRef.current = {
      startY: event.clientY,
      startHeight: height,
      height,
      speed: 0,
      y: event.clientY,
      time: event.timeStamp,
      moved: false,
    };
  };
  const onPointerMove = (event: React.PointerEvent<HTMLElement>) => {
    const drag = dragRef.current;
    const sheet = sheetRef.current;
    if (!drag || !sheet) return;
    const up = drag.startY - event.clientY;
    if (!drag.moved && Math.abs(up) < TAP) return;
    drag.moved = true;
    draggedRef.current = true;
    const elapsed = Math.max(event.timeStamp - drag.time, 1);
    drag.speed = (drag.y - event.clientY) / elapsed;
    drag.y = event.clientY;
    drag.time = event.timeStamp;
    drag.height = Math.max(
      0,
      Math.min(available() - 12, drag.startHeight + up),
    );
    sheet.style.transition = 'none';
    sheet.style.height = `${drag.height}px`;
  };
  const onPointerUp = (event: React.PointerEvent<HTMLElement>) => {
    const drag = dragRef.current;
    release();
    if (!drag?.moved) return;
    // A finger that came to rest before letting go is not a flick.
    const speed = event.timeStamp - drag.time > 80 ? 0 : drag.speed;
    const next = settle(drag.height + speed * FLICK_MS, available());
    if (next) onStop(next);
    else onClose();
  };
  const onClick = (event: React.MouseEvent) => {
    // The click that ends a drag; one from the keyboard has no detail.
    if (draggedRef.current && event.detail > 0) return;
    onStop(stop === 'peek' ? 'half' : 'peek');
  };

  return (
    <Box
      component="aside"
      aria-label="Details"
      ref={sheetRef}
      sx={{
        bgcolor: 'background.paper',
        borderColor: 'divider',
        borderRadius: '12px 12px 0 0',
        borderStyle: 'solid',
        borderWidth: '1px 0 0',
        bottom: 0,
        boxShadow: 8,
        display: 'flex',
        flexDirection: 'column',
        height: HEIGHTS[stop],
        left: 0,
        overflow: 'hidden',
        position: 'absolute',
        right: 0,
        zIndex: 7,
        '@media (prefers-reduced-motion: no-preference)': {
          animation: 'graph-sheet 240ms cubic-bezier(0.16, 1, 0.3, 1)',
          transition: 'height 240ms cubic-bezier(0.16, 1, 0.3, 1)',
        },
        '@keyframes graph-sheet': {
          from: { transform: 'translateY(100%)' },
        },
      }}
    >
      <Box
        sx={{
          alignItems: 'center',
          display: 'flex',
          flexShrink: 0,
          gap: 1,
          height: SHEET_PEEK - 1,
          pl: 2,
          position: 'relative',
          pr: 0.5,
          pt: 1,
        }}
      >
        <Box
          component="button"
          type="button"
          aria-expanded={stop !== 'peek'}
          aria-label={stop === 'peek' ? 'Show details' : 'Hide details'}
          onClick={onClick}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={release}
          sx={{
            bgcolor: 'transparent',
            border: 0,
            cursor: 'grab',
            inset: 0,
            p: 0,
            position: 'absolute',
            touchAction: 'none',
            '&:active': { cursor: 'grabbing' },
            '&:focus-visible': {
              outline: '2px solid',
              outlineColor: 'primary.main',
              outlineOffset: -4,
            },
            // The grip.
            '&::before': {
              bgcolor: 'text.secondary',
              borderRadius: 2,
              content: '""',
              height: 4,
              left: 'calc(50% - 16px)',
              opacity: 0.6,
              position: 'absolute',
              top: 7,
              width: 32,
            },
          }}
        />
        <Box sx={{ flex: 1, minWidth: 0, pointerEvents: 'none' }}>
          <Typography variant="h5" component="h4" noWrap>
            {title}
          </Typography>
          <Typography
            variant="caption"
            component="p"
            noWrap
            sx={{ color: 'text.secondary' }}
          >
            {summary}
          </Typography>
        </Box>
        <IconButton
          aria-label="Close details"
          onClick={onClose}
          sx={{ flexShrink: 0, height: 44, width: 44 }}
        >
          <Close fontSize="small" />
        </IconButton>
      </Box>
      <Box
        inert={stop === 'peek'}
        sx={{
          flex: 1,
          minHeight: 0,
          overflow: 'auto',
          overscrollBehavior: 'contain',
          pb: 2,
          pt: 0.5,
          px: 2,
        }}
      >
        {children}
      </Box>
    </Box>
  );
}
