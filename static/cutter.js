import { createViewer } from "./viewer.js";

const form = document.getElementById("controls");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const stampLink = document.getElementById("download-stamp");
const stampSize = document.getElementById("stamp-size");

// Show the stamp size picker only when the stamp is wanted.
form.querySelectorAll('input[name="make"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    stampSize.hidden = form.elements.make.value !== "both";
  });
});

function downloadName(response, fallback) {
  return /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || fallback;
}
const button = document.getElementById("build");

const viewer = createViewer(document.getElementById("viewer"));

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("error", isError);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  // Unticked checkboxes are left out of FormData, so send them explicitly.
  const body = new FormData(form);
  if (!body.get("mirror")) body.set("mirror", "");
  if (!body.get("quality")) body.set("quality", "standard");

  const wantStamp = body.get("make") === "both";
  const stampBody = new FormData(form);
  stampBody.delete("make");

  button.disabled = true;
  setStatus(wantStamp
    ? "Building cutter and stamp... standard detail can take a little while."
    : "Building cutter... standard detail can take a little while.");
  downloadLink.hidden = true;
  stampLink.hidden = true;

  try {
    const cutterRequest = fetch("/api/cutter", { method: "POST", body });
    const stampRequest = wantStamp ? fetch("/api/plate", { method: "POST", body: stampBody }) : null;
    const [response, stampResponse] = await Promise.all([cutterRequest, stampRequest]);

    if (!response.ok) {
      const problem = await response.json().catch(() => ({}));
      throw new Error(problem.error || `The server returned ${response.status}.`);
    }
    if (stampResponse && !stampResponse.ok) {
      const problem = await stampResponse.json().catch(() => ({}));
      throw new Error(problem.error || `The stamp failed with ${stampResponse.status}.`);
    }

    const stats = JSON.parse(response.headers.get("X-Cutter-Stats") || "{}");
    const url = URL.createObjectURL(await response.blob());

    viewer.show(url);

    downloadLink.href = url;
    downloadLink.download = downloadName(response, "cutter.stl");
    downloadLink.hidden = false;

    if (stampResponse) {
      const stampUrl = URL.createObjectURL(await stampResponse.blob());
      stampLink.href = stampUrl;
      stampLink.download = downloadName(stampResponse, "stamp.stl");
      stampLink.hidden = false;
    }

    statsEl.textContent =
      `${stats.target_w} mm wide, ${stats.height} mm tall. ` +
      `${stats.holes} hole(s), ${stats.stabilizers} stabilizer(s). ` +
      `${Number(stats.triangles).toLocaleString()} triangles.` +
      (stampResponse ? " The 3D preview shows the cutter; the stamp downloads separately." : "");
    setStatus("Done.");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});
