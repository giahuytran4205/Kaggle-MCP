import "./i18n";
import { MotionConfig } from "motion/react";
import { easing, timing, move } from "./motion";
import { AccountsDialog } from "./accounts";
import { Settings, Language } from "./settings";
import { useTranslation } from "react-i18next";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Alert,
  AppShell,
  Breadcrumbs,
  Button,
  Center,
  Drawer,
  Group,
  Loader,
  MantineProvider,
  Modal,
  Paper,
  Stack,
  Text,
  TextInput,
  UnstyledButton,
} from "@mantine/core";
import {
  useHotkeys,
  useMediaQuery,
  useLocalStorage,
  useReducedMotion,
} from "@mantine/hooks";
import { toast, Toaster } from "sonner";
import { ChevronRight, Moon, Plus, Search, Sun } from "lucide-react";
import { ActivityDetail } from "./activity";
import { api, readPreference, usePoll } from "./client";
import {
  AttachDialog,
  SearchDialog,
  Sidebar,
  SidebarResize,
  SidebarToggle,
  sidebarSize,
} from "./navigation";
import { IconButton } from "./shared";
import { Workspace } from "./workspace";
import { dashboardTheme, dashboardColors } from "./theme";
import "@mantine/core/styles.css";
import "./theme.css";
import "./console.css";
import "./motion.css";

const launchKey =
  location.hash.slice(1) ||
  localStorage.kaggleDashboardKey ||
  sessionStorage.getItem("key") ||
  "";
if (location.hash)
  history.replaceState(null, "", location.pathname + location.search);

function sortProfiles(accounts) {
  return accounts.map((account) => ({
    ...account,
    sessions: [...account.sessions].sort((a, b) => b.id - a.id),
  }));
}

function initialScope(data) {
  const saved = readPreference("lastScope", null);
  if (
    Array.isArray(saved) &&
    (saved[0] === "" ||
      data.accounts.some((account) => account.account === saved[0]))
  ) {
    return { account: saved[0], id: Number(saved[1]) || 0 };
  }
  const profile = data.accounts.find(
    (account) => account.account === data.active_account && account.logged_in,
  );
  const latest = profile?.sessions.reduce(
    (max, session) => Math.max(max, session.id),
    0,
  );
  return { account: latest ? profile.account : "", id: latest ?? 0 };
}

function Root() {
  const { t } = useTranslation();

  const [reduced, setReduced] = useLocalStorage({
    key: "reduceMotion",
    defaultValue: false,
    getInitialValueInEffect: false,
  });
  const systemReduced = useReducedMotion();
  const disableMotion = systemReduced || reduced;
  useEffect(() => {
    document.documentElement.dataset.reduceMotion = String(disableMotion);
  }, [disableMotion]);
  const theme = useMemo(
    () => dashboardTheme(t, disableMotion),
    [t, disableMotion],
  );
  const [key, setKey] = useState(launchKey);
  const [dark, setDark] = useState(localStorage.appearance === "dark");
  const [data, setData] = useState();
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(Boolean(launchKey));
  const request = useCallback(
    (endpoint, args, options) => api(key, endpoint, args, options),
    [key],
  );

  const unlock = useCallback(async (credential) => {
    if (!credential) return;
    setLoading(true);
    setMessage("");
    try {
      const profiles = await api(credential, "accounts");
      localStorage.kaggleDashboardKey = credential;
      setKey(credential);
      setData(profiles);
    } catch (error) {
      setMessage(
        error.status === 403
          ? error.message
          : t("Dashboard unavailable. Please try again."),
      );
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    unlock(launchKey);
  }, [unlock]);

  const appearance = dark ? "dark" : "light";
  useEffect(() => {
    localStorage.appearance = appearance;
  }, [appearance]);
  return (
    <MotionConfig
      reducedMotion={disableMotion ? "always" : "never"}
      transition={disableMotion ? { duration: 0 } : move}
    >
      <MantineProvider
        cssVariablesResolver={dashboardColors}
        theme={theme}
        forceColorScheme={appearance}
      >
        {data ? (
          <Dashboard
            data={data}
            request={request}
            preferences={{ reduced, setReduced, systemReduced }}
            dark={dark}
            toggleTheme={() => setDark((v) => !v)}
          />
        ) : (
          <Center mih="100dvh" p="md">
            {loading ? (
              <Loader aria-label={t("Opening dashboard")} />
            ) : (
              <Paper
                withBorder
                shadow="sm"
                radius="lg"
                p="xl"
                w="100%"
                maw={410}
              >
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    unlock(
                      new FormData(event.currentTarget).get("accessKey").trim(),
                    );
                  }}
                >
                  <Stack>
                    <Text fw={600} size="lg">
                      Kaggle MCP
                    </Text>
                    <Language />
                    <Text size="sm" c="dimmed">
                      {t(
                        "Open from the application menu or enter the local access key.",
                      )}
                    </Text>
                    {message && <Alert color="red">{message}</Alert>}
                    <TextInput
                      type="password"
                      label={t("Access key")}
                      name="accessKey"
                      required
                      autoComplete="off"
                    />
                    <Button type="submit" variant="filled">
                      {t("Open dashboard")}
                    </Button>
                  </Stack>
                </form>
              </Paper>
            )}
          </Center>
        )}
        <Toaster theme={appearance} position="bottom-center" />
      </MantineProvider>
    </MotionConfig>
  );
}

