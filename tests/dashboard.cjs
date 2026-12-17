// Run with Node and Playwright. The mock origin never reaches a network.
const { createRequire } = require("node:module");
const { chromium } = createRequire(__dirname + "/../ui/package.json")(
  "playwright",
);
const assert = require("node:assert/strict");
const path = require("node:path");
const origin = "http://127.0.0.1:8791";
const root = path.resolve(__dirname, "../src/kaggle_extend_api/web");
async function test(browser) {
  const page = await browser.newPage({
    viewport: { width: 1280, height: 780 },
  });
  page.setDefaultTimeout(4000);
  const actions = [];
  let cellRequests = 0;
  const errors = [],
    closed = [],
    opened = [];
  let echo = "";
  let terminalPrompt = "$ \x1b]633;KagglePrompt;1\x07";
  let input = "",
    tick = 0;
  let displayName;
  page.on("pageerror", (err) => errors.push(err.message));
  const events = ["kaggle_run", "job.run"].map((tool, i) => ({
    id: "e" + i,
    account: "lab",
    time: 1700000000,
    session_id: 34,
    tool,
    state: "done",
    job: "job-1",
    pid: 100,
  }));
  let liveEvent = null;
  await page.route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const p = url.pathname.slice(1);
    if (req.method() === "GET")
      return route.fulfill({ path: path.join(root, p || "index.html") });
    const args = req.postDataJSON();
    let json = {};
    switch (p) {
      case "quota":
        json = {
          gpu: {
            time_used: "8:45:00",
            time_reserved: "0:15:00",
            total_time_allowed: "1 day, 6:00:00",
          },
          quota_refresh_time: "2026-12-19 00:00:00",
        };
        break;
      case "cells":
        cellRequests++;
        json = events
          .filter((e) => args.ids.includes(e.id))
          .map((e) => ({
            ...e,
            cell: {
              code: "import pandas as pd\n\nscores = pd.DataFrame(metrics)\ndisplay(scores.head())",
              outputs: [
                { format: "stdout", value: "Validation complete · 3 folds\n" },
                {
                  format: "text/html",
                  value:
                    '<table><thead><tr><th>Model</th><th>Top-1</th><th>Top-5</th></tr></thead><tbody><tr><td>ViT-B/16</td><td>82.3%</td><td>95.1%</td></tr><tr><td>ViT-L/14</td><td>87.4%</td><td>96.8%</td></tr></tbody></table><script>window.BAD=true</script><img src="https://invalid.test/x" onerror="window.BAD=true">',
                },
                {
                  format: "image/svg+xml",
                  value:
                    '<svg xmlns="http&#58;//www.w3.org/2000/svg" width="12" height="12"><circle cx="6" cy="6" r="5"/></svg>',
                },
                {
                  format: "text/markdown",
                  value: "**Best checkpoint** · epoch 18",
                },
                {
                  format: "stderr",
                  value: "UserWarning: validation split is small",
                },
              ],
            },
            result: { summary: { execution_count: 7 } },
          }));
        break;
      case "accounts":
        if (args.action) {
          actions.push(args);
          if (args.action === "display_name") displayName = args.display_name;
          json =
            args.action === "login"
              ? {
                  status: "pending",
                  account: args.account,
                  authorization_url: "https://www.kaggle.com/oauth",
                }
              : { status: "authenticated", account: args.account };
          break;
        }
        json = {
          active_account: "lab",
          accounts: [
            {
              account: "lab",
              display_name: displayName,
              username: "sample",
              logged_in: true,
              sessions: [
                { slug: "sample/train", id: 34 },
                { slug: "sample/a-long-test-session", id: 12 },
              ],
            },
            {
              account: "sandbox",
              username: "example",
              logged_in: false,
              sessions: [{ slug: "example/sandbox-test", id: 18 }],
            },
          ],
        };
        break;
      case "kernels":
        json = [
          {
            name: "python3",
            id: "abc1234",
            execution_state: "busy",
            connections: 1,
            last_activity: new Date(),
          },
        ];
        break;
      case "events":
        json = args.id
          ? {
              ...(events.find((e) => e.id === args.id) ?? liveEvent),
              ...(args.id === "e0"
                ? { args: { code: "print('hello')" } }
                : { result: { output: "output-here" } }),
            }
          : liveEvent
            ? [liveEvent, ...events]
            : events;
        break;
      case "terminal":
      case "watch":
        opened.push(p);
        json = { id: p, duplex: p === "terminal" };
        break;
      case "input":
        input += args.input;
        echo += args.input;
        break;
      case "poll":
        let terminalOutput = "";
        if (args.id === "terminal") {
          assert.equal(args.wait, true);
          terminalOutput = terminalPrompt + echo;
          terminalPrompt = echo = "";
          if (terminalOutput && !terminalOutput.includes("KagglePrompt"))
            await new Promise((resolve) => setTimeout(resolve, 400));
          await new Promise((resolve) => setTimeout(resolve, 20));
        }
        json = {
          state: "connected",
          data: Buffer.from(
            args.id === "watch"
              ? ("line " + tick++ + "\n").repeat(100)
              : terminalOutput,
          ).toString("base64"),
        };
        break;
      case "close":
        closed.push(args.id);
        break;
      default:
        errors.push("Unexpected " + p);
    }
    return route.fulfill({ json });
  });
  await page.goto(origin);
  await page.getByLabel("Access key").fill("test");
  await page.getByRole("button", { name: "Open dashboard" }).click();
  await page.getByRole("heading", { name: "train" }).waitFor();
  await page.evaluate(() => localStorage.clear());
  await page.goto("about:blank");
  await page.goto(origin + "/#test");
  const button = (name) => page.getByRole("button", { name, exact: true });
  const dialog = page.getByRole("dialog");
  await button("Follow output").waitFor();
  await button("Manage accounts").click();
  await dialog.getByRole("heading", { name: "Manage accounts" }).waitFor();
  assert.equal(await dialog.locator(".language-option").count(), 0);
  await dialog.getByLabel("Local account name").fill("sample2");
  await dialog.getByRole("button", { name: "Add account" }).click();
  await dialog.getByRole("link", { name: "Continue to Kaggle" }).waitFor();
  await dialog.getByText("Signed in successfully.").waitFor();
  assert.deepEqual(
    actions.map((a) => a.action),
    ["login", "status"],
  );
  await button("Sign out · lab").click();
  await button("Cancel").click();
  assert.equal(actions.length, 2);
  await button("Sign out · lab").click();
  await button("Sign out").click();
  await dialog.getByText("Signed out on this device.").waitFor();
  assert.ok(actions.at(-1).confirm);
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  const accountMenu = () =>
    page.getByRole("menu").filter({
      has: page.getByRole("menuitem", { name: "Edit account", exact: true }),
    });
  const labAccount = button("Account menu · lab");
  await labAccount.press("Enter");
  await accountMenu().waitFor();
  assert.equal(await labAccount.getAttribute("aria-expanded"), "true");
  await page.keyboard.press("Escape");
  await accountMenu().waitFor({ state: "hidden" });
  await labAccount.click();
  await accountMenu().getByRole("menuitem", { name: "Edit account" }).click();
  await dialog.getByLabel("Display name").fill("Vision Lab");
  await button("Save name").click();
  await dialog.getByText("Display name saved.").waitFor();
  await button("Sign in again").click();
  await dialog.getByRole("link", { name: "Continue to Kaggle" }).waitFor();
  assert.equal(actions.at(-1).force, true);
  await dialog.getByText("Signed in successfully.").waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await labAccount.getByText("Vision Lab").waitFor();
  assert.equal(await page.locator("button.selected-account").count(), 1);
  assert.equal(
    await page.locator(".selected-account .mantine-Avatar-root").count(),
    0,
  );
  await labAccount.click();
  await page.getByRole("menuitem", { name: "sandbox" }).click();
  await page.locator(".session-tree").getByText("sandbox-test").waitFor();
  assert.equal(
    await page
      .locator(".session-tree")
      .getByText("train", { exact: true })
      .count(),
    0,
  );
  await button("Account menu · sandbox").click();
  await page.getByRole("menuitem", { name: /Vision Lab/ }).click();
  await page
    .locator(".session-tree")
    .getByText("train", { exact: true })
    .click();
  await button("Settings").click();
  await dialog.getByRole("heading", { name: "Settings" }).waitFor();
  assert.equal(await dialog.getByLabel("Local account name").count(), 0);
  assert.equal(
    await dialog.getByRole("button", { name: /Sign out|Add account/ }).count(),
    0,
  );
  const reduceMotion = dialog.getByRole("switch", { name: "Reduce motion" });
  const motionThumb = dialog.locator(
    ".motion-preference .mantine-Switch-thumb",
  );
  await motionThumb.evaluate((thumb) => {
    thumb.dataset.completedTransitions = "0";
    thumb.addEventListener("transitionend", () => {
      thumb.dataset.completedTransitions = String(
        Number(thumb.dataset.completedTransitions) + 1,
      );
    });
  });
  await reduceMotion.click();
  assert.equal(await reduceMotion.isChecked(), true);
  await page.waitForFunction(
    () => document.documentElement.dataset.reduceMotion === "true",
  );
  assert.ok(
    await page
      .locator(".sidebar-icon-divider")
      .evaluateAll(
        (parts) =>
          parts.length === 1 &&
          parts.every(
            (part) => getComputedStyle(part).transitionDuration === "0s",
          ),
      ),
  );
  assert.equal(
    await page
      .locator(".sidebar-toggle")
      .evaluate((el) => getComputedStyle(el).transitionDuration),
    "0s",
  );
  await page.waitForFunction(
    () =>
      document.querySelector(".motion-preference .mantine-Switch-thumb").dataset
        .completedTransitions === "1",
  );
  await reduceMotion.press("Space");
  assert.equal(await reduceMotion.isChecked(), false);
  await page.waitForFunction(
    () => document.documentElement.dataset.reduceMotion === "false",
  );
  await page.waitForFunction(
    () =>
      document.querySelector(".motion-preference .mantine-Switch-thumb").dataset
        .completedTransitions === "2",
  );
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.waitForFunction(
    () => document.documentElement.dataset.reduceMotion === "true",
  );
  assert.equal(await reduceMotion.isDisabled(), true);
  assert.equal(
    await motionThumb.evaluate((el) => getComputedStyle(el).transitionDuration),
    "0s",
  );
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.waitForFunction(
    () => document.documentElement.dataset.reduceMotion === "false",
  );
  await dialog.getByText("Tiếng Việt").click();
  await dialog.getByText("Cài đặt").waitFor();
  const language = dialog.locator(".language-option");
  assert.equal(await language.count(), 2);
  for (const width of [1280, 375, 320]) {
    await page.setViewportSize({ width, height: 780 });
    assert.ok(
      await language.evaluateAll((items) => {
        const boxes = items.map((item) => item.getBoundingClientRect());
        return (
          items.every((item) => item.scrollWidth <= item.clientWidth) &&
          Math.abs(boxes[0].width - boxes[1].width) < 1 &&
          boxes[0].right <= boxes[1].left &&
          boxes[1].right <= innerWidth
        );
      }),
    );
  }
  await page.setViewportSize({ width: 1280, height: 780 });
  await page.reload();
  await button("Theo dõi output").waitFor();
  assert.equal(await page.evaluate(() => location.hash), "");
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollHeight === innerHeight,
    ),
  );
  await page.getByText("21h 00m", { exact: false }).waitFor();
  await button("Quota GPU · lab").click();
  await page.locator(".quota-details").getByText("8h 45m").waitFor();
  await page.locator(".quota-details").getByText("0h 15m").waitFor();
  await page.keyboard.press("Escape");
  const pin = button("Ghim session · a-long-test-session");
  await pin.focus();
  await pin.click();
  assert.equal(
    await page.locator(".session-link").first().getAttribute("data-pinned"),
    "true",
  );
  await page.reload();
  await button("Bỏ ghim session · a-long-test-session").click();
  const railGrip = page.getByRole("separator", { name: "Độ rộng thanh bên" });
  const defaultWidth = Number(await railGrip.getAttribute("aria-valuenow"));
  const restingDivider = await railGrip.evaluate(
    (el) => getComputedStyle(el, "::before").backgroundColor,
  );
  await railGrip.hover();
  await page.waitForFunction(
    (previous) =>
      getComputedStyle(document.querySelector(".sidebar-resize"), "::before")
        .backgroundColor !== previous,
    restingDivider,
  );
  assert.ok(await railGrip.evaluate((el) => el !== document.activeElement));
  const gripBox = await railGrip.boundingBox();
  await page.mouse.move(gripBox.x + 4, gripBox.y + gripBox.height / 2);
  await page.mouse.down();
  await page.mouse.move(gripBox.x + 46, gripBox.y + gripBox.height / 2, {
    steps: 4,
  });
  await page.mouse.up();
  assert.equal(
    await railGrip.getAttribute("aria-valuenow"),
    String(defaultWidth + 42),
  );
  await railGrip.press("ArrowLeft");
  assert.equal(
    await railGrip.getAttribute("aria-valuenow"),
    String(defaultWidth + 26),
  );
  await page.reload();
  assert.equal(
    await railGrip.getAttribute("aria-valuenow"),
    String(defaultWidth + 26),
  );
  await railGrip.dblclick();
  assert.equal(
    await railGrip.getAttribute("aria-valuenow"),
    String(defaultWidth),
  );
  const toggle = page.locator(".sidebar-toggle");
  const startBox = await toggle.boundingBox();
  await toggle.hover();
  assert.equal(await toggle.locator("svg").count(), 1);
  assert.equal(await toggle.locator("svg path").count(), 0);
  assert.equal(await toggle.locator("svg line").count(), 1);
  // Observe real transitions in both directions, not just the final icon.
  await toggle.evaluate((button) => {
    button.addEventListener("transitionend", (event) => {
      if (event.propertyName !== "transform") return;
      if (event.target.matches(".sidebar-icon-divider")) {
        event.target.dataset.finished = button.getAttribute("aria-expanded");
      }
    });
  });
  async function expectSidebarMotion(expanded) {
    await page.waitForFunction((value) => {
      const parts = document.querySelectorAll(".sidebar-icon-divider");
      return (
        parts.length === 1 &&
        [...parts].every((part) => part.dataset.finished === value)
      );
    }, String(expanded));
    assert.deepEqual(await toggle.boundingBox(), startBox);
    const divider = await toggle
      .locator(".sidebar-icon-divider")
      .evaluate((el) => {
        const { d, e } = new DOMMatrix(getComputedStyle(el).transform);
        return [d, e];
      });
    assert.deepEqual(divider, expanded ? [1, 0] : [0.55, -2]);
  }
  await button("Thu gọn thanh bên").click();
  await expectSidebarMotion(false);
  await page.waitForFunction(
    () => document.querySelector(".rail").getBoundingClientRect().width <= 57,
  );
  await button("Quản lý tài khoản").click();
  await dialog.getByRole("heading", { name: "Quản lý tài khoản" }).waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await button("Tìm session").first().click();
  await page.getByRole("combobox", { name: "Tìm session" }).waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await page.keyboard.press("Control+b");
  await expectSidebarMotion(true);
  await page.waitForFunction(
    (width) =>
      Math.abs(
        document.querySelector(".rail").getBoundingClientRect().width - width,
      ) < 1,
    defaultWidth,
  );
  await pin.focus();
  await page.keyboard.press("Control+b");
  await expectSidebarMotion(false);
  assert.ok(await toggle.evaluate((el) => el === document.activeElement));
  await toggle.press("Enter");
  await expectSidebarMotion(true);
  await button("job.run").focus();
  await page.keyboard.press("Enter");
  await page
    .getByRole("dialog")
    .getByText("output-here", { exact: true })
    .waitFor();
  assert.match(
    await page.getByRole("dialog").innerText(),
    /print\('hello'\)[\s\S]*output-here/,
  );
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await page.waitForFunction(
    () => document.activeElement.getAttribute("aria-label") === "job.run",
  );

  await page.getByRole("button", { name: "Theo dõi output" }).click();
  await page.waitForFunction(
    () => document.querySelector("#stream")?.scrollTop > 0,
  );
  const grip = page.getByRole("separator", { name: "Chiều cao console" });
  await page.waitForFunction(() => {
    const bounds = document
      .querySelector(".work-area > .divider-handle")
      .getBoundingClientRect();
    const dock = document
      .querySelector(".console-slot")
      .getBoundingClientRect();
    return bounds.height === 2 && Math.abs(bounds.bottom - dock.top) <= 1;
  });
  await grip.press("ArrowUp");
  // The separator reports the size of the panel above it.
  assert.equal(await grip.getAttribute("aria-valuenow"), "54");
  await page.waitForFunction(
    () =>
      Math.abs(
        document.querySelector(".console-dock").offsetHeight -
          (document.querySelector(".work-area").offsetHeight -
            document.querySelector(".work-area > .divider-handle")
              .offsetHeight) *
            0.46,
      ) < 1,
  );
  await page.getByRole("button", { name: "Thu gọn console" }).click();
  await page.waitForFunction(
    () => document.querySelector(".console-dock").offsetHeight === 0,
  );
  await page
    .locator(".header-actions")
    .getByRole("button", { name: "Output", exact: true })
    .click();
  assert.deepEqual(closed, []);
  await page.locator("#stream").evaluate((element) => (element.scrollTop = 0));
  await page.getByRole("button", { name: "Về cuối log" }).waitFor();
  assert.equal(
    await page.locator("#stream").evaluate((element) => element.scrollTop),
    0,
  );
  await page.getByRole("button", { name: "Về cuối log" }).click();

  await page.getByRole("button", { name: "Terminal", exact: true }).click();
  await page.getByLabel("Chia đôi").click();
  await page.waitForFunction(
    () =>
      Math.abs(
        document.querySelector("[data-pane=bash]").offsetWidth -
          (document.querySelector(".dock-body").offsetWidth -
            document.querySelector(".dock-body > .divider-handle")
              .offsetWidth) /
            2,
      ) < 1,
  );
  await page.getByRole("button", { name: "Mở Bash" }).click();
  await page.waitForFunction(() => document.querySelector("#term .xterm"));
  assert.equal(
    await page
      .locator(".xterm-viewport")
      .evaluate((el) => getComputedStyle(el).scrollbarWidth),
    "thin",
  );
  await page.waitForFunction(() =>
    document.querySelector(".xterm-rows").textContent.includes("$"),
  );
  await page.keyboard.type("hello");
  const preview = page.locator(".terminal-echo");
  assert.equal(await preview.textContent(), "hello");
  assert.ok(
    !(await page.locator(".xterm-rows").textContent()).includes("hello"),
  );
  await page.waitForFunction(() =>
    document.querySelector(".xterm-rows").textContent.includes("hello"),
  );
  await preview.waitFor({ state: "hidden" });
  assert.equal(input, "hello");

  const follow = page.getByRole("switch", { name: "Tự cuộn" });
  assert.equal(await follow.isChecked(), true);
  const splitter = page.getByRole("separator", { name: "Độ rộng output" });
  await splitter.press("ArrowRight");
  assert.equal(await splitter.getAttribute("aria-valuenow"), "54");
  const bounds = await splitter.boundingBox();
  await page.mouse.move(bounds.x + 2, bounds.y + 80);
  await page.mouse.down();
  await page.mouse.move(bounds.x - 70, bounds.y + 80, { steps: 6 });
  await page.mouse.up();
  assert.ok(Number(await splitter.getAttribute("aria-valuenow")) < 51);
  await splitter.dblclick();
  await page.waitForFunction(
    () =>
      document
        .querySelector('[aria-label="Độ rộng output"]')
        .getAttribute("aria-valuenow") === "50",
  );

  const dock = page.locator(".console-dock");
  await dock.getByText("Output", { exact: true }).click();
  await page.locator("#term").waitFor({ state: "hidden" });
  await dock.getByText("Bash", { exact: true }).click();
  await page.locator("#term").waitFor();
  await page.getByLabel("Chia đôi").click();
  await page.setViewportSize({ width: 375, height: 740 });
  await splitter.waitFor({ state: "hidden" });
  await page.setViewportSize({ width: 1280, height: 780 });
  await splitter.waitFor();
  assert.equal(await follow.isChecked(), true);
  assert.deepEqual(opened, ["watch", "terminal"]);
  assert.deepEqual(closed, []);
  assert.match(await page.locator("#term").textContent(), /hello/);
  await page.getByRole("button", { name: "Phóng to console" }).click();
  await page.waitForFunction(
    () => document.querySelector(".console-dock").offsetWidth === innerWidth,
  );
  await page.waitForFunction(
    () =>
      Math.abs(
        document.querySelector(".console-dock").getBoundingClientRect().top,
      ) < 1,
  );
  await page.getByRole("button", { name: "Thoát phóng to" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector(".console-dock").offsetHeight ===
      Math.round(
        (document.querySelector(".work-area").offsetHeight -
          document.querySelector(".work-area > .divider-handle").offsetHeight) *
          0.46,
      ),
  );
  await page.keyboard.press("Control+b");
  await button("Mở thanh bên").waitFor();
  await button("Mở thanh bên").click();
  await page.locator(".session-tree button[title]").last().click();
  await dialog.getByText("Chuyển session?").waitFor();
  await button("Ở lại").click();
  await dialog.waitFor({ state: "detached" });
  assert.deepEqual(closed, []);
  await page.getByRole("button", { name: "Thu gọn console" }).click();
  await page.getByRole("tab", { name: "Cell" }).click();
  await page.getByRole("cell", { name: "ViT-B/16" }).waitFor();
  assert.equal(await page.locator(".notebook-cell").count(), 1);
  assert.equal(
    await page.locator(".rich-output script,.rich-output img").count(),
    0,
  );
  await page
    .locator(".rich-output strong")
    .getByText("Best checkpoint")
    .waitFor();
  await page.locator(".cell-output .traceback").waitFor();
  await page.locator(".cell-output img").evaluate((node) => node.decode());
  assert.equal(await page.evaluate(() => !!window.BAD), false);
  await page
    .locator(".output-header")
    .getByRole("button", { name: "Output", exact: true })
    .click();
  await page.locator(".cell-output").waitFor({ state: "hidden" });
  await page
    .locator(".output-header")
    .getByRole("button", { name: "Output", exact: true })
    .click();
  await page.locator(".cell-output .traceback").waitFor();
  const previousCellRequests = cellRequests;
  const layout = await page.addStyleTag({
    content: `
      .workspace-content { max-height: 365px }
      .workspace-content::-webkit-scrollbar { width: 15px }
    `,
  });
  const getBounds = (selector) => page.locator(selector).boundingBox();
  const tabsBefore = await getBounds(".mantine-Tabs-list");
  const filtersBefore = await getBounds(
    ".history .mantine-SegmentedControl-root",
  );
  assert.ok(
    await page
      .locator(".workspace-content")
      .evaluate((el) => el.scrollHeight > el.clientHeight),
  );
  await page
    .getByLabel("Lọc theo trạng thái")
    .getByText("Hoàn tất", { exact: true })
    .click();
  await page.locator(".notebook-cell").first().waitFor();
  assert.deepEqual(
    await getBounds(".history .mantine-SegmentedControl-root"),
    filtersBefore,
  );
  assert.equal(cellRequests, previousCellRequests);
  await page.getByText("Lỗi", { exact: true }).click();
  await page.getByText("Không có kết quả phù hợp").waitFor();
  assert.ok(
    await page
      .locator(".workspace-content")
      .evaluate((el) => el.scrollHeight === el.clientHeight),
  );
  assert.deepEqual(
    await getBounds(".history .mantine-SegmentedControl-root"),
    filtersBefore,
  );
  assert.deepEqual(await getBounds(".mantine-Tabs-list"), tabsBefore);
  await page.getByRole("tab", { name: "Tổng quan" }).click();
  assert.deepEqual(await getBounds(".mantine-Tabs-list"), tabsBefore);
  await page.getByRole("tab", { name: "Hoạt động" }).click();
  await button("job.run").waitFor();
  assert.deepEqual(
    await getBounds(".history .mantine-SegmentedControl-root"),
    filtersBefore,
  );
  await page.getByRole("tab", { name: "Cell" }).click();
  await button("Xóa bộ lọc").click();
  await page.getByRole("cell", { name: "ViT-B/16" }).waitFor();
  assert.deepEqual(
    await getBounds(".history .mantine-SegmentedControl-root"),
    filtersBefore,
  );
  assert.equal(cellRequests, previousCellRequests);
  await layout.evaluate((node) => node.remove());
  assert.deepEqual(closed, []);
  await page.getByRole("button", { name: "Terminal", exact: true }).click();
  await page.getByRole("button", { name: "Đóng phiên Bash" }).click();
  await page.getByRole("button", { name: "Đóng Bash", exact: true }).click();
  await page.getByRole("button", { name: "Ngừng theo dõi" }).click();
  await page.getByRole("button", { name: "Giao diện tối" }).click();

  await page.waitForFunction(
    () => document.documentElement.dataset.mantineColorScheme === "dark",
  );
  await page.setViewportSize({ width: 1600, height: 900 });
  const layoutMetrics = await page.evaluate(() => {
    const content = document
      .querySelector(".workspace-content")
      .getBoundingClientRect();
    const topbar = document.querySelector(".topbar").getBoundingClientRect();
    const wrap = document
      .querySelector(".workspace-wrap")
      .getBoundingClientRect();
    return {
      contentWidth: content.width,
      contentLeft: content.left,
      topbarWidth: topbar.width,
      topbarLeft: topbar.left,
      wrapWidth: wrap.width,
      overflow:
        document.documentElement.scrollWidth >
        document.documentElement.clientWidth,
    };
  });
  assert.ok(
    Math.abs(layoutMetrics.topbarWidth - layoutMetrics.contentWidth) < 1,
  );
  assert.ok(
    Math.abs(layoutMetrics.topbarLeft - layoutMetrics.contentLeft) < 1,
  );
  assert.ok(layoutMetrics.wrapWidth > 1200);
  assert.equal(layoutMetrics.overflow, false);

  await page.getByRole("tab", { name: "Tổng quan" }).click();
  liveEvent = {
    id: "e-live",
    account: "lab",
    time: 1700000010,
    session_id: 34,
    tool: "kaggle_files",
    state: "running",
    pid: 101,
  };
  const liveRow = page.locator('tr[data-row-key="e-live"]');
  await liveRow.waitFor({ timeout: 5000 });
  assert.equal(await liveRow.getAttribute("data-fresh"), "true");
  await liveRow.locator('.status-badge[data-state="running"]').waitFor();

  liveEvent = { ...liveEvent, state: "done", duration: 0.42 };
  await page
    .locator('tr[data-row-key="e-live"][data-state-change="done"]')
    .waitFor({ timeout: 5000 });
  await liveRow.locator('.status-badge[data-state="done"]').waitFor();
  assert.notEqual(
    await liveRow
      .locator("td")
      .first()
      .evaluate((el) => getComputedStyle(el).animationName),
    "none",
  );
  liveEvent = null;

  await page.setViewportSize({ width: 375, height: 740 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.getByRole("tab", { name: "Hoạt động" }).click();
  const mobileEvent = page.locator('tr[data-row-key="e0"]');
  await mobileEvent.locator("time:visible").waitFor();
  await mobileEvent.locator("td:last-child svg").waitFor();
  assert.equal(await mobileEvent.locator("time:visible").count(), 1);
  assert.equal(
    await mobileEvent
      .locator(".status-badge-label")
      .evaluate((el) => getComputedStyle(el).animationName),
    "none",
  );
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Tìm session" }).fill("12");
  await page.getByRole("combobox", { name: "Tìm session" }).press("Enter");
  await page.getByRole("heading", { name: "a-long-test-session" }).waitFor();
  await page.reload();
  await page.getByRole("heading", { name: "a-long-test-session" }).waitFor();
  assert.equal(
    await page.locator("html[data-mantine-color-scheme=dark]").count(),
    1,
  );
  assert.equal(await page.evaluate(() => localStorage.dockSize), "46");
  await button("Theo dõi output").waitFor();
  assert.equal(
    await page.evaluate(
      () =>
        getComputedStyle(document.querySelector(".mantine-Tabs-tab"))
          .transitionDuration,
    ),
    "0s",
  );
  await button("Mở thanh bên").click();
  await dialog.getByText("Chỉ máy này").waitFor();
  const mobileAccount = button("Menu tài khoản · lab");
  await mobileAccount.click();
  await page.getByRole("menuitem", { name: "Chỉnh sửa tài khoản" }).click();
  await dialog.getByLabel("Tên hiển thị").waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await button("Mở thanh bên").click();
  await dialog.getByText("Chỉ máy này").waitFor();
  await button("Quản lý tài khoản").click();
  await page
    .getByRole("dialog", { name: "Quản lý tài khoản" })
    .getByLabel("Tên tài khoản cục bộ")
    .waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  await button("Kết nối").click();
  await dialog.getByRole("textbox", { name: "Tài khoản" }).click();
  await page.getByRole("option", { name: /lab/ }).click();
  await dialog.getByLabel("Session ID").fill("1234");
  await dialog.getByRole("button", { name: "Kết nối" }).click();
  await page.getByRole("heading", { name: "Session #1234" }).waitFor();
  await button("Theo dõi output").waitFor();
  assert.ok(
    await page.evaluate(() =>
      [
        ...document.querySelectorAll(
          ".work-area,.workspace-content,.kernel,.topbar",
        ),
      ].every((n) => n.scrollWidth <= n.clientWidth),
    ),
  );
  assert.deepEqual(opened, ["watch", "terminal"]);
  assert.deepEqual(closed, ["terminal", "watch"]);
  assert.deepEqual(errors, []);
  console.log("Dashboard browser tests passed");
}
(async () => {
  const browser = await chromium.launch(
    process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {},
  );
  try {
    await test(browser);
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
