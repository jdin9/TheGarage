# TheGarage: project notes for Claude

## What this is
A web app that builds texture roller STL files for clay pottery. The user uploads an SVG or
PNG design, picks options in the browser, previews the roller in 3D, and downloads the STL to
print. The roller is 40 mm across, with a hollow core. The design wraps once around it.

## Layout
- `garage_auth.py`: sign-in shared with The Mudroom (same Supabase accounts). `/auth/start` sends
  people to The Mudroom's `/auth/handoff` with a random state kept in The Garage's own cookie
  (`garage_session`); `/auth/callback` swaps the one-time code + state for the user with the
  Supabase function `redeem_login_handoff` (secret key, server only). A gate on every request:
  signed out → sign in (API: 401), not allowed yet → "Coming soon" (`GARAGE_OPEN_TO`, default
  admins). Off when `SUPABASE_URL` is unset (local use), but refuses to run open on Railway.
  The cookie is never shared with the Shopify store on 4pottery.ca. `static/account.js` shows who
  is signed in in the menu.
- `app.py`: Flask server. `GET /` is the home page. `POST /api/render` builds a roller STL,
  `POST /api/plate` builds a plate press STL.
- `roller/svg_to_roller.py`: the original command-line script, copied unchanged. The
  geometry lives here (rasterizing, relief, mesh, STL writing).
- `roller/service.py`: `build_stl(...)` runs the roller pipeline with keyword arguments, and
  `output_name(...)` builds the download filename. Edit this when you add roller options.
- `plate/press.py`: the plate press builder, a Python port of the OpenSCAD PlatePress file.
  It builds a height map and turns it into a closed mesh (no OpenSCAD needed).
- `stamps/builder.py`: the interlocking alphabet stamp builder (`build_stamps_stl`), a port of the
  OpenSCAD file. `stamps/fonts.py` loads the preloaded fonts (`fonts.json`, made by
  `stamps/convert_fonts.py` from the OpenSCAD font data) and uploaded .ttf/.otf files.
- `cutter/cookie.py`: the cookie cutter builder (`build_cutter_stl`). It reads the design with
  the plate press's loader, builds smooth 2D outlines layer by layer, and joins them into walls
  and caps (no voxels, no marching cubes).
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
- The website is straight text (letters are rigidly rotated, never warped). Its baseline runs
  parallel to the inner outline at its spot. It is kept upright, so spots that would read
  upside down are skipped. It shrinks until it fits.

## Cookie cutter rules
- Each layer (0.25 mm apart) is a smooth 2D field, and its outlines come from `find_contours`.
  Outlines are matched to the next layer by distance, resampled to the same point count, and
  joined with `_stitch`. The top and bottom bands are joined with `_zip_loops`, which pairs each
  outer outline with its inner edge (`_pair_caps`, mean distance under `max(grip_out, wall, edge)
  + 2`). Matching by geometry (not by distance from the cut line) is what keeps eyes and mouths
  from swapping. Closed: heart.stl volume matches within 2%.
- The blade follows the outline, and holes get their own cut wall too. The inner wall stays at
  `wall` from the cut line. The outer wall bevels in straight to the bottom, so the cutting
  edge (`edge` thick) sits on the inside. This matches the OpenSCAD reference (heart.stl).
- The grip sits on top, but only sticks out past the outside outline. It never covers a hole, so
  anything stuck in a hole can be poked out.
- Each hole gets one straight stabilizer (`stab_w` wide, top `stab_h` of the blade and grip). It
  runs from the outer wall, through the dough, across the hole, and out the other side. Only lines
  that stay inside the design with their full width are accepted.
- `extra_stabilizers` (0 to 2) adds bars across the widest part, for designs without holes.
- "Cookie cutter + stamp" on cutter.html: the design becomes a stamp. Its outline is the base
  plate (`_stamp_triangles`), and the design's inner shapes (its holes) are raised on it. The
  cutter goes round the outline with room for the stamp (`clearance` + one 0.2 mm pixel), and
  the cutter has no holes. Both pieces go in one STL, as separate closed bodies. The stamp
  base sits flush with the blade top, inside the cutter. Extra stabilizers can't be used with
  the stamp. The stamp is a smooth solid (`_stamp_triangles`: smooth distance fields, marching
  cubes on the grid of the chosen quality, 0.2 or 0.1 mm, with the z grid offset half a step so the
  flat faces fall between grid levels; otherwise the raised edges come out stair-stepped). Standard
  stamps are large: about 127 MB for the face test, 41 MB at quick. Default raised height is
  2 mm. Gap to the cutter is about 0.2 to 0.4 mm.
- Print orientation (cutter and stamp): the cutter's top (grip) lies on the build plate, so the
  blade edge points up. The stamp keeps its own frame (base bottom at z = 0, raised shapes up), so
  its base is flush with the cutter's top on the plate. The logo ("4" and "POTTERY") is cut 0.2 mm
  deep into the back of the stamp (`BACK_LOGO_MM` 22, mirrored so it reads from below).
- PNG designs only for now. The 2D shape is sampled at 0.2 mm (quick) or 0.1 mm (standard) per
  pixel. Edges thinner than about 0.3 mm don't hold a clean edge, so `edge` must be at least 0.3.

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
- Hosting: going on Railway at garage.4pottery.ca (whole Flask app, Procfile).
- Selling (planned): the preview must look exactly like the real file but must not be the
  printable file; the real file is built and released only once paid. Checkout goes through the
  Shopify cart (Basic plan, store at 4pottery.ca). A per-design commercial licence lets people sell
  the tools they make from the files (not needed to sell pottery made with them).
- Old hosting note: the STL for a large roller is about 35 MB. A serverless host with a small response
  limit (for example Vercel's 4.5 MB function response limit) cannot return it directly.
  Either host the Flask app on a server that doesn't have that limit, or change the app to
  store results in object storage and return a link.
- The three.js preview loads from a CDN, so it needs internet access.
- Tested by the user locally: PNG and SVG uploads both work, and the 3D preview renders.
- Plate press: tested here with PNG only (the SVG path uses the same loader as the roller).
  Not yet tested by the user.
- Plate press mesher: rectangles are fan-triangulated from their centres, edges are split at
  shared corners, and checkerboard or three-height corners are levelled (`_remove_pinches`,
  at most one pixel). Closed on all tested plates.
- Interlocking alphabet stamps: letter height 3 to 30 mm. Above 10 mm the grid step grows with the
  letter (`grid_step`: same detail per letter), otherwise a 30 mm alphabet was 1.9 GB and 7.6 GB of
  memory. Blocks are written to the STL one at a time (`_StlWriter`). Measured: 30 mm A to Z is
  433 MB standard / 193 MB quick, about 20 s, under 1 GB of memory. Railway needs about 2 GB of
  memory for this (the trial's 0.5 GB gave 502s).
- Interlocking alphabet stamps: built and on the home page. Uploaded fonts are traced with PIL and
  scikit-image, so the font must be a .ttf or .otf of at most 10 MB. Font licences are the
  user's responsibility (the page says so). Standard blocks are about 6 MB each.
