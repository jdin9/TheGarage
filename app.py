"""TheGarage: a local web app that builds texture roller STLs from SVG or PNG designs.

Run it with:  python3 app.py   then open http://127.0.0.1:5000
"""

import json
import os
import shutil
import tempfile

from flask import Flask, after_this_request, jsonify, request, send_file, send_from_directory

from cutter.cookie import build_cutter_stl, output_name as cutter_output_name
from plate.press import PlateError, build_plate_stl, output_name as plate_output_name
from roller.service import ValidationError, build_stl, output_name

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
ALLOWED_EXTENSIONS = {".svg", ".png"}

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit


def _float(form, name, default):
    raw = form.get(name)
    if raw is None or raw == "":
        return default
    return float(raw)


def _bool(form, name):
    return form.get(name, "").lower() in ("1", "true", "on", "yes")


def _options_from_form(form):
    length = form.get("length", "")
    return {
        "size": form.get("size", "large"),
        "fit": form.get("fit", "stretch"),
        "part": form.get("part", "bottom"),
        "mode": form.get("mode", "raised"),
        "quality": form.get("quality", "standard"),
        "diameter": _float(form, "diameter", 40.0),
        "length": float(length) if length else None,
        "edge": _float(form, "edge", 2.0),
        "core_wall": _float(form, "core_wall", 3.0),
        "relief": _float(form, "relief", 1.0),
        "margin": _float(form, "margin", 0.0),
        "mirror": _bool(form, "mirror"),
    }


@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    return send_from_directory(STATIC_DIR, filename)


