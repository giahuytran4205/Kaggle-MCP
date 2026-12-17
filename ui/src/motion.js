import { useLayoutEffect, useEffect, useRef, useState } from "react";

// One timing scale for Mantine (ms), Motion (s) and CSS.
export const timing = { feedback: 140, reveal: 190, layout: 240 };
const curve = [0.2, 0.75, 0.22, 1];
export const easing = "cubic-bezier(" + curve.join(",") + ")";
export const motionVars = {
  "--ease": easing,
  "--feedback": timing.feedback + "ms",
  "--reveal": timing.reveal + "ms",
  "--layout": timing.layout + "ms",
  "--highlight": "850ms",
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

export function isMotionReduced() {
  return (
    document.documentElement.dataset.reduceMotion === "true" ||
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

const emptyMarks = { fresh: new Map(), changed: new Map() };

/** Track newly added items and state transitions after initial load. */
export function useRowChanges(items, getId, getState, loading = false) {
  const prevMapRef = useRef(new Map());
  const initializedRef = useRef(false);
  const timersRef = useRef(new Map());
  const seqRef = useRef(0);
  const getIdRef = useRef(getId);
  const getStateRef = useRef(getState);
  getIdRef.current = getId;
  getStateRef.current = getState;
  const [marks, setMarks] = useState(emptyMarks);

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    };
  }, []);

  useLayoutEffect(() => {
    const readId = getIdRef.current;
    const readState = getStateRef.current;
    if (!initializedRef.current) {
      if (loading) return;
      const seeded = new Map();
      for (const item of items) seeded.set(readId(item), readState(item));
      prevMapRef.current = seeded;
      initializedRef.current = true;
      return;
    }

    const prevMap = prevMapRef.current;
    const newFresh = [];
    const newChanged = [];

    for (const item of items) {
      const id = readId(item);
      const nextState = readState(item);
      if (!prevMap.has(id)) {
        newFresh.push(id);
      } else if (prevMap.get(id) !== nextState) {
        newChanged.push([id, nextState]);
      }
      prevMap.set(id, nextState);
    }

    while (prevMap.size > 600) {
      const oldest = prevMap.keys().next().value;
      prevMap.delete(oldest);
    }

    if (!newFresh.length && !newChanged.length) return;

    const seq = ++seqRef.current;
    setMarks((prev) => {
      const fresh = new Map(prev.fresh);
      const changed = new Map(prev.changed);
      for (const id of newFresh) {
        changed.delete(id);
        fresh.set(id, seq);
      }
      for (const [id, state] of newChanged) {
        fresh.delete(id);
        changed.set(id, { state, seq });
      }
      return { fresh, changed };
    });

    const scheduleClear = (id) => {
      const existing = timersRef.current.get(id);
      if (existing) clearTimeout(existing);
      const timer = setTimeout(() => {
        timersRef.current.delete(id);
        setMarks((prev) => {
          if (!prev.fresh.has(id) && !prev.changed.has(id)) return prev;
          const fresh = new Map(prev.fresh);
          const changed = new Map(prev.changed);
          fresh.delete(id);
          changed.delete(id);
          return { fresh, changed };
        });
      }, 900);
      timersRef.current.set(id, timer);
    };

    for (const id of newFresh) scheduleClear(id);
    for (const [id] of newChanged) scheduleClear(id);
  }, [items, loading]);

  return marks;
}

/** Animate vertical position changes of keyed children using GPU FLIP. */
export function useListFlip(containerRef, signature, disabled = false) {
  const positionsRef = useRef(new Map());

  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const nextPositions = new Map();
    const elements = new Map();
    for (const el of container.children) {
      const key = el.getAttribute("data-flip-key");
      if (!key) continue;
      nextPositions.set(key, el.getBoundingClientRect().top);
      elements.set(key, el);
    }

    const prevPositions = positionsRef.current;
    if (!disabled && !isMotionReduced() && prevPositions.size > 0) {
      let overlap = 0;
      for (const key of nextPositions.keys()) {
        if (prevPositions.has(key)) {
          overlap++;
          break;
        }
      }
      if (overlap > 0) {
        for (const [key, nextTop] of nextPositions) {
          const prevTop = prevPositions.get(key);
          if (prevTop == null) continue;
          const delta = prevTop - nextTop;
          if (Math.abs(delta) > 1 && Math.abs(delta) < 320) {
            const el = elements.get(key);
            if (typeof el.animate === "function") {
              el.animate(
                [
                  { transform: `translateY(${delta}px)` },
                  { transform: "translateY(0)" },
                ],
                { duration: timing.layout, easing },
              );
            }
          }
        }
      }
    }

    positionsRef.current = nextPositions;
  }, [containerRef, signature, disabled]);
}
