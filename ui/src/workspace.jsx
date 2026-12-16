import { motion } from "motion/react";
import { useTranslation } from "react-i18next";
import { useCallback, useState } from "react";
import {
  Button,
  Group,
  Tabs,
  Text,
  Title,
  useMantineColorScheme,
} from "@mantine/core";
import {
  Activity,
  ArrowRight,
  Code2,
  LayoutDashboard,
  Radio,
  Search,
  Terminal,
  UserRound,
} from "lucide-react";
import { EventTable, History } from "./activity";
import { readPreference, usePoll } from "./client";
import { ConsoleLayout, ConsoleDock } from "./console";
import { Kernels } from "./kernel";
import { CopyButton } from "./shared";

export function Workspace({
  scope,
  session,
  title,
  profile,
  events,
  loading,
  request,
  tab,
  setTab,
  wide,
  open,
  modal,
  onShell,
  shellRunning,
  search,
}) {
  const { t } = useTranslation();

  const { colorScheme } = useMantineColorScheme();
  const [kernel, setKernel] = useState(null);
  const [filters, setFilters] = useState({});
  const [cellRecords] = useState(() => new Map());
  const [logEpoch, setLogEpoch] = useState(0);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [shell, setShell] = useState(false);
  const [pane, setPane] = useState(null);
  const [expanded, setExpanded] = useState(false);
  const readKernels = useCallback(
    () => request("kernels", { account: scope.account, sid: scope.id }),
    [request, scope.account, scope.id],
  );
  const kernels = usePoll(scope.id ? readKernels : null, 30000);

  function showPane(next) {
    setPane(
      wide &&
        readPreference("kaggle.split", false) &&
        (next === "bash" ? kernel : terminalOpen)
        ? "split"
        : next,
    );
  }
  function watch(id) {
    setKernel(id);
    setLogEpoch((previous) => previous + 1);
    showPane("output");
  }
  function stopLog() {
    setKernel(null);
    setPane(terminalOpen ? "bash" : null);
    setExpanded(false);
  }
  function openTerminal() {
    setTerminalOpen(true);
    showPane("bash");
  }
  function closeTerminal() {
    const finish = () => {
      setShell(false);
      onShell(false);
      setTerminalOpen(false);
      setPane(kernel ? "output" : null);
      setExpanded(false);
    };
    if (shellRunning)
      modal.confirm({
        title: t("Close Bash?"),
        content: t("Commands running in this terminal may stop."),
        okText: t("Close Bash"),
        cancelText: t("Cancel"),
        onOk: finish,
      });
    else finish();
  }

  const items = [
    ...(scope.id
      ? [{ key: "overview", icon: LayoutDashboard, label: t("Overview") }]
      : []),
    { key: "events", icon: Activity, label: t("Activity") },
    { key: "cells", icon: Code2, label: t("Cell") },
  ];

  return (
    <ConsoleLayout
      shown={Boolean(pane)}
      expanded={expanded}
      dock={
        <ConsoleDock
          request={request}
          scope={scope}
          kernel={kernel}
          logEpoch={logEpoch}
          retryLog={() => watch(kernel)}
          stopLog={stopLog}
          pane={pane}
          selectPane={(value) => {
            setPane(value);
            localStorage.setItem(
              "kaggle.split",
              JSON.stringify(value === "split"),
            );
          }}
          terminalOpen={terminalOpen}
          shell={shell}
          start={() => {
            setShell(true);
            onShell(true);
          }}
          connected={onShell}
          close={closeTerminal}
          hide={() => {
            setExpanded(false);
            setPane(null);
          }}
          wide={wide}
          expanded={expanded}
          setExpanded={setExpanded}
        />
      }
    >
      <div className="workspace-content">
        <div className="workspace-wrap">
          <Group
            justify="space-between"
            wrap="nowrap"
            gap="sm"
            align="flex-start"
            mb="sm"
          >
            <WorkspaceTitle
              title={title}
              scope={scope}
              session={session}
              profile={profile}
            />
            <Group className="header-actions" gap="xs" wrap="nowrap">
              {scope.id ? (
                <>
                  {kernel && !pane && (
                    <Button
                      onClick={() => showPane("output")}
                      leftSection={<Radio size={15} />}
                    >
                      Output
                    </Button>
                  )}
                  <Button
                    className="terminal-launch"
                    aria-label="Terminal"
                    title="Terminal"
                    color="dark"
                    variant={colorScheme === "dark" ? "white" : "filled"}
                    leftSection={<Terminal size={17} />}
                    onClick={openTerminal}
                    rightSection={
                      shellRunning ? (
                        <Radio color="var(--mantine-color-teal-4)" size={15} />
                      ) : null
                    }
                  >
                    Terminal
                  </Button>
                </>
              ) : (
                <Button onClick={search} leftSection={<Search size={16} />}>
                  {t("Find session")}
                </Button>
              )}
            </Group>
          </Group>
          <Tabs value={tab} onChange={setTab} keepMounted={false}>
            <Tabs.List aria-label={t("View")} mb="sm">
              {items.map(({ key, label, icon: Icon }) => (
                <Tabs.Tab
                  value={key}
                  key={key}
                  leftSection={<Icon size={16} />}
                >
                  {label}
                  {key === tab && (
                    <motion.span
                      aria-hidden="true"
                      layoutId="workspace-tab"
                      className="tab-indicator"
                    />
                  )}
                </Tabs.Tab>
              ))}
            </Tabs.List>
            {items.map(({ key }) => (
              <Tabs.Panel key={key} value={key}>
                {key === "overview" ? (
                  <>
                    <Kernels
                      kernels={kernels}
                      watch={watch}
                      active={kernel}
                      restore={() => showPane("output")}
                    />
                    <section>
                      <Group
                        className="recent-title"
                        justify="space-between"
                        wrap="nowrap"
                        gap={4}
                        mt="md"
                        mb={6}
                      >
                        <Title order={2} size="h4">
                          {t("Recent activity")}
                        </Title>
                        <Button
                          size="compact-sm"
                          variant="subtle"
                          color="gray"
                          rightSection={<ArrowRight size={15} />}
                          onClick={() => setTab("events")}
                        >
                          {t("View all")}
                        </Button>
                      </Group>
                      <EventTable
                        events={events.slice(0, 8)}
                        loading={loading}
                        open={open}
                      />
                    </section>
                  </>
                ) : (
                  <History
                    cellRecords={cellRecords}
                    request={request}
                    events={events}
                    loading={loading}
                    open={open}
                    cells={key === "cells"}
                    scope={scope}
                    search={filters[key]}
                    changeSearch={(value) =>
                      setFilters((prev) => ({ ...prev, [key]: value }))
                    }
                  />
                )}
              </Tabs.Panel>
            ))}
          </Tabs>
        </div>
      </div>
    </ConsoleLayout>
  );
}
function WorkspaceTitle({ title, scope, session, profile }) {
  const { t } = useTranslation();

  return (
    <div style={{ minWidth: 0 }}>
      <Title order={1} className="session-title">
        {title}
      </Title>
      <Group gap={6} c="dimmed" mt={2} fz={12}>
        {scope.id ? (
          <>
            <UserRound size={14} />
            {session?.slug.split("/")[0] ??
              profile?.username ??
              scope.account}{" "}
            ·
            <Group gap={0} wrap="nowrap">
              <Text ff="monospace" size="xs">
                #{scope.id}
              </Text>
              <CopyButton label={t("Copy session ID")} value={scope.id} />
            </Group>
          </>
        ) : scope.account ? (
          t("MCP activity for this account")
        ) : (
          t("MCP activity on this device")
        )}
      </Group>
    </div>
  );
}
