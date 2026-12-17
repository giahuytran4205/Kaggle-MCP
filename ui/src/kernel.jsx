import { memo } from "react";
import { useTranslation } from "react-i18next";
import { useRowChanges } from "./motion";
import {
  Alert,
  Button,
  Group,
  Paper,
  Skeleton,
  Stack,
  Text,
  ThemeIcon,
  Title,
} from "@mantine/core";
import { Cable, Clock3, Cpu, Radio, RefreshCw } from "lucide-react";
import { CopyButton, IconButton, State, fullTime, shortTime } from "./shared";

const getKernelId = (entry) => entry.id;
const getKernelState = (entry) => entry.execution_state;

export const Kernels = memo(function Kernels({
  kernels,
  watch,
  active,
  restore,
}) {
  const { t } = useTranslation();

  const entries = kernels.data ?? [];
  const { fresh, changed } = useRowChanges(
    entries,
    getKernelId,
    getKernelState,
    kernels.loading,
  );
  return (
    <section aria-label="Kernel">
      <Group gap={6} mb={6}>
        <Title order={2} size="h4">
          Kernel
        </Title>
        <IconButton
          label={t("Refresh kernels")}
          icon={<RefreshCw size={15} />}
          loading={kernels.loading}
          onClick={kernels.reload}
        />
      </Group>
      <Stack gap="xs">
        {kernels.loading && !entries.length && (
          <Skeleton
            height={68}
            role="status"
            aria-label={t("Loading kernels")}
          />
        )}
        {kernels.failed && (
          <Alert variant="outline" color="red" className="kernel-notice">
            <Group justify="space-between" gap="xs">
              <div>
                <Text size="sm" fw={550}>
                  {t("Could not load kernels")}
                </Text>
                <Text size="xs" c="dimmed">
                  {t("Check the account and session ID.")}
                </Text>
              </div>
              <Button size="compact-sm" onClick={kernels.reload}>
                {t("Retry")}
              </Button>
            </Group>
          </Alert>
        )}
        {!kernels.loading && !kernels.failed && !entries.length && (
          <Paper withBorder p="sm">
            <Text size="sm" c="dimmed">
              {t("No kernels in this session.")}
            </Text>
          </Paper>
        )}
        {entries.map((entry) => {
          const date = entry.last_activity
            ? new Date(entry.last_activity)
            : null;
          const watching = active === entry.id;
          return (
            <Paper
              component="article"
              className="kernel"
              key={entry.id}
              data-fresh={fresh.has(entry.id) ? "true" : undefined}
              data-state-change={changed.get(entry.id)?.state}
              withBorder
              radius="lg"
              p="sm"
            >
              <Group gap="sm" wrap="nowrap">
                <ThemeIcon
                  variant="light"
                  color="gray"
                  radius="lg"
                  size={34}
                  visibleFrom="xs"
                >
                  <Cpu size={19} strokeWidth={1.6} />
                </ThemeIcon>
                <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
                  <Group gap="xs">
                    <Title order={3} fz={15} fw={600}>
                      {entry.name || "Kernel"}
                    </Title>
                    <State value={entry.execution_state} />
                    <Group gap={1}>
                      <Text
                        title={entry.id}
                        c="dimmed"
                        size="xs"
                        ff="monospace"
                      >
                        {entry.id.slice(0, 8)}
                      </Text>
                      <CopyButton
                        value={entry.id}
                        label={t("Copy kernel ID")}
                      />
                    </Group>
                  </Group>
                  <Group gap={10} c="dimmed" fz="xs">
                    <Group gap={5}>
                      <Cable size={14} />
                      {entry.connections ?? "—"}{" "}
                      {t(
                        entry.connections === 1 ? "connection" : "connections",
                      )}
                    </Group>
                    {date && Number.isFinite(date.getTime()) && (
                      <Group gap={5} title={fullTime(date)}>
                        <Clock3 size={14} />
                        {t("Last activity")} <time>{shortTime(date)}</time>
                      </Group>
                    )}
                  </Group>
                </Stack>
              </Group>
              <Button
                variant={watching ? "light" : "default"}
                color="teal"
                leftSection={<Radio size={16} />}
                onClick={() => (watching ? restore() : watch(entry.id))}
              >
                {watching ? t("Open output") : t("Follow output")}
              </Button>
            </Paper>
          );
        })}
      </Stack>
    </section>
  );
});
