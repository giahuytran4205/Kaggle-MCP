import { useTranslation } from "react-i18next";
import { memo, useCallback } from "react";
import {
  Group,
  Popover,
  RingProgress,
  Skeleton,
  Text,
  Stack,
  UnstyledButton,
} from "@mantine/core";
import * as Progress from "@radix-ui/react-progress";
import { ChevronUp, RefreshCw } from "lucide-react";
import { overlay } from "./motion";
import { usePoll } from "./client";
import { IconButton } from "./shared";

function minutes(duration) {
  const m = /^(?:(\d+) days?, )?(\d+):(\d+):(\d+(?:\.\d+)?)$/.exec(duration);
  return m
    ? (Number(m[1] || 0) * 24 + Number(m[2])) * 60 +
        Number(m[3]) +
        Number(m[4]) / 60
    : NaN;
}
function clock(value) {
  const n = Math.floor(value);
  return Math.floor(n / 60) + "h " + String(n % 60).padStart(2, "0") + "m";
}

export const Quota = memo(function Quota({ account, request, compact }) {
  const { t, i18n } = useTranslation();

  const quota = usePoll(
    useCallback(() => request("quota", { account }), [request, account]),
    300000,
  );
  const gpu = quota.data?.gpu;
  const total = minutes(gpu?.total_time_allowed),
    used = minutes(gpu?.time_used),
    reserved = minutes(gpu?.time_reserved);
  const remaining = Math.max(0, total - used - reserved);
  const pct = Math.min(100, ((used + reserved) * 100) / total);
  const reset = quota.data?.quota_refresh_time;
  const available = Number.isFinite(pct) && total > 0;
  const tint = pct >= 90 ? "var(--mantine-color-orange-6)" : "var(--meter)";
  const label = t("GPU quota") + " · " + account;
  const resets = reset ? new Date(reset.replace(" ", "T")) : null;
  const resetLabel =
    resets && Number.isFinite(resets.getTime())
      ? resets.toLocaleString(i18n.language, {
          day: "numeric",
          month: "short",
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        })
      : reset;
  return (
    <Popover
      width={253}
      position="top-start"
      offset={6}
      shadow="md"
      radius="lg"
      trapFocus
      returnFocus
      zIndex={410}
      transitionProps={{ transition: "pop-bottom-left", ...overlay }}
    >
      <Popover.Target>
        <UnstyledButton
          className="quota"
          aria-label={label}
          title={
            compact
              ? label +
                (available ? " · " + clock(remaining) + " " + t("left") : "")
              : undefined
          }
        >
          <RingProgress
            size={26}
            thickness={3}
            roundCaps
            rootColor="var(--meter-track)"
            sections={[{ value: available ? 100 - pct : 0, color: tint }]}
            aria-label={t("GPU quota")}
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={available ? Math.round(100 - pct) : undefined}
            aria-valuetext={
              available ? clock(remaining) + " " + t("left") : undefined
            }
          />
          <div className="quota-summary">
            <Group gap={6} wrap="nowrap">
              <Text fz={13} fw={550}>
                {t("GPU quota")}
              </Text>
              <Text fz={12} c="dimmed" truncate>
                {account}
              </Text>
            </Group>
            {quota.loading && !quota.data ? (
              <Skeleton height={13} width={95} />
            ) : (
              <Text fz={12} c={quota.failed ? "orange" : "dimmed"}>
                {available
                  ? clock(remaining) + " " + t("left")
                  : quota.failed
                    ? t("Retry")
                    : t("Unknown")}
              </Text>
            )}
          </div>
          <ChevronUp className="quota-chevron" size={15} />
        </UnstyledButton>
      </Popover.Target>
      <Popover.Dropdown className="quota-details">
        <Stack gap={10}>
          <Group justify="space-between" wrap="nowrap">
            <Text fw={550} size="sm" truncate title={label}>
              {label}
            </Text>
            <IconButton
              label={t("Refresh GPU quota")}
              icon={<RefreshCw size={14} />}
              onClick={quota.reload}
              loading={quota.loading}
            />
          </Group>
          {available ? (
            <>
              <Group align="baseline" justify="space-between" gap={4}>
                <Text fw={600} fz={16}>
                  {clock(remaining)}{" "}
                  <Text span fz={12} c="dimmed">
                    {t("left")}
                  </Text>
                </Text>
                <Text c="dimmed" size="xs">
                  / {clock(total)}
                </Text>
              </Group>
              <Progress.Root
                className="quota-track"
                value={100 - pct}
                aria-label={t("GPU quota")}
                getValueLabel={() => clock(remaining) + " " + t("left")}
              >
                <Progress.Indicator
                  style={{
                    background: tint,
                    transform: "translateX(-" + pct + "%)",
                  }}
                />
              </Progress.Root>
              {[
                [t("Used"), clock(used)],
                [t("Reserved"), clock(reserved)],
                [t("Resets"), resetLabel],
              ].map(
                ([title, value]) =>
                  value && (
                    <Group key={title} justify="space-between">
                      <Text c="dimmed" fz={12}>
                        {title}
                      </Text>
                      <Text fz={12}>{value}</Text>
                    </Group>
                  ),
              )}
            </>
          ) : quota.loading ? (
            <Skeleton height={70} />
          ) : (
            !quota.failed && (
              <Text size="xs" c="dimmed">
                {t("GPU quota unavailable from Kaggle.")}
              </Text>
            )
          )}
          {quota.failed && (
            <Text size="xs" c="orange">
              {t("Could not refresh GPU quota.")}
            </Text>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
});
