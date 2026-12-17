import { useTranslation } from "react-i18next";
import { readPreference } from "./client";
import { motion } from "motion/react";
import { Quota } from "./quota";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Group,
  Kbd,
  Menu,
  Modal,
  NavLink,
  ScrollArea,
  Select,
  Stack,
  Text,
  TextInput,
  Tooltip,
  UnstyledButton,
} from "@mantine/core";
import { Command } from "cmdk";
import {
  Activity,
  UserRound,
  UserRoundCog,
  ArrowDown,
  ArrowUp,
  ChevronDown,
  Check,
  CornerDownLeft,
  Pin,
  Settings,
  Plus,
  Pencil,
  LockKeyhole,
  Notebook,
  RefreshCw,
  Search,
} from "lucide-react";
import { IconButton } from "./shared";

const modifier = navigator.platform.includes("Mac") ? "⌘" : "Ctrl";

export const sidebarSize = { min: 228, max: 420, initial: 248 };

export function SidebarResize({ width, setWidth, setDragging }) {
  const { t } = useTranslation();
  const drag = useRef(null);
  const resize = (value) =>
    setWidth(
      Math.max(sidebarSize.min, Math.min(sidebarSize.max, Math.round(value))),
    );
  const finish = () => {
    drag.current = null;
    setDragging(false);
  };
  return (
    <div
      className="divider-handle sidebar-resize"
      role="separator"
      tabIndex={0}
      aria-label={t("Sidebar width")}
      aria-controls="session-sidebar"
      aria-orientation="vertical"
      aria-valuemin={sidebarSize.min}
      aria-valuemax={sidebarSize.max}
      aria-valuenow={width}
      onPointerDown={(event) => {
        if (!event.isPrimary || event.button !== 0) return;
        event.currentTarget.focus({ preventScroll: true });
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { x: event.clientX, width };
        setDragging(true);
      }}
      onPointerMove={(event) => {
        if (drag.current)
          resize(drag.current.width + event.clientX - drag.current.x);
      }}
      onLostPointerCapture={finish}
      onDoubleClick={() => resize(sidebarSize.initial)}
      onKeyDown={(event) => {
        const next = {
          ArrowLeft: width - 16,
          ArrowRight: width + 16,
          Home: sidebarSize.min,
          End: sidebarSize.max,
        }[event.key];
        if (next == null) return;
        event.preventDefault();
        resize(next);
      }}
    />
  );
}

export function SidebarToggle({ expanded, onClick, ref }) {
  const { t } = useTranslation();
  const label = expanded ? t("Collapse sidebar") : t("Open sidebar");
  return (
    <IconButton
      ref={ref}
      tooltipPosition="right"
      label={label}
      tooltip={label + " · " + modifier + " B"}
      className="sidebar-toggle"
      aria-keyshortcuts="Control+B Meta+B"
      aria-expanded={expanded}
      aria-controls="session-sidebar"
      icon={
        <svg
          className="sidebar-icon"
          width="21"
          height="21"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.7"
          strokeLinecap="round"
          aria-hidden="true"
        >
          <rect x="3" y="4" width="18" height="16" rx="2.5" />
          <line
            className="sidebar-icon-divider"
            x1="9"
            x2="9"
            y1="4"
            y2="20"
            vectorEffect="non-scaling-stroke"
            strokeWidth="1.5"
          />
        </svg>
      }
      onClick={onClick}
    />
  );
}

function RailAction({ label, icon: Icon, onClick, compact, active, hint }) {
  return (
    <Tooltip label={label} position="right" disabled={!compact}>
      <UnstyledButton
        onClick={onClick}
        className="rail-action"
        aria-label={label}
        aria-current={active ? "page" : undefined}
      >
        <Icon size={18} strokeWidth={1.75} />
        <span className="rail-label">{label}</span>
        {hint && <span className="shortcut">{hint}</span>}
      </UnstyledButton>
    </Tooltip>
  );
}

