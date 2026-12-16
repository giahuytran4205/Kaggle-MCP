import { useTranslation } from "react-i18next";
import { memo, useState, useEffect, useMemo } from "react";
import {
  Alert,
  Button,
  Collapse,
  Group,
  Pagination,
  Paper,
  Skeleton,
  Stack,
  Text,
} from "@mantine/core";
import { ChevronDown, Code2, FileSearch, ImageOff } from "lucide-react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import hljs from "highlight.js/lib/core";
import python from "highlight.js/lib/languages/python";
import { CopyButton, IconButton, State, fullTime, shortTime } from "./shared";

hljs.registerLanguage("python", python);
const pageSize = 6;
const cachedCells = 24;
const markup = {
  ALLOWED_TAGS:
    "table thead tbody tfoot tr th td caption colgroup div span p br pre code b i strong em s u ul ol li h1 h2 h3 h4 h5 h6 blockquote hr sub sup details summary kbd mark dl dt dd".split(
      " ",
    ),
  ALLOWED_ATTR: ["colspan", "rowspan", "scope", "open"],
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
};

const Source = memo(function Source({ code }) {
  const { t } = useTranslation();

  const highlighted = useMemo(
    () =>
      hljs.highlight(code, { language: "python", ignoreIllegals: true }).value,
    [code],
  );
  return (
    <pre className="source" tabIndex={0} aria-label={t("Python source")}>
      <code dangerouslySetInnerHTML={{ __html: highlighted }} />
    </pre>
  );
});

