import { createViewer } from "./viewer.js";
import { startProgress, timingKey } from "./progress.js";

const UPLOAD_CHOICE = "__upload__";
const form = document.getElementById("controls");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const button = document.getElementById("build");
const fontInput = document.getElementById("font");
const fontGrid = document.getElementById("font-grid");
const fontFileRow = document.getElementById("font-file-row");
const fontFile = document.getElementById("font_file");

// Each preset is drawn in its own typeface (loaded from Google Fonts in stamps.html),
// so people can see what the letters look like before they choose.
const PRESETS = [
  { name: "Poppins Bold", css: '"Poppins", sans-serif', weight: 700 },
  { name: "Tinos Bold", css: '"Tinos", serif', weight: 700 },
  { name: "Great Vibes", css: '"Great Vibes", cursive', weight: 400 },
  { name: "Bungee", css: '"Bungee", sans-serif', weight: 400 },
  { name: "Sigmar One", css: '"Sigmar One", sans-serif', weight: 400 },
  { name: "Sancreek", css: '"Sancreek", serif', weight: 400 },
  { name: "Pirata One", css: '"Pirata One", serif', weight: 400 },
];
const SAMPLE = "ABC 123";

function makeTile({ value, label, css, weight, sample }) {
  const tile = document.createElement("button");
  tile.type = "button";
  tile.className = "font-tile";
  tile.setAttribute("role", "radio");
  tile.dataset.value = value;
  tile.innerHTML =
    `<span class="font-sample"></span><span class="font-name"></span>`;
  const sampleEl = tile.querySelector(".font-sample");
  sampleEl.textContent = sample || SAMPLE;
  if (css) {
    sampleEl.style.fontFamily = css;
    sampleEl.style.fontWeight = weight;
  }
  tile.querySelector(".font-name").textContent = label;
  tile.addEventListener("click", () => choose(value));
  return tile;
}

function choose(value) {
  fontInput.value = value;
  for (const tile of fontGrid.querySelectorAll(".font-tile")) {
    const selected = tile.dataset.value === value;
    tile.setAttribute("aria-checked", selected ? "true" : "false");
    tile.classList.toggle("selected", selected);
  }
  syncFontFile();
}

for (const preset of PRESETS) {
  fontGrid.append(makeTile({ value: preset.name, label: preset.name, css: preset.css, weight: preset.weight }));
}
fontGrid.append(makeTile({ value: UPLOAD_CHOICE, label: "My own font (.ttf or .otf)", sample: "Your font" }));

// The font file box only shows when the user chooses to upload a font.
// When a file is picked, its own tile previews it.
function syncFontFile() {
  const uploading = fontInput.value === UPLOAD_CHOICE;
  fontFileRow.hidden = !uploading;
  fontFile.required = uploading;
}

fontFile.addEventListener("change", async () => {
  const file = fontFile.files[0];
  if (!file) return;
  try {
    const family = `UploadedPreview${Date.now()}`;
    const bytes = await file.arrayBuffer();
    const face = new FontFace(family, bytes);
    await face.load();
    document.fonts.add(face);
    const tile = fontGrid.querySelector(`[data-value="${UPLOAD_CHOICE}"] .font-sample`);
    if (tile) {
      tile.style.fontFamily = `"${family}"`;
      tile.style.fontWeight = "400";
      tile.textContent = SAMPLE;
    }
  } catch {
    // The browser couldn't read this file. The server will report the problem when you build.
  }
});

choose(fontInput.value);

function downloadName(response, fallback) {
  return /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || fallback;
}

const viewer = createViewer(document.getElementById("viewer"));

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  // Unticked checkboxes are left out of FormData, so send them explicitly.
  const body = new FormData(form);
  for (const name of ["top_label", "side_logo"]) {
    if (!body.get(name)) body.set(name, "");
  }
  if (!body.get("quality")) body.set("quality", "standard");
  if (!body.get("view")) body.set("view", "Print plate");

  button.disabled = true;
  const run = startProgress(statusEl, { key: timingKey("stamps", body), fallback: 15 });
  downloadLink.hidden = true;

  try {
    const response = await fetch("/api/stamps", { method: "POST", body });

    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw new Error(problem.error || `The server returned ${response.status}.`);
    }

    const stats = JSON.parse(response.headers.get("X-Stamps-Stats") || "{}");
    const url = URL.createObjectURL(await response.blob());

    viewer.show(url);

    downloadLink.href = url;
    downloadLink.download = downloadName(response, "stamps.stl");
    downloadLink.hidden = false;

    const skipped = stats.skipped && stats.skipped.length
      ? ` Skipped (not in this font): ${stats.skipped.join(" ")}.` : "";
    statsEl.textContent =
      `${stats.blocks} block(s) in ${stats.font}, ${stats.size_mm} mm letters, ` +
      `${stats.block_height_mm} mm tall. ` +
      `${Number(stats.triangles).toLocaleString()} triangles.` + skipped;
    run.finish("Done.");
  } catch (error) {
    run.fail(error.message);
  } finally {
    button.disabled = false;
  }
});
