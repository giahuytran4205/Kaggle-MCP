import { memo, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import i18n from "./i18n";
import { easing, isMotionReduced, timing } from "./motion";
import {
  ActionIcon,
  Badge,
  Group,
  Loader,
  ThemeIcon,
  Tooltip,
  Text,
} from "@mantine/core";
import { useClipboard } from "@mantine/hooks";
import {
  Activity,
  Archive,
  ArrowDownToLine,
  ArrowUpFromLine,
  BookOpen,
  Check,
  CircleAlert,
  CircleCheck,
  Clock3,
  Code2,
  Copy,
  FileText,
  Gauge,
  Play,
  Radio,
  Terminal,
  User,
  Wrench,
} from "lucide-react";

const states = {
  done: ["teal", "Completed", CircleCheck],
  running: ["blue", "Running"],
  error: ["red", "Error", CircleAlert],
  busy: ["orange", "Busy", Activity],
  idle: ["teal", "Idle", CircleCheck],
  starting: ["blue", "Starting"],
  connecting: ["blue", "Connecting"],
  connected: ["teal", "Connected", CircleCheck],
  closed: ["gray", "Closed", Clock3],
  failed: ["red", "Disconnected", CircleAlert],
  dead: ["red", "Stopped", CircleAlert],
};
export const State = memo(function State({ value, dark = false }) {
  const { t } = useTranslation();
  const badgeRef = useRef(null);
  const prevRef = useRef(value);

  useLayoutEffect(() => {
    if (prevRef.current !== value) {
      prevRef.current = value;
      const el = badgeRef.current;
      if (el && !isMotionReduced() && typeof el.animate === "function") {
        el.animate(
          [
            { transform: "scale(0.94)" },
            { transform: "scale(1.04)", offset: 0.5 },
            { transform: "scale(1)" },
          ],
          { duration: timing.layout, easing },
        );
      }
    }
  }, [value]);

  const [color, label, Icon] = states[value] ?? [
    "gray",
    value || t("Unknown"),
    Clock3,
  ];
  return (
    <Badge
      ref={badgeRef}
      variant="light"
      color={color}
      c={dark ? color + ".3" : undefined}
      tt="none"
      fw={550}
      size="lg"
      radius="sm"
      className="status-badge"
      data-state={value}
      title={value}
      leftSection={
        <span className="status-badge-icon" key={value}>
          {Icon ? <Icon size={13} /> : <Loader size={12} color={color} />}
        </span>
      }
    >
      <span className="status-badge-label" key={value}>
        {states[value] ? t(label) : label}
      </span>
    </Badge>
  );
});

export const IconButton = memo(function IconButton({
  label,
  icon,
  tooltip = label,
  tooltipPosition,
  ...props
}) {
  return (
    <Tooltip label={tooltip} position={tooltipPosition}>
      <ActionIcon type="button" aria-label={label} {...props}>
        {icon}
      </ActionIcon>
    </Tooltip>
  );
});
export const CopyButton = memo(function CopyButton({
  value,
  label = i18n.t("Copy"),
}) {
  const { t } = useTranslation();

  const clipboard = useClipboard({ timeout: 1500 });
  return (
    <IconButton
      label={
        clipboard.copied
          ? t("Copied")
          : clipboard.error
            ? t("Copy failed")
            : label
      }
      icon={
        clipboard.copied ? (
          <Check className="copy-check" size={15} />
        ) : (
          <Copy size={14} />
        )
      }
      color={clipboard.copied ? "teal" : clipboard.error ? "red" : "gray"}
      onClick={() => clipboard.copy(String(value))}
    />
  );
});
const formats = Object.fromEntries(
  ["en", "vi"].map((lang) => [
    lang,
    {
      time: new Intl.DateTimeFormat(lang, {
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }),
      date: new Intl.DateTimeFormat(lang, {
        dateStyle: "short",
        timeStyle: "medium",
      }),
    },
  ]),
);
export const shortTime = (date) => formats[i18n.language].time.format(date);
export const fullTime = (date) => formats[i18n.language].date.format(date);

const operations = {
  kaggle_shell: Terminal,
  kaggle_open: BookOpen,
  kaggle_run: Code2,
  "job.run": Radio,
  "job.open": Play,
  kaggle_job: Radio,
  kaggle_transfer: ArrowUpFromLine,
  "job.upload": ArrowUpFromLine,
  "job.download": ArrowDownToLine,
  kaggle_notebook: BookOpen,
  kaggle_notebook_config: BookOpen,
  kaggle_files: FileText,
  kaggle_accounts: User,
  kaggle_quota: Gauge,
  kaggle_status: Archive,
};
export const Operation = memo(function Operation({ tool }) {
  const Icon = operations[tool] ?? Wrench;
  return (
    <Group component="span" gap="xs" wrap="nowrap">
      <ThemeIcon variant="transparent" size={20} color="gray" visibleFrom="xs">
        <Icon size={17} strokeWidth={1.7} />
      </ThemeIcon>
      <Text
        component="span"
        fz={13}
        fw={500}
        style={{ overflowWrap: "anywhere" }}
      >
        {tool}
      </Text>
    </Group>
  );
});
