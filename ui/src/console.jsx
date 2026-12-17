import { motion } from "motion/react";
import { overlay } from "./motion";
import i18n from "./i18n";
import { useTranslation } from "react-i18next";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Group,
  SegmentedControl,
  Stack,
  Switch,
  Text,
  Transition,
} from "@mantine/core";
import { PanelGroup, Panel, PanelResizeHandle } from "react-resizable-panels";
import {
  ArrowDown,
  Columns2,
  Maximize2,
  Minimize2,
  Minus,
  Play,
  Radio,
  RefreshCw,
  Square,
  Terminal as TerminalIcon,
  Trash2,
  WrapText,
  X,
} from "lucide-react";
import { openChannel } from "./client";
import { terminalEcho } from "./terminal-echo";
import { CopyButton, IconButton, State } from "./shared";

const resizeHitArea = { fine: 6, coarse: 16 };

function countLines(text) {
  if (!text) return 0;
  let end = text.length;
  while (end > 0 && /\s/.test(text[end - 1])) end--;
  if (end === 0) return 1;
  let lines = 1;
  for (let i = 0; i < end; i++) {
    if (text.charCodeAt(i) === 10) lines++;
  }
  return lines;
}

const KernelOutput = memo(function KernelOutput({
  request,
  scope,
  target,
  onStop,
  retry,
  visible,
}) {
  const { t } = useTranslation();

  const [state, setState] = useState("connecting");
  const [text, setText] = useState("");
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useState(true);
  const [pending, setPending] = useState(false);
  const stream = useRef(null);
  const following = useRef(true);
  const lastSize = useRef({});

  useEffect(() => {
    const decoder = new TextDecoder();
    const channel = openChannel(
      request,
      "watch",
      { account: scope.account, sid: scope.id, kernel: target },
      {
        onState: setState,
        onData(bytes) {
          const output = decoder
            .decode(bytes, { stream: true })
            .replace(/\x1b\[[0-9;]*m/g, "");
          if (!output) return;
          setText((previous) => (previous + output).slice(-200000));
          if (!following.current) setPending(true);
        },
      },
    );
    addEventListener("pagehide", channel.stop);
    return () => {
      removeEventListener("pagehide", channel.stop);
      channel.stop();
    };
  }, [request, scope.account, scope.id, target]);

  function changeFollow(value) {
    following.current = value;
    setFollow(value);
    if (value) setPending(false);
  }
  useLayoutEffect(() => {
    if (visible && following.current && stream.current)
      stream.current.scrollTop = stream.current.scrollHeight;
  }, [text, visible, follow, wrap]);
  useLayoutEffect(() => {
    if (!visible) return;
    const element = stream.current;
    const observer = new ResizeObserver(() => {
      // Reflow can move the scrollbar before a resize observer fires.
      lastSize.current = {
        width: element.clientWidth,
        height: element.clientHeight,
      };
      if (following.current) element.scrollTop = element.scrollHeight;
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [visible]);

  const lineCount = useMemo(() => countLines(text), [text]);

  return (
    <section
      className="console-pane"
      inert={!visible}
      data-pane="output"
      aria-label={t("Kernel output")}
    >
      <div className="console-toolbar">
        <code title={target}>{target.slice(0, 8)}</code>
        <State value={state} dark />
        <span className="fill" />
        <IconButton
          label={t("Wrap lines")}
          icon={<WrapText size={15} />}
          aria-pressed={wrap}
          onClick={() => setWrap(!wrap)}
        />
        <CopyButton label={t("Copy output")} value={text} />
        <IconButton
          label={t("Clear output from view")}
          icon={<Trash2 size={15} />}
          disabled={!text}
          onClick={() => {
            setText("");
            setPending(false);
          }}
        />
        {(state === "failed" || state === "closed") && (
          <IconButton
            label={t("Reconnect output")}
            icon={<RefreshCw size={14} />}
            onClick={retry}
          />
        )}
        <IconButton
          label={t("Stop following")}
          icon={<Square size={14} />}
          onClick={onStop}
        />
      </div>
      <div className="log-body">
        <pre
          ref={stream}
          id="stream"
          className={wrap ? "wrap" : ""}
          tabIndex={0}
          aria-label={t("Kernel output")}
          onScroll={(event) => {
            const view = event.currentTarget;
            if (
              view.clientHeight &&
              view.clientWidth === lastSize.current.width &&
              view.clientHeight === lastSize.current.height &&
              following.current &&
              view.scrollHeight - view.clientHeight - view.scrollTop > 36
            )
              changeFollow(false);
          }}
        >
          {text}
        </pre>
        {!text && (
          <div className="log-placeholder">
            {state === "failed" || state === "closed"
              ? t("Output disconnected.")
              : t("Waiting for new kernel output…")}
          </div>
        )}
        <Transition mounted={pending} transition="slide-up" {...overlay}>
          {(style) => (
            <Button
              style={style}
              className="jump"
              leftSection={<ArrowDown size={14} />}
              onClick={() => changeFollow(true)}
            >
              {t("Jump to latest")}
            </Button>
          )}
        </Transition>
      </div>
      <div className="console-footer">
        <span>
          {lineCount.toLocaleString(document.documentElement.lang)}{" "}
          {t("lines")}
        </span>
        <span className="fill" />
        <Switch
          size="xs"
          label={t("Auto-scroll")}
          checked={follow}
          onChange={(e) => changeFollow(e.currentTarget.checked)}
        />
      </div>
    </section>
  );
});

const Bash = memo(function Bash({
  request,
  scope,
  started,
  start,
  connected,
  visible,
  close,
}) {
  const { t } = useTranslation();

  const [state, setState] = useState("connecting");
  const [size, setSize] = useState("");
  const element = useRef();
  const terminal = useRef();

  useEffect(() => {
    if (!started) return;
    const term = new window.Terminal({
      cursorBlink: true,
      fontSize: 13,
      scrollback: 5000,
      fontFamily: '"DejaVu Sans Mono", Consolas, monospace',
      theme: {
        background: "#15191f",
        foreground: "#e2e7ef",
        cursor: "#a8c6ff",
        selectionBackground: "#30466b",
        blue: "#82aaff",
        green: "#8dce9b",
      },
    });
    terminal.current = term;
    const fitter = new window.FitAddon.FitAddon();
    term.loadAddon(fitter);
    term.open(element.current);
    const echo = terminalEcho(term);
    const fit = () => {
      if (element.current?.clientWidth) {
        fitter.fit();
        setSize(term.cols + " × " + term.rows);
      }
    };
    fit();
    // Avoid repeatedly resizing the remote PTY during a layout transition.
    let fitTimer;
    const observer = new ResizeObserver(() => {
      clearTimeout(fitTimer);
      fitTimer = setTimeout(fit, 85);
    });
    observer.observe(element.current);
    const channel = openChannel(
      request,
      "terminal",
      { account: scope.account, sid: scope.id },
      {
        dimensions: () => ({ rows: term.rows, cols: term.cols }),
        onData: echo.write,
        onState(status) {
          setState(status);
          if (status === "closed" || status === "failed") {
            echo.reset();
            removeEventListener("beforeunload", beforeUnload);
            connected(false);
            term.writeln("\r\n" + i18n.t("[Terminal disconnected]"));
          }
        },
      },
    );
    const input = term.onData((data) => {
      echo.input(data);
      channel.send(data);
    });
    const resize = term.onResize(channel.resize);
    const beforeUnload = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    addEventListener("pagehide", channel.stop);
    addEventListener("beforeunload", beforeUnload);
    return () => {
      removeEventListener("pagehide", channel.stop);
      removeEventListener("beforeunload", beforeUnload);
      channel.stop();
      observer.disconnect();
      clearTimeout(fitTimer);
      input.dispose();
      resize.dispose();
      echo.dispose();
      terminal.current = null;
      term.dispose();
    };
  }, [started, request, scope.account, scope.id, connected]);

  useEffect(() => {
    if (visible && started) terminal.current?.focus();
  }, [started, visible]);

  return (
    <section
      className="console-pane"
      inert={!visible}
      data-pane="bash"
      aria-label="Terminal Bash"
    >
      {started ? (
        <>
          <div id="term" className="term-host" ref={element} />
          <div className="console-footer bash-footer">
            <State value={state} dark />
            <span className="fill" />
            <span aria-hidden="true">{size}</span>
            <IconButton
              size={24}
              label={t("Close Bash session")}
              icon={<X size={16} />}
              onClick={close}
            />
          </div>
        </>
      ) : (
        <Stack
          h="100%"
          align="center"
          justify="center"
          gap="xs"
          p="xs"
          ta="center"
          style={{ overflow: "auto" }}
        >
          <TerminalIcon size={23} color="var(--mantine-color-indigo-3)" />
          <Text size="xs" c="gray.4">
            {t("Open a shell in this session.")}
          </Text>
          <Button
            leftSection={<Play size={15} />}
            variant="white"
            color="dark"
            onClick={start}
          >
            {t("Open Bash")}
          </Button>
        </Stack>
      )}
    </section>
  );
});

// Changing the layout must not remount either stream or its remote channel.
export const ConsoleLayout = memo(function ConsoleLayout({
  children,
  dock,
  shown,
  expanded,
}) {
  const { t } = useTranslation();

  const panel = useRef(null);
  const [height] = useState(() =>
    Math.max(28, Math.min(80, Number(localStorage.dockSize) || 42)),
  );
  return (
    <PanelGroup className="work-area" direction="vertical" keyboardResizeBy={4}>
      <Panel minSize={20} defaultSize={100 - height} inert={expanded}>
        {children}
      </Panel>
      <PanelResizeHandle
        className="divider-handle"
        hitAreaMargins={resizeHitArea}
        aria-label={t("Console height")}
        aria-orientation="horizontal"
        hidden={!shown || expanded}
        disabled={!shown || expanded}
        onDoubleClick={() => panel.current?.resize(42)}
      />
      <Panel
        ref={panel}
        className="console-slot"
        inert={!shown}
        defaultSize={height}
        minSize={28}
        maxSize={80}
        hidden={!shown}
        onResize={(size, previous) => {
          if (previous != null) localStorage.dockSize = String(size);
        }}
      >
        {dock}
      </Panel>
    </PanelGroup>
  );
});

export const ConsoleDock = memo(function ConsoleDock({
  request,
  scope,
  kernel,
  logEpoch,
  stopLog,
  retryLog,
  pane,
  selectPane,
  terminalOpen,
  shell,
  start,
  connected,
  close,
  hide,
  wide,
  expanded,
  setExpanded,
}) {
  const { t } = useTranslation();

  const options = [
    ...(kernel ? [{ value: "output", label: t("Output") }] : []),
    ...(terminalOpen ? [{ value: "bash", label: "Bash" }] : []),
    ...(wide && kernel && terminalOpen
      ? [
          {
            value: "split",
            label: <Columns2 size={16} aria-label={t("Split")} />,
          },
        ]
      : []),
  ];
  // Keep the last pane visible while the dock slides out. No stream is recreated.
  const lastPane = useRef(null);
  useLayoutEffect(() => {
    if (pane) lastPane.current = pane;
  }, [pane]);
  const displayed = pane ?? lastPane.current;
  const split = Boolean(
    displayed === "split" && wide && kernel && terminalOpen,
  );
  const active =
    displayed === "split" ? (terminalOpen ? "bash" : "output") : displayed;
  const outputVisible = split || active === "output";
  const bashVisible = split || active === "bash";
  const divider = useRef(null);

  useEffect(() => {
    if (!expanded) return;
    const escape = (event) => {
      if (
        event.key === "Escape" &&
        !event.target.closest('.xterm,[role="dialog"]')
      )
        setExpanded(false);
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [expanded, setExpanded]);

  return (
    <motion.div
      layout
      layoutDependency={expanded}
      className={"console-dock" + (expanded ? " console-expanded" : "")}
      data-mantine-color-scheme="dark"
    >
      <Group className="dock-head" wrap="nowrap" gap="xs">
        <Group className="dock-title" wrap="nowrap" gap={8}>
          {active === "output" && !split ? (
            <Radio size={16} />
          ) : (
            <TerminalIcon size={17} />
          )}
          <Text fw={550} size="sm">
            {options.length > 1 ? t("Console") : options[0]?.label}
          </Text>
        </Group>
        {options.length > 1 ? (
          <SegmentedControl
            aria-label={t("Console layout")}
            data={options}
            value={split ? "split" : (active ?? options[0].value)}
            onChange={selectPane}
          />
        ) : null}
        <span className="fill" />
        <IconButton
          label={expanded ? t("Exit full screen") : t("Maximize console")}
          icon={expanded ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
          onClick={() => setExpanded(!expanded)}
        />
        <IconButton
          label={t("Minimize console")}
          icon={<Minus size={16} />}
          onClick={hide}
        />
      </Group>
      <PanelGroup
        direction="horizontal"
        className="dock-body"
        autoSaveId="kaggle.console.columns"
        keyboardResizeBy={4}
      >
        <Panel
          minSize={35}
          defaultSize={50}
          hidden={!outputVisible}
          ref={divider}
        >
          {kernel && (
            <KernelOutput
              key={logEpoch}
              request={request}
              scope={scope}
              target={kernel}
              onStop={stopLog}
              retry={retryLog}
              visible={!!pane && outputVisible}
            />
          )}
        </Panel>
        <PanelResizeHandle
          className="divider-handle"
          hitAreaMargins={resizeHitArea}
          aria-label={t("Output width")}
          aria-orientation="vertical"
          hidden={!split}
          disabled={!split}
          onDoubleClick={() => divider.current?.resize(50)}
        />
        <Panel minSize={35} defaultSize={50} hidden={!bashVisible}>
          {terminalOpen && (
            <Bash
              request={request}
              scope={scope}
              started={shell}
              start={start}
              connected={connected}
              close={close}
              visible={!!pane && bashVisible}
            />
          )}
        </Panel>
      </PanelGroup>
    </motion.div>
  );
});
