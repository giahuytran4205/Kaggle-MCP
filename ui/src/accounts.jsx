import { memo, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Badge,
  Button,
  Group,
  Loader,
  Modal,
  Paper,
  Stack,
  Text,
  TextInput,
} from "@mantine/core";
import {
  Check,
  ExternalLink,
  LogIn,
  LogOut,
  RefreshCw,
  Star,
  UserPlus,
} from "lucide-react";
import { IconButton } from "./shared";

export const AccountsDialog = memo(function AccountsDialog({
  opened,
  onClose,
  profiles,
  active,
  editing,
  request,
  refresh,
}) {
  const { t } = useTranslation();
  const [alias, setAlias] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [pending, setPending] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState(null);
  const valid =
    /^[a-z0-9][a-z0-9_-]{0,47}$/i.test(alias) &&
    alias.toLowerCase() !== "accounts";
  const profile = profiles.find(({ account }) => account === editing);
  const savedName = profile?.display_name || "";
  useEffect(() => {
    setDisplayName(savedName);
  }, [editing, opened, savedName]);
  function report(key, failed = false) {
    setFeedback({ key, failed });
  }
  function loginResult(result) {
    if (result.status === "pending") {
      setPending(result);
      setFeedback(null);
      return;
    }
    setPending(null);
    if (result.status === "authenticated") {
      setAlias("");
      report("Signed in successfully.");
      refresh();
    } else if (result.error?.code === "login_cancelled") {
      setFeedback(null);
    } else
      report(
        "Sign-in failed or expired. Check the Kaggle account and try again.",
        true,
      );
  }
  useEffect(() => {
    if (!pending) return;
    let cancelled = false,
      timer;
    async function poll() {
      try {
        const result = await request("accounts", {
          action: "status",
          account: pending.account,
        });
        if (cancelled) return;
        if (result.status !== "pending") {
          loginResult(result);
          return;
        }
      } catch {
        if (!cancelled) report("Unable to check sign-in. Retrying…", true);
      }
      if (!cancelled) timer = setTimeout(poll, 1800);
    }
    timer = setTimeout(poll, 1500);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [pending, request]);

  async function run(action, account, options = {}) {
    setBusy(true);
    setFeedback(null);
    try {
      const result = await request("accounts", {
        action,
        account,
        confirm: action === "logout",
        ...options,
      });
      if (action === "login" || action === "cancel") loginResult(result);
      else {
        setConfirm(null);
        await refresh();
        report(
          action === "logout"
            ? "Signed out on this device."
            : action === "display_name"
              ? "Display name saved."
              : "Default account updated.",
        );
      }
    } catch {
      report(
        "Account action failed. Check the name or connection and try again.",
        true,
      );
    } finally {
      setBusy(false);
    }
  }
  const locked = busy || !!pending || !!confirm;
  return (
    <Modal
      opened={opened}
      onClose={() => {
        setConfirm(null);
        setFeedback(null);
        onClose();
      }}
      title={profile ? t("Edit account") : t("Manage accounts")}
      size="md"
      classNames={{ content: "accounts-dialog" }}
    >
      <Stack gap="sm">
        {profile ? (
          <div className="account-identity">
            <div style={{ minWidth: 0 }}>
              <Text fw={600} size="sm" truncate>
                {profile.display_name || editing}
              </Text>
              <Text size="xs" c="dimmed" truncate>
                {[
                  profile.display_name && editing,
                  profile.username !== editing && profile.username,
                ]
                  .filter(Boolean)
                  .join(" · ") ||
                  t(profile.logged_in ? "Signed in" : "Signed out")}
              </Text>
            </div>
          </div>
        ) : (
          <Text size="sm" c="dimmed">
            {t("The default applies to new MCP calls without an account.")}
          </Text>
        )}
        {!profile &&
          profiles.map(({ account, username, logged_in, display_name }) => (
            <Group
              className="account-list-row"
              key={account}
              wrap="nowrap"
              gap="sm"
            >
              <div style={{ minWidth: 0, flex: 1 }}>
                <Group gap={6}>
                  <Text truncate fw={550} size="sm">
                    {display_name || account}
                  </Text>
                  {active === account && (
                    <Badge
                      className="status-badge"
                      tt="none"
                      size="sm"
                      color="gray"
                      variant="light"
                    >
                      {t("Default")}
                    </Badge>
                  )}
                </Group>
                <Text truncate size="xs" c="dimmed">
                  {logged_in ? username || account : t("Signed out")}
                </Text>
              </div>
              {logged_in ? (
                <Group wrap="nowrap" gap={2}>
                  {active !== account && (
                    <IconButton
                      icon={<Star size={16} />}
                      disabled={locked}
                      label={t("Make default") + " · " + account}
                      onClick={() => run("use", account)}
                    />
                  )}
                  <IconButton
                    icon={<LogOut size={16} />}
                    label={t("Sign out") + " · " + account}
                    disabled={locked}
                    onClick={() => {
                      setFeedback(null);
                      setConfirm(account);
                    }}
                  />
                </Group>
              ) : (
                <Button
                  size="xs"
                  disabled={locked}
                  leftSection={<LogIn size={14} />}
                  onClick={() => run("login", account)}
                >
                  {t("Sign in")}
                </Button>
              )}
            </Group>
          ))}
        {confirm ? (
          <Paper className="account-action" withBorder p="md">
            <Stack gap="sm">
              <Text fw={600} style={{ overflowWrap: "anywhere" }}>
                {t("Sign out")} · {confirm}
              </Text>
              <Text size="sm">
                {t(
                  "Remove this local login for the dashboard and MCP. Kaggle sessions keep running. You will need to sign in again to reconnect.",
                )}
              </Text>
              {confirm === "default" && (
                <Text size="sm" c="orange">
                  {t("This login is shared with the Kaggle CLI.")}
                </Text>
              )}
              <Group justify="end">
                <Button disabled={busy} onClick={() => setConfirm(null)}>
                  {t("Cancel")}
                </Button>
                <Button
                  loading={busy}
                  color="red"
                  variant="filled"
                  onClick={() => run("logout", confirm)}
                >
                  {t("Sign out")}
                </Button>
              </Group>
            </Stack>
          </Paper>
        ) : pending ? (
          <Paper className="account-action" withBorder p="md">
            <Stack gap="sm">
              <Group gap="xs">
                <Loader size={15} />
                <Text size="sm" fw={550} style={{ overflowWrap: "anywhere" }}>
                  {t("Waiting for Kaggle")} · {pending.account}
                </Text>
              </Group>
              <Text size="sm">
                {t(
                  "Complete sign-in in a new tab. This view updates automatically.",
                )}
              </Text>
              <Group justify="end" gap="xs">
                <Button
                  loading={busy}
                  onClick={() => run("cancel", pending.account)}
                >
                  {t("Cancel")}
                </Button>
                <Button
                  component="a"
                  href={pending.authorization_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  variant="filled"
                  rightSection={<ExternalLink size={14} />}
                >
                  {t("Continue to Kaggle")}
                </Button>
              </Group>
            </Stack>
          </Paper>
        ) : profile ? (
          <Stack gap="sm">
            <form
              onSubmit={(event) => {
                event.preventDefault();
                if (!locked && displayName.trim() !== savedName)
                  run("display_name", editing, {
                    display_name: displayName.trim(),
                  });
              }}
            >
              <Stack gap="xs">
                <TextInput
                  label={t("Display name")}
                  description={t(
                    "Shown in the dashboard. Leave blank to use the local account name.",
                  )}
                  placeholder={editing}
                  value={displayName}
                  autoComplete="off"
                  onChange={(event) =>
                    setDisplayName(event.currentTarget.value)
                  }
                  maxLength={64}
                />
                <Group justify="flex-end">
                  <Button
                    type="submit"
                    disabled={locked || displayName.trim() === savedName}
                  >
                    {t("Save name")}
                  </Button>
                </Group>
              </Stack>
            </form>
            <Group className="account-sign-in" justify="space-between" gap="xs">
              <Text size="sm" fw={500}>
                {t(profile.logged_in ? "Signed in" : "Signed out")}
              </Text>
              <Button
                leftSection={
                  profile.logged_in ? (
                    <RefreshCw size={15} />
                  ) : (
                    <LogIn size={15} />
                  )
                }
                disabled={locked}
                onClick={() =>
                  run("login", editing, { force: profile.logged_in })
                }
              >
                {t(profile.logged_in ? "Sign in again" : "Sign in")}
              </Button>
            </Group>
          </Stack>
        ) : (
          <form
            className="account-action"
            onSubmit={(event) => {
              event.preventDefault();
              if (valid && !busy) run("login", alias.toLowerCase());
            }}
          >
            <Group align="end" gap="xs">
              <TextInput
                style={{ flex: "1 1 175px" }}
                autoComplete="off"
                label={t("Local account name")}
                placeholder="research"
                value={alias}
                onChange={(event) => setAlias(event.currentTarget.value)}
                maxLength={48}
                required
              />
              <Button
                disabled={!valid}
                loading={busy}
                type="submit"
                variant="filled"
                leftSection={<UserPlus size={15} />}
              >
                {t("Add account")}
              </Button>
            </Group>
            <Text size="xs" mt={6} c={alias && !valid ? "red" : "dimmed"}>
              {alias.toLowerCase() === "default"
                ? t("This login is shared with the Kaggle CLI.")
                : t(
                    "Start with a letter or digit. Use letters, digits, _ or -. The name accounts is reserved.",
                  )}
            </Text>
          </form>
        )}
        {feedback && (
          <Alert
            role="status"
            color={feedback.failed ? "red" : "teal"}
            icon={feedback.failed ? undefined : <Check size={16} />}
          >
            {t(feedback.key)}
          </Alert>
        )}
      </Stack>
    </Modal>
  );
});
