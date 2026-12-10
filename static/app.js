import * as THREE from "three";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const form = document.getElementById("controls");
const partSelect = document.getElementById("part");
const partRow = document.getElementById("part-row");
const statusEl = document.getElementById("status");
const statsEl = document.getElementById("stats");
const downloadLink = document.getElementById("download");
const button = document.getElementById("build");

// ---- 3D viewer -------------------------------------------------------------

const viewer = document.getElementById("viewer");
const scene = new THREE.Scene();
scene.background = new THREE.Color(0xf4f2ee);

const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 2000);
camera.position.set(0, 0, 220);

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(window.devicePixelRatio);
viewer.appendChild(renderer.domElement);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.2);
sun.position.set(80, 120, 160);
scene.add(sun);

const material = new THREE.MeshStandardMaterial({ color: 0xbfc4c9, roughness: 0.55, metalness: 0.05 });
let currentMesh = null;

function resizeViewer() {
  const width = viewer.clientWidth;
  const height = viewer.clientHeight;
  renderer.setSize(width, height);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", resizeViewer);
resizeViewer();

function animate() {
  controls.update();
  renderer.render(scene, camera);
  requestAnimationFrame(animate);
}
animate();

const loader = new STLLoader();

function showStl(url) {
  loader.load(url, (geometry) => {
    geometry.computeVertexNormals();
    geometry.center();

    if (currentMesh) {
      scene.remove(currentMesh);
      currentMesh.geometry.dispose();
    }

    currentMesh = new THREE.Mesh(geometry, material);
    // STL files are Z-up; stand the roller up so it reads like the real object.
    currentMesh.rotation.x = -Math.PI / 2;
    scene.add(currentMesh);

    const box = new THREE.Box3().setFromObject(currentMesh);
    const size = box.getSize(new THREE.Vector3());
    const span = Math.max(size.x, size.y, size.z);
    camera.position.set(0, -span * 0.25, span * 1.5);
    controls.target.set(0, 0, 0);
    controls.update();
  });
}

// ---- controls --------------------------------------------------------------

function syncPartVisibility() {
  const cropping = form.elements["fit"].value === "crop";
  partRow.hidden = !cropping;
  partSelect.disabled = !cropping;
}

form.elements["fit"].forEach((input) => input.addEventListener("change", syncPartVisibility));
syncPartVisibility();

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("error", isError);
}

// ---- building --------------------------------------------------------------

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  const body = new FormData(form);
  if (!body.get("mirror")) body.set("mirror", "");

  button.disabled = true;
  setStatus("Building roller...");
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

    showStl(url);

    const filename = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1]
      || "roller.stl";
    downloadLink.href = url;
    downloadLink.download = filename;
    downloadLink.hidden = false;

    const fitText = stats.fit === "crop" ? `cropped (${stats.part})` : "stretched";
    statsEl.textContent =
      `${stats.length_mm} mm long, ${stats.diameter_mm} mm across, ${stats.mode}, ${fitText}. ` +
      `${Number(stats.triangles).toLocaleString()} triangles.`;
    setStatus("Done.");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    button.disabled = false;
  }
});