const Output = memo(function Output({ format, value }) {
  const { t } = useTranslation();

  const [broken, setBroken] = useState(null);
  if (format === "text/html" || format === "text/markdown") {
    const html =
      format === "text/html" ? value : marked.parse(value, { async: false });
    // Only allow static formatting. No attributes for navigation, styles or network access.
    const clean = DOMPurify.sanitize(html, markup);
    if (clean.trim())
      return (
        <div
          className="rich-output"
          dangerouslySetInnerHTML={{ __html: clean }}
        />
      );
  }
  if (["image/png", "image/jpeg", "image/svg+xml"].includes(format)) {
    const src =
      format === "image/svg+xml"
        ? "data:image/svg+xml;charset=utf-8," + encodeURIComponent(value)
        : "data:" + format + ";base64," + value;
    return broken === value ? (
      <Group c="dimmed" fz="sm">
        <ImageOff size={15} />
        {t("Image unavailable")}
      </Group>
    ) : (
      <img
        src={src}
        alt={t("Cell chart or image")}
        loading="lazy"
        onError={() => setBroken(value)}
      />
    );
  }
  return (
    <pre className={format === "stderr" ? "traceback" : ""}>
      {value.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")}
    </pre>
  );
});

function NotebookCell({ event, record, call, open }) {
  const { t } = useTranslation();

  const [hidden, setHidden] = useState(false);
  const cell = record?.cell;
  const result = record?.result;
  const code =
    cell?.code ??
    call?.args?.code ??
    record?.args?.code ??
    record?.args?.source;
  const count = result?.summary?.execution_count ?? result?.execution_count;
  const error = result?.error;
  const text = result?.output || result?.text || call?.result?.text;
  const outputs =
    cell?.captured || cell?.outputs?.length
      ? cell.outputs
      : text
        ? [
            {
              format: event.state === "error" ? "stderr" : "stdout",
              value: String(text),
            },
          ]
        : [];
  const date = new Date(event.time * 1000);
  return (
    <Paper
      component="article"
      className="notebook-cell"
      withBorder
      aria-label={"Cell " + (count ?? event.tool)}
    >
      <Group className="cell-header" justify="space-between" gap="xs">
        <Group gap="xs">
          <Code2 size={16} color="var(--mantine-primary-color-filled)" />
          <Text size="sm" fw={600}>
            Python
          </Text>
          <State value={event.state} />
          <Text size="xs" c="dimmed" title={fullTime(date)}>
            {shortTime(date)} · {event.account}{" "}
            {event.session_id ? " / #" + event.session_id : ""}
          </Text>
        </Group>
        <Group gap={2}>
          {code && <CopyButton value={code} label={t("Copy code")} />}
          <IconButton
            label={t("Details") + " " + event.tool}
            icon={<FileSearch size={16} />}
            onClick={() => open(event.id)}
          />
        </Group>
      </Group>
      <div className="cell-input">
        <span className="prompt">
          [{count ?? (event.state === "running" ? "*" : " ")}]
        </span>
        {typeof code === "string" ? (
          <Source code={code} />
        ) : (
          <Text size="sm" c="dimmed">
            {t("No source code recorded for this cell.")}
          </Text>
        )}
      </div>
      <Group className="output-header" gap={4}>
        <Button
          size="compact-xs"
          color="gray"
          variant="subtle"
          onClick={() => setHidden((v) => !v)}
          aria-expanded={!hidden}
          leftSection={<ChevronDown size={14} />}
        >
          Output
        </Button>
        <span className="fill" />
        {cell?.truncated && (
          <Text size="xs" c="orange">
            {t("Truncated")}
          </Text>
        )}
        {text && <CopyButton value={text} label={t("Copy text output")} />}
      </Group>
      <Collapse in={!hidden} inert={hidden}>
        <div className="cell-output" tabIndex={0} aria-label={t("Cell output")}>
          {outputs.map((o, i) => (
            <Output key={i + o.format} format={o.format} value={o.value} />
          ))}
          {error && !outputs.some((o) => o.format === "stderr") && (
            <pre className="traceback">
              {typeof error === "string"
                ? error
                : JSON.stringify(error, null, 2)}
            </pre>
          )}
          {!outputs.length && !error && (
            <Text size="sm" c="dimmed">
              {event.state === "running"
                ? t("Waiting for output…")
                : t("No output recorded.")}
            </Text>
          )}
        </div>
      </Collapse>
    </Paper>
  );
}

export function Notebook({ events, all, request, open, cache }) {
  const { t } = useTranslation();

  const [page, setPage] = useState(1);
  const total = Math.ceil(events.length / pageSize);
  const current = Math.min(page, total);
  const rows = events.slice((current - 1) * pageSize, current * pageSize);
  const pairs = rows.map((e) =>
    e.tool === "job.run"
      ? all.find(
          (a) =>
            a.tool === "kaggle_run" &&
            a.account === e.account &&
            a.job === e.job,
        )
      : null,
  );
  const selection = JSON.stringify(
    [...rows, ...pairs.filter(Boolean)].map((e) => [e.id, cellRevision(e)]),
  );
  const [snapshot, setSnapshot] = useState({});
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    const revisions = new Map(JSON.parse(selection));
    const ids = [...revisions.keys()].filter(
      (id) => cache.get(id)?.revision !== revisions.get(id),
    );
    if (!ids.length) return;
    request("cells", { ids })
      .then((items) => {
        if (!active) return;
        for (const id of ids) cache.delete(id);
        for (const item of items)
          cache.set(item.id, {
            revision: revisions.get(item.id),
            record: item,
          });
        while (cache.size > cachedCells)
          cache.delete(cache.keys().next().value);
        setSnapshot({ selection });
      })
      .catch(() => {
        if (active) setSnapshot({ failed: true });
      });
    return () => {
      active = false;
    };
  }, [cache, request, selection, retry]);
  if (snapshot.failed)
    return (
      <Alert color="red">
        {t("Could not load cells.")}{" "}
        <Button size="compact-sm" onClick={() => setRetry((n) => n + 1)}>
          {t("Retry")}
        </Button>
      </Alert>
    );
  return (
    <Stack gap="sm">
      {rows.map((event, i) =>
        cache.has(event.id) ? (
          <NotebookCell
            key={event.id}
            event={event}
            record={cache.get(event.id).record}
            call={cache.get(pairs[i]?.id)?.record}
            open={open}
          />
        ) : snapshot.selection === selection ? (
          <Alert key={event.id} color="gray">
            {t("This cell has expired from recent history.")}
          </Alert>
        ) : (
          <Skeleton
            key={event.id}
            height={138}
            aria-label={t("Loading cell")}
          />
        ),
      )}
      {total > 1 && (
        <Pagination
          size="sm"
          total={total}
          value={current}
          onChange={setPage}
          siblings={0}
        />
      )}
    </Stack>
  );
}

function cellRevision(event) {
  return JSON.stringify([event.time, event.state]);
}
