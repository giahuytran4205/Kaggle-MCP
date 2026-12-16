// One timing scale for Mantine (ms), Motion (s) and CSS.
export const timing = { feedback: 140, reveal: 190, layout: 240 };
const curve = [0.2, 0.75, 0.22, 1];
export const easing = "cubic-bezier(" + curve.join(",") + ")";
export const motionVars = {
  "--ease": easing,
  "--feedback": timing.feedback + "ms",
  "--reveal": timing.reveal + "ms",
  "--layout": timing.layout + "ms",
};
export const move = {
  type: "tween",
  duration: timing.layout / 1000,
  ease: curve,
};
export const overlay = {
  duration: timing.reveal,
  exitDuration: timing.feedback,
  timingFunction: easing,
};
