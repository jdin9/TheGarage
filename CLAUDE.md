# TheGarage: project notes for Claude

## What this is
A web app that builds texture roller STL files for clay pottery. The user uploads an SVG or
PNG design, picks options in the browser, previews the roller in 3D, and downloads the STL to
print. The roller is 40 mm across, with a hollow core. The design wraps once around it.

## Layout
- `app.py`: Flask server. `GET /` serves the page, `POST /api/render` builds the STL.
- `roller/svg_to_roller.py`: the original command-line script, copied unchanged. The
  geometry lives here (rasterizing, relief, mesh, STL writing).
- `roller/service.py`: `build_stl(...)` runs the same pipeline with keyword arguments, and
  `output_name(...)` builds the download filename. Edit this when you add options.
- `static/index.html`, `static/app.js`, `static/style.css`: the page, the three.js preview and
  the form.

## Options (must stay in sync across service.py, app.py and index.html)
- `size`: test (25.4 mm), small (50.8 mm), large (150 mm). The roller length.
- `fit`: stretch (squeeze the whole design onto the roller) or crop (full scale, one window).
- `part`: bottom, middle or top. Only used when cropping. Default bottom.
- `mode`: raised (design sticks out of a flat roller) or cut (design is carved in).
- `quality`: draft (360 around, 2/mm), standard (720, 3/mm), fine (1080, 4/mm).
- `relief`, `edge`, `core_wall`, `diameter`, `margin`, `mirror`.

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
- Tested by the user locally: PNG and SVG uploads both work.
- Not yet confirmed: whether the 3D preview renders in the browser.
