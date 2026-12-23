/** The attributes every inline SVG icon shares: a 24px grid, drawn in the text colour, hidden from screen readers. */
export const iconProps = (size: 12 | 16 | 18 | 20) =>
  ({
    viewBox: '0 0 24 24',
    width: size,
    height: size,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round',
    strokeLinejoin: 'round',
    'aria-hidden': true,
    focusable: 'false',
  }) as const
