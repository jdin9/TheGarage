import { createViewer } from "./viewer.js";

const UPLOAD_CHOICE = "__upload__";
const form = document.getElementById("controls");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const button = document.getElementById("build");
const fontSelect = document.getElementById("font");
const fontFileRow = document.getElementById("font-file-row");
const fontFile = document.getElementById("font_file");

// The font file box only shows when the user chooses to upload a font.
function syncFontFile() {
  const uploading = fontSelect.value === UPLOAD_CHOICE;
  fontFileRow.hidden = !uploading;
  fontFile.required = uploading;
}
fontSelect.addEventListener("change", syncFontFile);
syncFontFile();

function downloadName(response, fallback) {
  return /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || fallback;
}

const viewer = createViewer(document.getElementById("viewer"));

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("error", isError);
}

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
  setStatus("Building the stamps... standard detail can take a little while.");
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
    setStatus("Done.");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});
