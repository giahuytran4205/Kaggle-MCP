import i18n from "./i18n";
import { useCallback, useEffect, useMemo, useState } from "react";

export async function api(key, endpoint, data = {}, options = {}) {
  const response = await fetch("/" + endpoint, {
    method: "POST",
    headers: { "X-Dashboard-Key": key },
    body: JSON.stringify(data),
    signal: options.keepalive
      ? undefined
      : (options.signal ?? AbortSignal.timeout(20000)),
    keepalive: options.keepalive,
  });
  if (!response.ok) {
    const error = new Error(
      response.status === 403
        ? i18n.t("Invalid access key.")
        : i18n.t("Could not complete the request."),
    );
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export function usePoll(request, interval) {
  const [state, setState] = useState({
    data: null,
    loading: Boolean(request),
    failed: false,
  });
  const [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    if (!request) return;
    let active = true;
    let timer;
    let inFlight = false;
    let snapshot;
    const load = async (manual) => {
      if (inFlight) return;
      inFlight = true;
      if (manual) setState((previous) => ({ ...previous, loading: true }));
      try {
        const data = await request();
        if (!active) return;
        // Leave row positions and selection alone when the journal is unchanged.
        const next = JSON.stringify(data);
        if (next !== snapshot)
          setState({ data, loading: false, failed: false });
        snapshot = next;
      } catch {
        snapshot = undefined;
        if (active)
          setState((previous) => ({
            ...previous,
            loading: false,
            failed: true,
          }));
      } finally {
        inFlight = false;
        if (active && interval) {
          clearTimeout(timer);
          timer = setTimeout(
            () => load(false),
            document.hidden ? Math.max(interval, 12000) : interval,
          );
        }
      }
    };
    const onVisibility = () => {
      if (!document.hidden && active && interval) {
        clearTimeout(timer);
        load(false);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    load(true);
    return () => {
      active = false;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [request, interval, revision]);

  return useMemo(() => ({ ...state, reload }), [state, reload]);
}

function decodeBase64(encoded) {
  return Uint8Array.from(atob(encoded), (character) => character.charCodeAt(0));
}

// Each browser view owns its channel. Closing it never terminates a Kaggle session.
export function openChannel(
  request,
  endpoint,
  target,
  { dimensions, onData, onState },
) {
  let id;
  let closed = false;
  let queue = "";
  let duplex = false;
  let writing = false;
  let resized = false;
  let timer;
  const closeRemote = () => {
    if (id) request("close", { id }, { keepalive: true }).catch(() => {});
  };
  const stop = () => {
    if (closed) return;
    closed = true;
    clearTimeout(timer);
    closeRemote();
  };

  function chunk() {
    let edge = 8192;
    if (/[\uD800-\uDBFF]/.test(queue[edge - 1] ?? "")) edge--;
    const text = queue.slice(0, edge);
    queue = queue.slice(edge);
    return text;
  }

  // Serialize writes independently of the outstanding long poll. Never replay
  // a failed write because the remote shell may already have accepted it.
  async function flush() {
    if (!duplex || !id || closed || writing || !dimensions) return;
    writing = true;
    try {
      while (!closed && (queue || resized)) {
        resized = false;
        await request("input", { id, input: chunk(), ...dimensions() });
      }
    } catch {
      if (!closed) onState("failed");
      stop();
    } finally {
      writing = false;
    }
  }
  const poll = async () => {
    try {
      const args = duplex
        ? { id, wait: true }
        : { id, input: chunk(), ...dimensions?.() };
      const reply = await request("poll", args, {
        signal: AbortSignal.timeout(12000),
      });
      if (closed) return;
      onState(reply.state);
      if (reply.data) onData(decodeBase64(reply.data));
      if (["closed", "failed"].includes(reply.state)) stop();
      else
        timer = setTimeout(poll, duplex ? 0 : endpoint === "watch" ? 400 : 65);
    } catch {
      if (!closed) onState("failed");
      stop();
    }
  };

  request(endpoint, target)
    .then((reply) => {
      id = reply.id;
      if (closed) closeRemote();
      else {
        duplex = Boolean(reply.duplex);
        resized = true;
        flush();
        poll();
      }
    })
    .catch(() => {
      if (!closed) onState("failed");
      stop();
    });

  return {
    stop,
    resize: () => {
      resized = true;
      flush();
    },
    send: (data) => {
      if (!closed) {
        queue += data;
        flush();
      }
    },
  };
}

export function readPreference(name, fallback) {
  try {
    return JSON.parse(localStorage.getItem(name)) ?? fallback;
  } catch {
    return fallback;
  }
}
