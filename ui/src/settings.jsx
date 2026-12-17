import { memo } from "react";
import { useTranslation } from "react-i18next";
import {
  Group,
  Modal,
  Radio,
  Stack,
  Switch,
  Text,
  Divider,
} from "@mantine/core";
import { Languages, Moon, Orbit } from "lucide-react";

export function Language() {
  const { i18n, t } = useTranslation();
  return (
    <Group justify="space-between" gap="xs">
      <Group gap={6}>
        <Languages size={16} />
        <Text size="sm" fw={550}>
          {t("Language")}
        </Text>
      </Group>
      <Radio.Group
        className="language-picker"
        name="language"
        value={i18n.language}
        onChange={(value) => i18n.changeLanguage(value)}
        aria-label={t("Language")}
      >
        <div className="language-switch" data-language={i18n.language}>
          {["en", "vi"].map((lang) => (
            <Radio.Card
              key={lang}
              lang={lang}
              value={lang}
              className="language-option"
            >
              {lang === "en" ? "English" : "Tiếng Việt"}
            </Radio.Card>
          ))}
        </div>
      </Radio.Group>
    </Group>
  );
}

export const Settings = memo(function Settings({
  opened,
  onClose,
  dark,
  toggleTheme,
  reduced,
  setReduced,
  systemReduced,
}) {
  const { t } = useTranslation();
  return (
    <Modal title={t("Settings")} opened={opened} onClose={onClose} size="md">
      <Stack gap="sm">
        <Language />
        <Divider />
        <div className="preference-switches">
          <Switch
            className="preference-switch"
            size="md"
            labelPosition="left"
            label={
              <span className="preference-label">
                <Moon size={16} aria-hidden="true" />
                {t("Dark mode")}
              </span>
            }
            checked={dark}
            onChange={toggleTheme}
          />
          <Switch
            className="preference-switch motion-preference"
            size="md"
            labelPosition="left"
            label={
              <span className="preference-label">
                <Orbit size={16} aria-hidden="true" />
                {t("Reduce motion")}
              </span>
            }
            checked={systemReduced || reduced}
            disabled={systemReduced}
            onChange={(event) => setReduced(event.currentTarget.checked)}
          />
        </div>
        {systemReduced && (
          <Text size="xs" c="dimmed">
            {t("Reduced motion is enabled on this device.")}
          </Text>
        )}
      </Stack>
    </Modal>
  );
});
