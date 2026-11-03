# Website logo and icons

The mark combines a speech bubble with three waveform bars. It represents call
analysis and uses the dashboard teal (`#0b7d83`) with white (`#ffffff`). The
horizontal logo uses the existing ink (`#10212b`) and Onest lettering converted
to paths. It has no external font or image dependencies.

All production files are in `src/call_analytics/web_static/assets/brand/`:

| File | Use |
| --- | --- |
| `logo.svg` | Scalable website mark with a transparent background |
| `logo-horizontal.svg` | Standalone logo with the name and service description |
| `logo.png` | Transparent 512 × 512 raster export |
| `favicon.svg` | Small-size SVG with adjusted waveform spacing |
| `favicon.ico` | Browser fallback with 16, 32 and 48 pixel frames |
| `favicon-32.png` | Standalone 32 × 32 PNG icon |
| `apple-touch-icon.png` | 180 × 180 icon on the dashboard paper background |

The dashboard loads the mark and browser icons from `/assets/brand/`. The header
keeps its existing text next to a decorative image (`alt=""`). The standalone
horizontal SVG includes its own accessible title. Keep the current proportions
and use the small-size icon for favicons. The intended minimum size of the mark
in page content is 32 CSS pixels; the header displays it at 3rem.

The SVG files are the editable masters. Refresh raster exports after changing
their geometry. The PNG logo and ICO use transparency; the Apple icon uses
`#f9fbfb` as its background.

The matching editable components are maintained in the existing
[MFC · main Figma UI Kit](https://www.figma.com/design/QZSHiUSRY1trp6IOXHZllt?node-id=74-373):
`Brand / Mark`, `Brand / Favicon` and `Brand / Horizontal`. Screen logos are
instances of `Brand / Mark`. The file retains its UI Kit and Screens pages.
