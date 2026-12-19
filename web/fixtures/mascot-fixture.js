import { foreman, setState } from "../mascot.js";

window.__mascot = { foreman, setState };

const live = foreman({ expr: "neutral", chest: "idle", size: 200 });
live.id = "live-foreman";
document.getElementById("stage").append(live);

const scaled = foreman({ expr: "neutral", chest: "idle", size: 200 });
scaled.id = "scaled-foreman";
document.getElementById("narrow-box").append(scaled);

const sm28 = foreman({ expr: "focused", chest: "running", size: 28 });
sm28.id = "sm28-foreman";
const sm40 = foreman({ expr: "happy", chest: "pass", size: 40 });
sm40.id = "sm40-foreman";
document.getElementById("small-box").append(sm28, sm40);
