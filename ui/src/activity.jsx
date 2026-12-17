import { useTranslation } from "react-i18next";
import i18n from "./i18n";
import { Notebook } from "./notebook";
import {
  memo,
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useListFlip, useRowChanges } from "./motion";
import {
  Accordion,
  Alert,
  Button,
  Code,
  Drawer,
  Group,
  Pagination,
  Paper,
  SegmentedControl,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  UnstyledButton,
  VisuallyHidden,
} from "@mantine/core";
import { ArrowRight, ChevronRight, Search } from "lucide-react";
import { CopyButton, Operation, State, fullTime, shortTime } from "./shared";

const pageSize = 15;
const getEventId = (event) => event.id;
const getEventState = (event) => event.state;

export const EventTable = memo(function EventTable({
  events,
  loading,
  open,
  scope,
  searching = false,
  empty = i18n.t("No MCP activity yet"),
}) {
  const { t } = useTranslation();

  const [page, setPage] = useState(1);
  const total = Math.ceil(events.length / pageSize);
  const index = Math.max(1, Math.min(page, total));
  const prevPageRef = useRef(index);
  const pageChanged = prevPageRef.current !== index;
  useEffect(() => {
    prevPageRef.current = index;
  }, [index]);
  const tbodyRef = useRef(null);
  const showSession = scope && !scope.id;
  const visible = events.slice((index - 1) * pageSize, index * pageSize);
  const { fresh, changed } = useRowChanges(
    events,
    getEventId,
    getEventState,
    loading,
  );
  useListFlip(
    tbodyRef,
    visible.map((e) => e.id).join(","),
    searching || pageChanged,
  );
  const today = new Date().toDateString();
  if (loading && !events.length)
    return (
      <Skeleton height={120} role="status" aria-label={t("Loading activity")} />
    );
  if (!visible.length)
    return (
      <Stack
        className="activity-empty"
        align="flex-start"
        gap="xs"
        c="dimmed"
        fz="sm"
      >
        {empty}
      </Stack>
    );
  return (
    <Paper withBorder radius="lg" className="events-table">
      <Table
        highlightOnHover
        horizontalSpacing={{ base: "xs", sm: "md" }}
        verticalSpacing="sm"
      >
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("Operation")}</Table.Th>
            {showSession && (
              <Table.Th visibleFrom="lg">{t("Account / Session")}</Table.Th>
            )}
            <Table.Th>{t("Status")}</Table.Th>
            <Table.Th visibleFrom="sm">{t("Duration")}</Table.Th>
            <Table.Th visibleFrom="xs">{t("Time")}</Table.Th>
            <Table.Th w={38}>
              <VisuallyHidden>{t("Details")}</VisuallyHidden>
            </Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody ref={tbodyRef}>
          {visible.map((event) => {
            const date = new Date(event.time * 1000);
            const sameDay = date.toDateString() === today;
            const timestamp = (
              <time title={fullTime(date)} dateTime={date.toISOString()}>
                {sameDay ? shortTime(date) : fullTime(date)}
              </time>
            );
            const session = event.session_id
              ? "#" + event.session_id
              : event.session;
            return (
              <Table.Tr
                key={event.id}
                data-row-key={event.id}
                data-flip-key={event.id}
                data-fresh={fresh.has(event.id) ? "true" : undefined}
                data-state-change={changed.get(event.id)?.state}
                onClick={() => open(event.id)}
              >
                <Table.Td>
                  <UnstyledButton
                    aria-label={event.tool}
                    aria-haspopup="dialog"
                  >
                    <Operation tool={event.tool} />
                  </UnstyledButton>
                  {showSession && (
                    <Text hiddenFrom="lg" size="xs" c="dimmed">
                      {[event.account, session].filter(Boolean).join(" · ")}
                    </Text>
                  )}
                  <Text hiddenFrom="xs" size="xs" c="dimmed">
                    {timestamp}
                  </Text>
                </Table.Td>
                {showSession && (
                  <Table.Td visibleFrom="lg">
                    {event.account}
                    {session && (
                      <Text size="xs" c="dimmed" ff="monospace">
                        {session}
                      </Text>
                    )}
                  </Table.Td>
                )}
                <Table.Td>
                  <State value={event.state} />
                </Table.Td>
                <Table.Td visibleFrom="sm" c="dimmed">
                  {event.duration == null ? (
                    "—"
                  ) : (
                    <span className="value-reveal">
                      {event.duration.toFixed(2) + " s"}
                    </span>
                  )}
                </Table.Td>
                <Table.Td visibleFrom="xs" c="dimmed">
                  {timestamp}
                </Table.Td>
                <Table.Td c="dimmed">
                  <ChevronRight size={15} aria-hidden="true" />
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      {total > 1 && (
        <Group justify="flex-end" p="sm">
          <Pagination
            total={total}
            size="sm"
            value={index}
            onChange={setPage}
            siblings={0}
            getControlProps={(control) => ({
              "aria-label":
                control === "previous" ? t("Previous page") : t("Next page"),
            })}
          />
        </Group>
      )}
    </Paper>
  );
});
const filters = (t) => [
  { label: t("All"), value: "all" },
  { label: t("Running"), value: "running" },
  { label: t("Completed"), value: "done" },
  { label: t("Error"), value: "error" },
];

export const History = memo(function History({
  cellRecords,
  events,
  loading,
  open,
  cells,
  scope,
  search,
  changeSearch,
  request,
}) {
  const { t } = useTranslation();

  const { query = "", filter = "all" } = search ?? {};
  const deferredQuery = useDeferredValue(query);
  const q = deferredQuery.trim().toLowerCase();
  const searching = Boolean(query.trim());
  const filterOptions = useMemo(() => filters(t), [t]);
  const matches = useMemo(() => {
    const jobs = new Set(
      events.filter((e) => e.tool === "job.run").map((e) => e.job),
    );
    return events.filter(
      (e) =>
        (!cells ||
          e.tool === "job.run" ||
          (e.tool === "kaggle_notebook" && e.has_code) ||
          (e.tool === "kaggle_run" && !jobs.has(e.job))) &&
        (filter === "all" || e.state === filter) &&
        [e.tool, e.account, e.session_id, e.session, e.job, e.slug]
          .join(" ")
          .toLowerCase()
          .includes(q),
    );
  }, [events, cells, filter, q]);
  return (
    <section className="history" data-searching={searching}>
      <Group mb="sm" gap="xs">
        <TextInput
          type="search"
          aria-label={t("Search activity")}
          placeholder={t("Find a tool, job or account…")}
          leftSection={<Search size={16} />}
          value={query}
          onChange={(e) => changeSearch({ filter, query: e.target.value })}
          w={{ base: "100%", sm: 274 }}
        />
        <SegmentedControl
          data={filterOptions}
          value={filter}
          aria-label={t("Filter by status")}
          onChange={(value) => changeSearch({ query, filter: value })}
          w={{ base: "100%", sm: "auto" }}
        />
        <Text ml="auto" c="dimmed" size="xs" visibleFrom="lg">
          {matches.length} {t(matches.length === 1 ? "record" : "records")}
        </Text>
      </Group>
      {cells && matches.length ? (
        <Notebook
          key={filter + ":" + q}
          cache={cellRecords}
          events={matches}
          all={events}
          request={request}
          open={open}
          searching={searching}
        />
      ) : (
        <EventTable
          key={filter + ":" + q}
          scope={scope}
          events={matches}
          loading={loading}
          open={open}
          searching={searching}
          empty={
            q || filter !== "all" ? (
              <>
                <span>{t("No matching results")}</span>
                <Button variant="subtle" onClick={() => changeSearch({})}>
                  {t("Clear filters")}
                </Button>
              </>
            ) : cells ? (
              t("No cells recorded yet")
            ) : (
              t("No MCP activity yet")
            )
          }
        />
      )}
    </section>
  );
});

function CodeBlock({ title, value }) {
  const { t } = useTranslation();

  if (value == null) return null;
  const text =
    typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <section>
      <Group mb={5} justify="space-between">
        <Text size="sm" fw={600}>
          {title}
        </Text>
        <CopyButton
          value={text}
          label={t("Copy") + " " + title.toLowerCase()}
        />
      </Group>
      <Code block mah="43dvh" className="code-block">
        {text || t("No output.")}
      </Code>
    </section>
  );
}
export const ActivityDetail = memo(function ActivityDetail({
  id,
  events,
  request,
  close,
  choose,
  scope,
}) {
  const { t } = useTranslation();

  const summary = id ? events.find((event) => event.id === id) : null;
  const counterpart =
    summary?.tool === "kaggle_run"
      ? "job.run"
      : summary?.tool === "job.run"
        ? "kaggle_run"
        : null;
  const related =
    id && counterpart && summary.job
      ? events.find(
          (event) => event.job === summary.job && event.tool === counterpart,
        )
      : null;
  // The journal updates the summary while a job emits new output.
  const relatedId = related?.id;
  const revision = id ? JSON.stringify([summary, related]) : "";
  const [payload, setPayload] = useState(null);
  const [error, setError] = useState(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!id) {
      setPayload(null);
      setError(null);
      return;
    }
    let active = true;
    setError(null);
    Promise.all([
      request("events", { id }),
      relatedId ? request("events", { id: relatedId }).catch(() => null) : null,
    ])
      .then(([event, pair]) => {
        if (active) setPayload({ id, event, pair });
      })
      .catch(() => {
        if (active) setError(id);
      });
    return () => {
      active = false;
    };
  }, [id, relatedId, revision, request, retry]);

  const current = payload?.id === id ? payload : null;
  const event = current?.event;
  const pair = current?.pair;
  const args = event?.args ?? pair?.args;
  const command = args?.code ?? args?.source ?? args?.command;
  const executionError = event?.result?.error ?? pair?.result?.error;
  const output =
    event?.tool === "kaggle_run"
      ? (pair?.result?.output ?? event.result?.text)
      : event?.result?.output;
  const metadata = useMemo(
    () =>
      event
        ? [
            [t("Account"), event.account],
            [
              "Session",
              event.session_id ? "#" + event.session_id : event.session,
            ],
            [t("Time"), fullTime(new Date(event.time * 1000))],
            [
              t("Duration"),
              event.duration != null ? event.duration.toFixed(2) + " s" : null,
            ],
            ["Job", event.job],
            ["PID", event.pid],
          ]
            .filter(([, value]) => value != null)
            .map(([label, children]) => ({ key: label, label, children }))
        : [],
    [event, t],
  );

  return (
    <Drawer
      opened={!!id}
      onClose={close}
      title={
        <Group gap="xs">
          {event?.tool ?? summary?.tool ?? t("Activity details")}
          {event && <State value={event.state} />}
        </Group>
      }
    >
      {id && error === id && (
        <Alert color="red">
          {t("Could not load this record")}{" "}
          <Button onClick={() => setRetry((n) => n + 1)}>{t("Retry")}</Button>
        </Alert>
      )}
      {id && !event && error !== id && (
        <Skeleton
          height={200}
          role="status"
          aria-label={t("Loading details")}
        />
      )}
      {event && (
        <Stack>
          <Table withRowBorders={false}>
            <Table.Tbody>
              {metadata.map(({ label, children }) => (
                <Table.Tr key={label}>
                  <Table.Td w={120} c="dimmed">
                    {label}
                  </Table.Td>
                  <Table.Td style={{ overflowWrap: "anywhere" }}>
                    {children}
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
          {event.session_id &&
            (!scope.id ||
              scope.account !== event.account ||
              scope.id !== event.session_id) && (
              <Button
                leftSection={<ArrowRight size={15} />}
                onClick={() => {
                  close();
                  choose(event.account, event.session_id);
                }}
              >
                {t("Open session")}
              </Button>
            )}
          {command != null && (
            <CodeBlock
              title={args.command ? t("Bash command") : t("Cell")}
              value={command}
            />
          )}
          {output != null && <CodeBlock title="Output" value={output} />}
          {executionError != null && (
            <CodeBlock title={t("Error")} value={executionError} />
          )}
          {event.result?.exit_code != null && (
            <small>
              {t("Exit code")} {event.result.exit_code}
              {event.result.timed_out ? " · " + t("Timed out") : ""}
              {event.result.truncated ? " · " + t("Output truncated") : ""}
            </small>
          )}
          {command == null && <CodeBlock title={t("Arguments")} value={args} />}
          {output == null && executionError == null && (
            <CodeBlock title={t("Result")} value={event.result} />
          )}
          <Accordion>
            <Accordion.Item value="details">
              <Accordion.Control>{t("Technical details")}</Accordion.Control>
              <Accordion.Panel>
                {command != null && (
                  <CodeBlock title={t("Raw arguments")} value={args} />
                )}
                <CodeBlock title={t("Raw result")} value={event.result} />
                <CodeBlock title={t("Related record")} value={pair?.result} />
              </Accordion.Panel>
            </Accordion.Item>
          </Accordion>
        </Stack>
      )}
    </Drawer>
  );
});
