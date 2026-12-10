# TheGarage

A local web app for building texture rollers. Upload an SVG or PNG design, pick the
size, fit and style, and see a 3D preview of the roller before you print it.

The roller code lives in `roller/` (the command-line script `svg_to_roller.py` is
included unchanged). The web app wraps it in `app.py` and the page in `static/`.

## Setup

```
python3 -m pip install -r requirements.txt
```

## Run

```
python3 app.py
```

Then open http://127.0.0.1:5000 in your browser.

## Options

- **Size:** 1 inch, 2 inch or large (150 mm).
- **Fit:** *Stretch* squeezes the whole design onto the roller. *Crop* keeps the design at
  full scale and shows the bottom, middle or top part of it.
- **Style:** *Raised* sticks the design out of a flat roller. *Cut in* carves it into one.
- **Quality:** draft, standard or fine. Fine files are much larger and slower to build.

Downloads are named with every option, so different versions never overwrite each other.
