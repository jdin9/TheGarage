import { createViewer } from "./viewer.js";

const form = document.getElementById("controls");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const button = document.getElementById("build");

const viewer = createViewer(document.getElementById("viewer"));

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("error", isError);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  // Checkboxes that are unticked are left out of FormData, so send them explicitly.
  const body = new FormData(form);
  for (const name of ["logo_on", "logo_preview", "text_on", "mirror", "stamp_invert", "no_stamp"]) {
    if (!body.get(name)) body.set(name, "");
  }
  if (!body.get("plate_size")) body.set("plate_size", "S");
  if (!body.get("resolution")) body.set("resolution", "0.1");

  button.disabled = true;
  setStatus("Building plate... large plates can take a little while.");
  downloadLink.hidden = true;

  try {
    const response = await fetch("/api/plate", { method: "POST", body });

    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw new Error(problem.error || `The server returned ${response.status}.`);
    }

    const stats = JSON.parse(response.headers.get("X-Plate-Stats") || "{}");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);

    viewer.show(url);

    const filename = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1]
      || "plate.stl";
    downloadLink.href = url;
    downloadLink.download = filename;
    downloadLink.hidden = false;

    statsEl.textContent =
      `${stats.plate_size} plate, ${stats.outer_mm} mm square footprint. ` +
      `Stamp area ${stats.stamp_area_mm2} mm². ` +
      `${Number(stats.triangles).toLocaleString()} triangles.`;
    setStatus("Done.");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});
