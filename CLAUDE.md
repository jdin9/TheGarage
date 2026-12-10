# TheGarage: project notes for Claude

## What this is
A web app that builds texture roller STL files for clay pottery. The user uploads an SVG or
PNG design, picks options in the browser, previews the roller in 3D, and downloads the STL to
print. The roller is 40 mm across, with a hollow core. The design wraps once around it.

## Layout
- `app.py`: Flask server. `GET /` is the home page. `POST /api/render` builds a roller STL,
  `POST /api/plate` builds a plate press STL.
- `roller/svg_to_roller.py`: the original command-line script, copied unchanged. The
  geometry lives here (rasterizing, relief, mesh, STL writing).
- `roller/service.py`: `build_stl(...)` runs the roller pipeline with keyword arguments, and
  `output_name(...)` builds the download filename. Edit this when you add roller options.
- `plate/press.py`: the plate press builder, a Python port of the OpenSCAD PlatePress file.
  It builds a height map and turns it into a closed mesh (no OpenSCAD needed).
- `static/index.html`: home page with a card for each tool. Cards for cookie cutter and
  stamps are placeholders.
- `static/roller.html` + `roller.js`: the texture roller page.
- `static/plate.html` + `plate.js`: the plate press page.
- `static/viewer.js`: shared three.js STL preview used by both pages.
- `static/style.css`: shared styles.

## Options (must stay in sync across service.py, app.py and index.html)
- `size`: test (25.4 mm), small (50.8 mm), large (150 mm). The roller length.
- `fit`: stretch (squeeze the whole design onto the roller) or crop (full scale, one window).
- `part`: bottom, middle or top. Only used when cropping. Default bottom.
- `mode`: raised (design sticks out of a flat roller) or cut (design is carved in).
- `quality`: draft (360 around, 2/mm), standard (720, 3/mm), fine (1080, 4/mm).
- `relief`, `edge`, `core_wall`, `diameter`, `margin`, `mirror`.

## Plate press rules
- Plate sizes are square outer footprints: XL 300, L 240, M 200, S 160 mm. Border widths:
  30, 25, 20, 15 mm. The plate follows the shape's outline, so it is not a square.
- The design's outline is the pad. Its holes are raised as a stamp (`stamp_height` above the
  floor). The border ring is separated from the pad by `clearance`.
- The logo ("4" and "POTTERY") is centred on the shape's balance point and cut into the top.
  The label is cut below it. The font is the system bold font if found, otherwise Pillow's
  default, so it won't match OpenSCAD's Liberation Sans exactly.
- Resolution is in mm per pixel (0.2 quick, 0.1 standard, 0.05 fine). Heights are stored as
  thousandths of a mm, and the mesh volume matches the height map exactly (checked).
- Border width is adjustable (`border_width` form field, blank = default per size). The
  website text scales with the border, capped at 20 mm (2 cm).
- If the design has holes, the logo is not drawn. Only the website goes in the border. With
  no design, the logo and website sit on the base.
- The website is straight, unrotated text. It is placed in the flattest spot of the ring (a
  horizontal box fully inside the ring, with the most clearance from the shape) and shrinks
  until it fits.

## Design rules that matter
- Crop keeps the design at full scale on a 150 mm page. Stretch fits the whole design to the
  roller length. The page for the design is always 119.4 mm around (circumference at the
  base radius) by the page length.
- The ends are rounded over the full length. There are no flanges. The base surface stays at
  a single radius.
- The relief rows must line up exactly with the mesh rings (`build_triangles` uses the same
  z grid as `_coverage_from_canvas`). A mismatch shows up as horizontal streaks.
- Each output filename includes every option, so versions never overwrite each other.

## Running and checking
- `python3 -m pip install -r requirements.txt`, then `python3 app.py`, then open
  http://127.0.0.1:5000.
- Quick route check without a browser: use Flask's test client (`app.app.test_client()`).
- The Python code needs `svgelements` for SVG input (it is in requirements.txt). PNG input works without it.

## Open items
- Hosting: the STL for a large roller is about 35 MB. A serverless host with a small response
  limit (for example Vercel's 4.5 MB function response limit) cannot return it directly.
  Either host the Flask app on a server that doesn't have that limit, or change the app to
  store results in object storage and return a link.
- The three.js preview loads from a CDN, so it needs internet access.
- Tested by the user locally: PNG and SVG uploads both work, and the 3D preview renders.
- Plate press: tested here with PNG only (the SVG path uses the same loader as the roller).
  Not yet tested by the user.
- Planned: cookie cutter builder and interlocking letter/number stamp builder (home page
  placeholders).