@app.post("/api/render")
def render():
    upload = request.files.get("design")
    if upload is None or upload.filename == "":
        return jsonify(error="Choose an SVG or PNG design first."), 400

    ext = os.path.splitext(upload.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify(error="The design must be an .svg or .png file."), 400

    try:
        options = _options_from_form(request.form)
    except ValueError:
        return jsonify(error="One of the numbers isn't valid."), 400

    work_dir = tempfile.mkdtemp(prefix="garage_")

    @after_this_request
    def _cleanup(response):
        shutil.rmtree(work_dir, ignore_errors=True)
        return response

    design_path = os.path.join(work_dir, "design" + ext)
    out_path = os.path.join(work_dir, "roller.stl")
    upload.save(design_path)

    try:
        stats = build_stl(design_path, out_path, **options)
    except ValidationError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:  # show the real problem instead of a blank page
        return jsonify(error=f"Could not build the roller: {exc}"), 500

    name = output_name(upload.filename, size=options["size"], mode=options["mode"],
                       fit=options["fit"], part=options["part"])
    response = send_file(out_path, mimetype="model/stl", as_attachment=True, download_name=name)
    response.headers["X-Roller-Stats"] = json.dumps(stats)
    response.headers["Access-Control-Expose-Headers"] = "X-Roller-Stats"
    return response


def _plate_options_from_form(form):
    def text(name, default):
        return form.get(name, default)

    return {
        "plate_size": text("plate_size", "S"),
        "border_width": _float(form, "border_width", None),
        "clearance": _float(form, "clearance", 0.25),
        "floor_thickness": _float(form, "floor_thickness", 3.0),
        "corner_radius": _float(form, "corner_radius", 5.0),
        "stamp_height": _float(form, "stamp_height", 1.0),
        "logo_on": _bool(form, "logo_on"),
        "stamp_invert": _bool(form, "stamp_invert"),
        "no_stamp": _bool(form, "no_stamp"),
        "logo_scale": _float(form, "logo_scale", 0.2),
        "logo_number_depth": 0.4,
        "logo_word_depth": 0.6,
        "logo_x": _float(form, "logo_x", 0.0),
        "logo_y": _float(form, "logo_y", 0.0),
        "logo_preview": _bool(form, "logo_preview"),
        "text_on": _bool(form, "text_on"),
        "text_string": text("text_string", "4pottery.ca")[:40],
        "text_depth": 0.5,
        "resolution": _float(form, "resolution", 0.1),
        "mirror": _bool(form, "mirror"),
    }


@app.post("/api/plate")
def render_plate():
    upload = request.files.get("design")
    if upload is None or upload.filename == "":
        return jsonify(error="Choose an SVG or PNG design first."), 400

    ext = os.path.splitext(upload.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify(error="The design must be an .svg or .png file."), 400

    try:
        options = _plate_options_from_form(request.form)
    except ValueError:
        return jsonify(error="One of the numbers isn't valid."), 400

    # No stamp: a flat plate press (the raised height is zero, and the inverse is off).
    no_stamp = options.pop("no_stamp")
    if no_stamp:
        options["stamp_height"] = 0.0
        options["stamp_invert"] = False

    work_dir = tempfile.mkdtemp(prefix="garage_plate_")

    @after_this_request
    def _cleanup(response):
        shutil.rmtree(work_dir, ignore_errors=True)
        return response

    design_path = os.path.join(work_dir, "design" + ext)
    out_path = os.path.join(work_dir, "plate.stl")
    upload.save(design_path)

    try:
        stats = build_plate_stl(design_path, out_path, **options)
    except PlateError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=f"Could not build the plate: {exc}"), 500

    name = plate_output_name(upload.filename, plate_size=options["plate_size"],
                             stamp_invert=options["stamp_invert"], flat=no_stamp)
    response = send_file(out_path, mimetype="model/stl", as_attachment=True, download_name=name)
    response.headers["X-Plate-Stats"] = json.dumps(stats)
    response.headers["Access-Control-Expose-Headers"] = "X-Plate-Stats"
    return response


def _cutter_options_from_form(form):
    return {
        "target_w": _float(form, "target_w", 80.0),
        "wall": _float(form, "wall", 1.2),
        "edge": _float(form, "edge", 0.4),
        "blade_h": _float(form, "blade_h", 20.0),
        "bevel_h": _float(form, "bevel_h", 6.0),
        "grip_h": _float(form, "grip_h", 5.0),
        "grip_out": _float(form, "grip_out", 3.0),
        "stab_w": _float(form, "stab_w", 3.0),
        "stab_h": _float(form, "stab_h", 2.0),
        "extra_stabilizers": int(_float(form, "extra_stabilizers", 0)),
        "quality": form.get("quality", "standard"),
        "mirror": _bool(form, "mirror"),
        "stamp": form.get("make", "cutter") == "both",
        "stamp_floor": _float(form, "stamp_floor", 3.0),
        "stamp_height": _float(form, "stamp_height", 2.0),
        "clearance": _float(form, "clearance", 0.25),
        "stamp_invert": _bool(form, "stamp_invert"),
    }


@app.post("/api/cutter")
def render_cutter():
    upload = request.files.get("design")
    if upload is None or upload.filename == "":
        return jsonify(error="Choose an SVG or PNG design first."), 400

    ext = os.path.splitext(upload.filename)[1].lower()
    if ext != ".png":
        return jsonify(error="The cookie cutter takes PNG designs for now."), 400

    try:
        options = _cutter_options_from_form(request.form)
    except ValueError:
        return jsonify(error="One of the numbers isn't valid."), 400

    work_dir = tempfile.mkdtemp(prefix="garage_cutter_")

    @after_this_request
    def _cleanup(response):
        shutil.rmtree(work_dir, ignore_errors=True)
        return response

    design_path = os.path.join(work_dir, "design" + ext)
    out_path = os.path.join(work_dir, "cutter.stl")
    upload.save(design_path)

    try:
        stats = build_cutter_stl(design_path, out_path, **options)
    except PlateError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as exc:
        return jsonify(error=f"Could not build the cutter: {exc}"), 500

    name = cutter_output_name(upload.filename, target_w=options["target_w"],
                              stamp=options["stamp"], stamp_invert=options["stamp_invert"])
    response = send_file(out_path, mimetype="model/stl", as_attachment=True, download_name=name)
    response.headers["X-Cutter-Stats"] = json.dumps(stats)
    response.headers["Access-Control-Expose-Headers"] = "X-Cutter-Stats"
    return response


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