const ProfileSessions = memo(function ProfileSessions({
  profile,
  scope,
  select,
}) {
  const { t } = useTranslation();

  const { account, sessions } = profile;
  const [all, setAll] = useState(false);
  const pinKey = "pinnedSessions." + account;
  const [pinned, setPinned] = useState(() => {
    const ids = readPreference(pinKey, []);
    return Array.isArray(ids) ? ids : [];
  });
  function togglePin(id) {
    const next = pinned.includes(id)
      ? pinned.filter((item) => item !== id)
      : [id, ...pinned];
    localStorage.setItem(pinKey, JSON.stringify(next));
    setPinned(next);
  }
  const order = useMemo(
    () => new Map(pinned.map((id, i) => [id, i])),
    [pinned],
  );
  const sorted = useMemo(
    () =>
      pinned.length
        ? [...sessions].sort(
            (a, b) =>
              (order.get(a.id) ?? Infinity) - (order.get(b.id) ?? Infinity),
          )
        : sessions,
    [sessions, pinned.length, order],
  );
  const visible = useMemo(
    () =>
      sorted.filter(
        (s, i) =>
          all ||
          i < 4 ||
          order.has(s.id) ||
          (scope.account === account && scope.id === s.id),
      ),
    [sorted, all, order, scope.account, scope.id, account],
  );
  return (
    <Stack className="session-tree" gap={2}>
      <NavLink
        component="button"
        label={t("Account activity")}
        active={scope.account === account && !scope.id}
        leftSection={<Activity size={15} />}
        onClick={() => select(account, 0)}
      />
      {visible.map((s) => {
        const active = scope.account === account && s.id === scope.id;
        const fixed = order.has(s.id);
        const name = s.slug.split("/").at(-1);
        return (
          <motion.div
            layout="position"
            layoutDependency={pinned}
            key={s.id}
            className="session-link"
            data-pinned={fixed}
          >
            <NavLink
              component="button"
              title={s.slug + " · #" + s.id}
              active={active}
              aria-current={active ? "page" : undefined}
              leftSection={<Notebook size={15} />}
              label={
                <Text component="span" fz="inherit" truncate>
                  {name}
                </Text>
              }
              onClick={() => select(account, s.id)}
            />
            <IconButton
              className="pin-session"
              label={
                (fixed ? t("Unpin session") : t("Pin session")) + " · " + name
              }
              icon={
                <Pin
                  key={String(fixed)}
                  size={14}
                  fill={fixed ? "currentColor" : "none"}
                />
              }
              onClick={() => togglePin(s.id)}
            />
          </motion.div>
        );
      })}
      {(all || sessions.length > visible.length) && (
        <NavLink
          component="button"
          c="dimmed"
          leftSection={all ? <ArrowUp size={14} /> : <ArrowDown size={14} />}
          label={all ? t("Show less") : t("View all (") + sessions.length + ")"}
          onClick={() => setAll(!all)}
        />
      )}
    </Stack>
  );
});

export const Sidebar = memo(function Sidebar({
  profiles,
  scope,
  choose,
  search,
  refresh,
  loading,
  onSelected,
  mobile = false,
  request,
  quotaAccount,
  selectedProfile,
  editAccount,
  manage,
  settings,
  compact = false,
  toggle,
  toggleRef,
  connect,
}) {
  const { t } = useTranslation();

  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  useEffect(() => {
    if (compact) setAccountMenuOpen(false);
  }, [compact]);

  function select(account, id) {
    choose(account, id);
    onSelected?.();
  }
  return (
    <div className="sidebar" data-compact={compact} id="session-sidebar">
      {!mobile && (
        <div className="rail-heading">
          <SidebarToggle ref={toggleRef} expanded={!compact} onClick={toggle} />
          <span className="local-label" title="127.0.0.1">
            <LockKeyhole size={12} />
            {t("This device only")}
          </span>
        </div>
      )}
      <div className="rail-actions">
        {!mobile && (
          <RailAction
            label={t("Connect to session")}
            icon={Plus}
            onClick={connect}
            compact={compact}
          />
        )}
        <RailAction
          label={t("Find session")}
          icon={Search}
          onClick={search}
          compact={compact}
          hint={!mobile && modifier + " K"}
        />
        <RailAction
          label={t("All activity")}
          icon={Activity}
          active={!scope.account}
          onClick={() => select("", 0)}
          compact={compact}
        />
      </div>
      <div className="account-group" inert={compact}>
        {selectedProfile && (
          <Menu
            opened={accountMenuOpen && !compact}
            onChange={setAccountMenuOpen}
            position="bottom-start"
            width="target"
            shadow="sm"
            offset={5}
            zIndex={450}
          >
            <Menu.Target>
              <UnstyledButton
                className="selected-account"
                aria-label={t("Account menu") + " · " + selectedProfile.account}
              >
                <span className="selected-account-text">
                  <Text component="span" truncate size="sm" fw={600}>
                    {selectedProfile.display_name || selectedProfile.account}
                  </Text>
                  <Text component="span" truncate size="xs" c="dimmed">
                    {selectedProfile.logged_in
                      ? selectedProfile.username || t("Signed in")
                      : t("Signed out")}
                  </Text>
                </span>
                <ChevronDown
                  className="account-chevron"
                  size={15}
                  aria-hidden="true"
                />
              </UnstyledButton>
            </Menu.Target>
            <Menu.Dropdown className="account-menu">
              <Menu.Item
                leftSection={<Pencil size={15} />}
                onClick={() => editAccount(selectedProfile.account)}
              >
                {t("Edit account")}
              </Menu.Item>
              <Menu.Divider />
              <Menu.Label>{t("Switch account")}</Menu.Label>
              {profiles.map((profile) => {
                const current = profile.account === selectedProfile.account;
                return (
                  <Menu.Item
                    key={profile.account}
                    leftSection={<UserRound size={15} />}
                    onClick={() => {
                      if (!current) select(profile.account, 0);
                    }}
                    aria-current={current ? "true" : undefined}
                    rightSection={current ? <Check size={15} /> : null}
                    title={profile.account}
                  >
                    <Text truncate size="sm">
                      {profile.display_name || profile.account}
                    </Text>
                    {profile.display_name && (
                      <Text truncate size="xs" c="dimmed">
                        {profile.account}
                      </Text>
                    )}
                  </Menu.Item>
                );
              })}
              <Menu.Divider />
              <Menu.Item
                leftSection={<RefreshCw size={15} />}
                disabled={loading}
                onClick={refresh}
              >
                {t("Refresh accounts")}
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
        )}
        <ScrollArea
          type="hover"
          scrollbarSize={4}
          style={{ flex: 1, minHeight: 0 }}
        >
          {!profiles.length && (
            <Button
              variant="subtle"
              color="gray"
              onClick={manage}
              leftSection={<Plus size={15} />}
            >
              {t("Add account")}
            </Button>
          )}
          {selectedProfile && (
            <ProfileSessions
              key={selectedProfile.account}
              profile={selectedProfile}
              {...{ scope, select }}
            />
          )}
        </ScrollArea>
      </div>
      <div className="rail-bottom">
        {profiles.some((p) => p.logged_in && p.account === quotaAccount) && (
          <Quota
            key={quotaAccount}
            account={quotaAccount}
            request={request}
            compact={compact}
          />
        )}
        <RailAction
          icon={UserRoundCog}
          label={t("Manage accounts")}
          compact={compact}
          onClick={manage}
        />
        <RailAction
          icon={Settings}
          label={t("Settings")}
          compact={compact}
          onClick={settings}
        />
        {mobile && (
          <span className="local-label">
            <LockKeyhole size={12} />
            {t("This device only")}
          </span>
        )}
      </div>
    </div>
  );
});

