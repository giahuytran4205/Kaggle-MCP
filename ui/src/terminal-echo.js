// Display pending keystrokes without writing them to xterm's scrollback.
export function terminalEcho(term) {
  const screen = term.element.querySelector(".xterm-screen");
  const preview = document.createElement("span");
  preview.className = "terminal-echo";
  preview.setAttribute("aria-hidden", "true");
  preview.style.fontFamily = term.options.fontFamily;
  preview.style.fontSize = term.options.fontSize + "px";
  preview.hidden = true;
  screen.append(preview);

  let promptId = 0;
  let anchor = null;
  let pending = "";
  let expiry;

  function cursor() {
    const buffer = term.buffer.active;
    return { column: buffer.cursorX, line: buffer.baseY + buffer.cursorY };
  }

  function reset() {
    clearTimeout(expiry);
    anchor = null;
    pending = "";
    preview.textContent = "";
    preview.hidden = true;
  }

  function render() {
    const buffer = term.buffer.active;
    const row = (anchor?.line ?? -1) - buffer.viewportY;
    preview.hidden =
      !pending || buffer.type !== "normal" || row < 0 || row >= term.rows;
    if (preview.hidden) return;
    const cellWidth = screen.clientWidth / term.cols;
    const cellHeight = screen.clientHeight / term.rows;
    preview.style.left = anchor.column * cellWidth + "px";
    preview.style.top = row * cellHeight + "px";
    preview.style.width = pending.length * cellWidth + "px";
    preview.style.height = preview.style.lineHeight = cellHeight + "px";
    preview.textContent = pending;
  }

  const prompt = term.parser.registerOscHandler(633, (data) => {
    const match = /^KagglePrompt;([0-9]{1,12})$/.exec(data);
    if (!match) return false;
    const id = Number(match[1]);
    // Readline can redraw the same prompt after input has already left it.
    if (id > promptId) {
      reset();
      promptId = id;
      if (term.buffer.active.type === "normal") anchor = cursor();
    }
    return true;
  });
  const scroll = term.onScroll(render);
  const resize = term.onResize(reset);

  return {
    input(data) {
      if (!anchor) return;
      if (
        !/^[ -~]$/.test(data) ||
        term.buffer.active.type !== "normal" ||
        anchor.column + pending.length >= term.cols - 1
      ) {
        // Enter, editing keys, paste and IME input all go straight to the PTY.
        reset();
        return;
      }
      pending += data;
      render();
      clearTimeout(expiry);
      expiry = setTimeout(reset, 1800);
    },
    write(bytes) {
      term.write(bytes, () => {
        if (!anchor) return;
        const end = cursor();
        const count = end.column - anchor.column;
        const echoed =
          term.buffer.active
            .getLine(end.line)
            ?.translateToString(false, anchor.column, end.column) ?? "";
        if (
          end.line !== anchor.line ||
          count < 0 ||
          count > pending.length ||
          (count && echoed !== pending.slice(0, count))
        ) {
          reset();
          return;
        }
        if (count) {
          anchor = end;
          pending = pending.slice(count);
          if (!pending) clearTimeout(expiry);
          render();
        }
      });
    },
    reset,
    dispose() {
      reset();
      prompt.dispose();
      scroll.dispose();
      resize.dispose();
      preview.remove();
    },
  };
}
