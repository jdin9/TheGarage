import { createViewer } from "./viewer.js";
import { startProgress, timingKey } from "./progress.js";

const form = document.getElementById("controls");
const partSelect = document.getElementById("part");
const partRow = document.getElementById("part-row");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const button = document.getElementById("build");

const viewer = createViewer(document.getElementById("viewer"));

// ---- controls --------------------------------------------------------------

function syncPartVisibility() {
  const cropping = form.elements["fit"].value === "crop";
  partRow.hidden = !cropping;
  partSelect.disabled = !cropping;
}

form.elements["fit"].forEach((input) => input.addEventListener("change", syncPartVisibility));
syncPartVisibility();

// ---- building --------------------------------------------------------------

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  const body = new FormData(form);
  if (!body.get("mirror")) body.set("mirror", "");

  button.disabled = true;
  const run = startProgress(statusEl, { key: timingKey("roller", body), fallback: 25 });
  downloadLink.hidden = true;

  try {
    const response = await fetch("/api/render", { method: "POST", body });

    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw new Error(problem.error || `The server returned ${response.status}.`);
    }

    const stats = JSON.parse(response.headers.get("X-Roller-Stats") || "{}");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);

    viewer.show(url);

    const filename = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1]
      || "roller.stl";
    downloadLink.href = url;
    downloadLink.download = filename;
    downloadLink.hidden = false;

    const fitText = stats.fit === "crop" ? `cropped (${stats.part})` : "stretched";
    statsEl.textContent =
      `${stats.length_mm} mm long, ${stats.diameter_mm} mm across, ${stats.mode}, ${fitText}. ` +
      `${Number(stats.triangles).toLocaleString()} triangles.`;
    run.finish("Done.");
  } catch (error) {
    run.fail(error.message);
  } finally {
    button.disabled = false;
  }
});