export const SearchDialog = memo(function SearchDialog({
  open,
  close,
  profiles,
  choose,
}) {
  const { t } = useTranslation();

  const sessions = useMemo(
    () =>
      profiles
        .flatMap((p) =>
          p.sessions.map((s) => ({
            ...s,
            account: p.account,
            displayName: p.display_name,
            username: p.username,
          })),
        )
        .sort((a, b) => b.id - a.id),
    [profiles],
  );
  return (
    <Modal
      opened={open}
      onClose={close}
      title={t("Find session")}
      size="lg"
      centered={false}
      yOffset="12dvh"
    >
      <Command label={t("Find session")} loop>
        <Command.Input asChild>
          <TextInput
            data-autofocus
            autoComplete="off"
            leftSection={<Search size={17} />}
            placeholder={t("Notebook, account or ID…")}
          />
        </Command.Input>
        <Command.List>
          <Command.Empty>
            <Text ta="center" c="dimmed" size="sm" py="lg">
              {t("No sessions found")}
            </Text>
          </Command.Empty>
          {sessions.map((s) => (
            <Command.Item
              key={s.account + "/" + s.id}
              value={[s.account, s.id, s.slug, s.username, s.displayName].join(
                " ",
              )}
              onSelect={() => {
                close();
                choose(s.account, s.id);
              }}
            >
              <Group wrap="nowrap" gap="sm">
                <Notebook size={17} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <Text size="sm" fw={550} truncate>
                    {s.slug.split("/").at(-1)}
                  </Text>
                  <Text size="xs" c="dimmed" truncate>
                    {s.displayName || s.account} · #{s.id}
                  </Text>
                </div>
                <CornerDownLeft size={15} />
              </Group>
            </Command.Item>
          ))}
        </Command.List>
        <Group visibleFrom="xs" gap="xs" c="dimmed" fz="xs">
          <Kbd>↑ ↓</Kbd>
          {t("Navigate")} <Kbd>Enter</Kbd>
          {t("Open session")} <Kbd>Esc</Kbd>
          {t("Close")}
        </Group>
      </Command>
    </Modal>
  );
});
export const AttachDialog = memo(function AttachDialog({
  open,
  close,
  profiles,
  scope,
  choose,
}) {
  const { t } = useTranslation();

  const initial =
    profiles.find((p) => p.account === scope.account && p.logged_in) ??
    profiles.find((p) => p.logged_in);
  return (
    <Modal opened={open} onClose={close} title={t("Connect to session")}>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          if (!data.get("account")) return;
          close();
          choose(data.get("account"), Number(data.get("sid")));
        }}
      >
        <Stack>
          <Select
            name="account"
            label={t("Account")}
            defaultValue={initial?.account}
            allowDeselect={false}
            disabled={!initial}
            placeholder={
              initial ? t("Select account") : t("No signed-in accounts")
            }
            data={profiles.map((p) => ({
              label: p.account + (p.username ? " · " + p.username : ""),
              value: p.account,
              disabled: !p.logged_in,
            }))}
            comboboxProps={{ withinPortal: false }}
          />
          <TextInput
            name="sid"
            data-autofocus
            label="Session ID"
            inputMode="numeric"
            required
            pattern="[1-9][0-9]{0,14}"
            placeholder={t("Enter the ID from Kaggle")}
          />
          <Group justify="flex-end">
            <Button onClick={close}>{t("Cancel")}</Button>
            <Button type="submit" variant="filled" disabled={!initial}>
              {t("Connect")}
            </Button>
          </Group>
        </Stack>
      </form>
    </Modal>
  );
});
