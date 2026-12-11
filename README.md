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

## Sign-in (shared with The Mudroom)

People sign in once, on The Mudroom, and The Garage signs them in through it
(`garage_auth.py`). It only turns on when `SUPABASE_URL` is set, so running it on
your own computer works without signing in. On the server, set:

- `SUPABASE_URL`: The Mudroom's Supabase project URL
- `SUPABASE_SECRET_KEY`: its secret key (Supabase: Project Settings → API Keys)
- `SECRET_KEY`: any long random text, used to sign The Garage's cookie
- `GARAGE_OPEN_TO`: `admins` (default, only The Mudroom's admins get in) or `everyone`
- `MUDROOM_URL`: only if it isn't https://mudroom.4pottery.ca

On Railway it refuses to run without these, so it's never open by accident.
