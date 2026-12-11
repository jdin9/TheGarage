import * as THREE from "three";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { mergeVertices } from "three/addons/utils/BufferGeometryUtils.js";

// Shows an STL file in the given container. Returns { show(url) }.
export function createViewer(container) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xf4f2ee);

  const camera = new THREE.PerspectiveCamera(35, 1, 0.1, 2000);
  camera.position.set(0, 0, 220);

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(window.devicePixelRatio);
  container.appendChild(renderer.domElement);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;

  scene.add(new THREE.HemisphereLight(0xffffff, 0x888888, 1.6));
  const sun = new THREE.DirectionalLight(0xffffff, 1.2);
  sun.position.set(80, 120, 160);
  scene.add(sun);

  const material = new THREE.MeshStandardMaterial({ color: 0xbfc4c9, roughness: 0.55, metalness: 0.05 });
  let currentMesh = null;
  const loader = new STLLoader();

  function resize() {
    const width = container.clientWidth;
    const height = container.clientHeight;
    renderer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }
  window.addEventListener("resize", resize);
  resize();

  function animate() {
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(animate);
  }
  animate();

  function show(url) {
    loader.load(url, (geometry) => {
      // Merge shared corners so the shading is smooth, not one flat facet per triangle.
      // The STL file itself is unchanged.
      geometry.deleteAttribute("normal");
      geometry = mergeVertices(geometry, 1e-4);
      geometry.computeVertexNormals();
      geometry.center();

      if (currentMesh) {
        scene.remove(currentMesh);
        currentMesh.geometry.dispose();
      }

      currentMesh = new THREE.Mesh(geometry, material);
      // STL files are Z-up; stand the piece up so it reads like the real object.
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

  return { show };
}
