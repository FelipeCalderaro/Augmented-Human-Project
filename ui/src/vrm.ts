// v2 avatar (6.21): a VRM model with @pixiv/three-vrm. Emotion tags map to VRM expression presets; the mouth
// opens with the persona's audio level (AVT-05, `aa`); idle blinking, breathing and look-at. Implements AVT-03.
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils, type VRM } from "@pixiv/three-vrm";
import type { AgentState, AvatarRenderer } from "./orb";

// Emotion tags (6.11) -> VRM expression presets and how strongly.
const EXPRESSION: Record<string, [string, number]> = {
  neutral: ["neutral", 0], warm: ["relaxed", 0.6], happy: ["happy", 0.8], amused: ["happy", 0.5],
  curious: ["surprised", 0.3], concerned: ["sad", 0.4], serious: ["angry", 0.25], sad: ["sad", 0.8],
};
const PRESETS = ["happy", "angry", "sad", "relaxed", "surprised"];

export async function createVrm(canvas: HTMLCanvasElement, model: ArrayBuffer, onCaption: (t?: string) => void): Promise<AvatarRenderer> {
  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(22, 1, 0.1, 20);
  const key = new THREE.DirectionalLight(0xffffff, 2.2);
  key.position.set(0.5, 1.5, 1.5);
  const rim = new THREE.PointLight(0xffb020, 0, 3); // approval: an amber rim light
  rim.position.set(-0.6, 1.6, -0.4);
  scene.add(key, rim, new THREE.AmbientLight(0xffffff, 0.6));

  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  const gltf = await loader.parseAsync(model, "");
  const vrm: VRM = gltf.userData.vrm;
  VRMUtils.removeUnnecessaryVertices(gltf.scene);
  VRMUtils.combineSkeletons(gltf.scene);
  VRMUtils.rotateVRM0(vrm); // VRM 0.x faces -Z
  scene.add(vrm.scene);

  // Frame the head and shoulders.
  const head = vrm.humanoid.getNormalizedBoneNode("head");
  const headPos = new THREE.Vector3();
  vrm.scene.updateMatrixWorld(true);
  head?.getWorldPosition(headPos);
  camera.position.set(0, headPos.y + 0.02, headPos.y * 0.42 + 0.55);
  camera.lookAt(0, headPos.y - 0.05, 0);
  const target = new THREE.Object3D();
  target.position.set(0, headPos.y, 2);
  scene.add(target);
  if (vrm.lookAt) vrm.lookAt.target = target;

  let state: AgentState = "idle";
  let level = 0, mouth = 0, raf = 0, drawn = 0;
  let emotion: [string, number] = ["neutral", 0], emotionUntil = 0;
  let nextBlink = performance.now() + 2000, blinkUntil = 0;
  const clock = new THREE.Clock();
  const spine = vrm.humanoid.getNormalizedBoneNode("spine");
  const neck = vrm.humanoid.getNormalizedBoneNode("neck");
  // Rest pose instead of the T-pose: arms down along the body.
  vrm.humanoid.getNormalizedBoneNode("leftUpperArm")?.rotation.set(0, 0, -1.25);
  vrm.humanoid.getNormalizedBoneNode("rightUpperArm")?.rotation.set(0, 0, 1.25);

  const frame = (now: number) => {
    raf = requestAnimationFrame(frame);
    const minDt = state === "speaking" || state === "listening" ? 1000 / 60 : 1000 / 30; // AVT-04
    if (document.hidden || now - drawn < minDt - 1) return;
    drawn = now;
    const dt = clock.getDelta(), t = clock.elapsedTime;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * renderer.getPixelRatio()) || canvas.height !== Math.round(h * renderer.getPixelRatio())) {
      renderer.setSize(w, h, false);
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
    }
    const em = vrm.expressionManager;
    if (em) {
      // Mouth: the audio level while speaking, eased (AVT-05).
      mouth += ((state === "speaking" ? Math.min(1, level * 2.2) : 0) - mouth) * 0.45;
      em.setValue("aa", mouth);
      // Blink every 2-6 s, 120 ms.
      if (now > nextBlink) { blinkUntil = now + 120; nextBlink = now + 2000 + Math.random() * 4000; }
      em.setValue("blink", now < blinkUntil ? 1 : 0);
      // Emotion, fading out after a few seconds.
      const fade = now < emotionUntil ? 1 : Math.max(0, 1 - (now - emotionUntil) / 1500);
      for (const p of PRESETS) em.setValue(p, p === emotion[0] ? emotion[1] * fade : 0);
    }
    // Breathing, and a thinking tilt.
    if (spine) spine.rotation.x = Math.sin(t * 1.4) * 0.015;
    if (neck) neck.rotation.z += (((state === "thinking" || state === "working") ? 0.08 : 0) - neck.rotation.z) * 0.05;
    rim.intensity += ((state === "approval" ? 3 : 0) - rim.intensity) * 0.1;
    renderer.toneMappingExposure = state === "muted" ? 0.45 : 1;
    canvas.style.opacity = state === "error" && Math.sin(now / 25) > 0 ? "0.4" : state === "muted" ? "0.6" : "1";
    vrm.update(dt);
    renderer.render(scene, camera);
  };
  raf = requestAnimationFrame(frame);

  return {
    setState: (s) => { state = s; },
    setLevel: (rms) => { level = rms; },
    setViseme: (v, wgt) => vrm.expressionManager?.setValue(v, wgt),
    setEmotion: (name, intensity) => {
      const [preset, k] = EXPRESSION[name] ?? EXPRESSION.neutral;
      emotion = [preset, k * intensity];
      emotionUntil = performance.now() + 4000;
    },
    setCaption: onCaption,
    lookAt: (x, y) => target.position.set(x * 0.8, headPos.y - y * 0.5, 2),
    setTint: () => {}, // a model has its own colors
    configure: () => {}, // orb looks don't apply to a model
    dispose: () => { cancelAnimationFrame(raf); VRMUtils.deepDispose(vrm.scene); renderer.dispose(); },
  };
}