function Dashboard({ data, request, dark, toggleTheme, preferences }) {
  const { t } = useTranslation();

  const message = toast;
  const [confirmation, setConfirmation] = useState(null);
  const modal = { confirm: setConfirmation };
  const lg = useMediaQuery("(min-width: 60em)", undefined, {
    getInitialValueInEffect: false,
  });
  const [dialog, setDialog] = useState(null);
  const [editingAccount, setEditingAccount] = useState(null);
  const [active, setActive] = useState(data.active_account);
  const [profiles, setProfiles] = useState(() => sortProfiles(data.accounts));
  const [scope, setScope] = useState(() => initialScope(data));
  const [rememberedAccount, setRememberedAccount] = useState(
    () => localStorage.sidebarAccount,
  );
  const [railWidth, setRailWidth] = useState(() =>
    Math.max(
      sidebarSize.min,
      Math.min(
        sidebarSize.max,
        Math.round(Number(localStorage.sidebarWidth)) || sidebarSize.initial,
      ),
    ),
  );
  const [resizingRail, setResizingRail] = useState(false);
  useEffect(() => {
    if (!resizingRail) localStorage.sidebarWidth = String(railWidth);
  }, [railWidth, resizingRail]);
  const [tab, setTab] = useState(scope.id ? "overview" : "events");
  const [search, setSearch] = useState(false);
  const [attach, setAttach] = useState(false);
  const [mobileRail, setMobileRail] = useState(false);
  const toggleRef = useRef(null);
  useEffect(() => {
    if (lg) setMobileRail(false);
  }, [lg]);
  const [collapsed, setCollapsed] = useState(
    localStorage.sidebar === "compact",
  );
  const [refreshing, setRefreshing] = useState(false);
  const [detail, setDetail] = useState(null);
  const [shellRunning, setShellRunning] = useState(false);
  const feed = usePoll(
    useCallback(() => request("events"), [request]),
    2400,
  );
  const events = feed.data ?? [];

  const profile = profiles.find((entry) => entry.account === scope.account);
  const selectedProfile =
    profile ??
    profiles.find((entry) => entry.account === rememberedAccount) ??
    profiles.find((entry) => entry.account === active) ??
    profiles[0];
  const session = profile?.sessions.find((entry) => entry.id === scope.id);
  const title = scope.id
    ? (session?.slug.split("/").at(-1) ?? "Session #" + scope.id)
    : profile?.display_name || scope.account || t("All activity");
  const handles = new Set(
    events
      .filter(
        (event) =>
          event.account === scope.account && event.session_id === scope.id,
      )
      .map((event) => event.session)
      .filter(Boolean),
  );
  const scopedEvents = events.filter(
    (event) =>
      (!scope.account || event.account === scope.account) &&
      (!scope.id ||
        event.session_id === scope.id ||
        handles.has(event.session)),
  );

  function choose(account, id) {
    if (account === scope.account && id === scope.id) return;
    const select = () => {
      if (account) {
        setRememberedAccount(account);
        localStorage.sidebarAccount = account;
      }
      setScope({ account, id });
      setTab(id ? "overview" : "events");
      setDetail(null);
      setShellRunning(false);
      localStorage.lastScope = JSON.stringify([account, id]);
    };
    if (shellRunning) {
      modal.confirm({
        title: t("Switch sessions?"),
        content: t("The current Bash terminal will close."),
        okText: t("Switch session"),
        cancelText: t("Stay"),
        onOk: select,
      });
    } else select();
  }

  useHotkeys(
    [
      [
        "mod+B",
        (event) => {
          if (
            event.repeat ||
            event.target.closest('.xterm, [role="dialog"], input, textarea')
          )
            return;
          event.preventDefault();
          toggleRail();
        },
        { preventDefault: false },
      ],
      [
        "mod+K",
        (event) => {
          if (event.repeat || event.target.closest('.xterm, [role="dialog"]'))
            return;
          event.preventDefault();
          setSearch(true);
        },
        { preventDefault: false },
      ],
    ],
    [],
  );
  useEffect(() => {
    document.title = title + " · Kaggle MCP";
  }, [title]);

  function toggleRail() {
    if (!lg) {
      setMobileRail(!mobileRail);
    } else {
      if (
        !collapsed &&
        document.activeElement.closest(".account-group, .sidebar-resize")
      ) {
        toggleRef.current?.focus({ preventScroll: true });
      }
      setCollapsed(!collapsed);
      localStorage.sidebar = collapsed ? "open" : "compact";
    }
  }
  async function refresh() {
    setRefreshing(true);
    try {
      const updated = await request("accounts");
      setProfiles(sortProfiles(updated.accounts));
      setActive(updated.active_account);
    } catch {
      message.error(t("Could not refresh accounts."));
    } finally {
      setRefreshing(false);
    }
  }

  const navigation = {
    request,
    manage: () => {
      setMobileRail(false);
      setEditingAccount(null);
      setDialog("accounts");
    },
    editAccount: (account) => {
      setMobileRail(false);
      setEditingAccount(account);
      setDialog("accounts");
    },
    settings: () => {
      setMobileRail(false);
      setDialog("settings");
    },
    toggle: toggleRail,
    toggleRef,
    connect: () => setAttach(true),
    selectedProfile,
    quotaAccount: selectedProfile?.account,
    profiles,
    scope,
    choose,
    refresh,
    loading: refreshing,
    search: () => {
      setMobileRail(false);
      setSearch(true);
    },
    onSelected: () => setMobileRail(false),
  };
  return (
    <AppShell
      navbar={{
        width: collapsed ? 56 : railWidth,
        breakpoint: "60em",
        collapsed: { mobile: true, desktop: false },
      }}
      transitionDuration={resizingRail ? 0 : timing.layout}
      transitionTimingFunction={easing}
    >
      {lg && (
        <AppShell.Navbar
          className="rail"
          data-resizing={resizingRail}
          style={{ "--rail-width": railWidth + "px" }}
        >
          <Sidebar {...navigation} compact={collapsed} />
          {!collapsed && (
            <SidebarResize
              width={railWidth}
              setWidth={setRailWidth}
              setDragging={setResizingRail}
            />
          )}
        </AppShell.Navbar>
      )}
      <Drawer
        opened={!lg && mobileRail}
        position="left"
        size={280}
        onClose={() => setMobileRail(false)}
        title={t("Navigation")}
        styles={{
          body: { flex: 1, minHeight: 0 },
          content: { display: "flex", flexDirection: "column" },
        }}
      >
        <Sidebar {...navigation} mobile />
      </Drawer>
      <AppShell.Main className="main-layout">
        <Group className="topbar" component="header" gap="xs" wrap="nowrap">
          {!lg && <SidebarToggle expanded={mobileRail} onClick={toggleRail} />}
          <Breadcrumbs
            separator={<ChevronRight size={13} />}
            className="crumb"
            visibleFrom="sm"
          >
            <UnstyledButton c="dimmed" fz="sm" onClick={() => choose("", 0)}>
              {t("Workspace")}
            </UnstyledButton>
            <Text size="sm" fw={550} truncate>
              {profile?.display_name || scope.account || t("All accounts")}
            </Text>
          </Breadcrumbs>
          <Text size="sm" fw={550} truncate hiddenFrom="sm">
            {profile?.display_name || scope.account || "Kaggle MCP"}
          </Text>
          <Group ml="auto" gap={6} wrap="nowrap">
            <Group
              gap={7}
              mr={8}
              visibleFrom="sm"
              role="status"
              className="online-state"
              data-failed={feed.failed}
            >
              {feed.failed ? t("Disconnected") : t("Online")}
            </Group>
            {!lg && (
              <IconButton
                icon={<Search size={17} />}
                label={t("Find session")}
                onClick={() => setSearch(true)}
              />
            )}
            <IconButton
              label={dark ? t("Light mode") : t("Dark mode")}
              icon={
                <span className="theme-icon" key={dark ? "dark" : "light"}>
                  {dark ? <Sun size={17} /> : <Moon size={17} />}
                </span>
              }
              onClick={toggleTheme}
            />
            {!lg && (
              <Button
                size="sm"
                leftSection={<Plus size={15} />}
                onClick={() => setAttach(true)}
              >
                {t("Connect")}
              </Button>
            )}
          </Group>
        </Group>
        {feed.failed && (
          <Alert color="red">
            {t("Could not refresh activity.")}{" "}
            <Button size="compact-sm" onClick={feed.reload}>
              {t("Retry")}
            </Button>
          </Alert>
        )}
        <Workspace
          key={scope.account + ":" + scope.id}
          scope={scope}
          session={session}
          title={title}
          profile={profile}
          events={scopedEvents}
          loading={feed.loading}
          request={request}
          tab={tab}
          setTab={setTab}
          wide={Boolean(lg)}
          open={setDetail}
          modal={modal}
          shellRunning={shellRunning}
          onShell={setShellRunning}
          search={() => setSearch(true)}
        />
      </AppShell.Main>
      <SearchDialog
        open={search}
        close={() => setSearch(false)}
        profiles={profiles}
        choose={choose}
      />
      <Settings
        opened={dialog === "settings"}
        onClose={() => setDialog(null)}
        dark={dark}
        toggleTheme={toggleTheme}
        {...preferences}
      />
      <AccountsDialog
        opened={dialog === "accounts"}
        onClose={() => setDialog(null)}
        profiles={profiles}
        active={active}
        editing={editingAccount}
        refresh={refresh}
        request={request}
      />
      <AttachDialog
        open={attach}
        close={() => setAttach(false)}
        profiles={profiles}
        scope={scope}
        choose={choose}
      />
      <ActivityDetail
        id={detail}
        events={events}
        request={request}
        close={() => setDetail(null)}
        choose={choose}
        scope={scope}
      />

      <Modal
        opened={!!confirmation}
        onClose={() => setConfirmation(null)}
        title={confirmation?.title}
      >
        <Text size="sm">{confirmation?.content}</Text>
        <Group mt="lg" justify="flex-end">
          <Button onClick={() => setConfirmation(null)}>
            {confirmation?.cancelText}
          </Button>
          <Button
            variant="filled"
            color="red"
            onClick={() => {
              setConfirmation(null);
              confirmation?.onOk();
            }}
          >
            {confirmation?.okText}
          </Button>
        </Group>
      </Modal>
    </AppShell>
  );
}
createRoot(document.getElementById("root")).render(<Root />);
