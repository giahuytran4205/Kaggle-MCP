import {
  Accordion,
  Collapse,
  RingProgress,
  createTheme,
  Button,
  Tooltip,
  Drawer,
  Menu,
  Modal,
  NavLink,
  SegmentedControl,
  TextInput,
  Switch,
  ActionIcon,
} from "@mantine/core";

import { easing, motionVars, overlay, timing } from "./motion";

export const dashboardTheme = (t, reduced) => {
  const duration = reduced ? { feedback: 0, reveal: 0, layout: 0 } : timing;
  const transition = reduced ? { duration: 0, exitDuration: 0 } : overlay;
  return createTheme({
    defaultRadius: "md",
    fontFamily: "Inter, system-ui, sans-serif",
    fontFamilyMonospace:
      'ui-monospace, "DejaVu Sans Mono", Consolas, monospace',
    headings: { fontWeight: "650" },
    primaryColor: "dark",
    primaryShade: { light: 8, dark: 5 },
    respectReducedMotion: true,
    components: {
      Collapse: Collapse.extend({
        defaultProps: {
          transitionDuration: duration.reveal,
          transitionTimingFunction: easing,
        },
      }),
      Accordion: Accordion.extend({
        defaultProps: { transitionDuration: duration.reveal },
      }),
      RingProgress: RingProgress.extend({
        defaultProps: { transitionDuration: duration.layout },
      }),
      Button: Button.extend({
        defaultProps: { variant: "default", size: "sm", fw: 550 },
      }),
      ActionIcon: ActionIcon.extend({
        defaultProps: { variant: "subtle", color: "gray", size: "md" },
      }),
      Tooltip: Tooltip.extend({
        defaultProps: {
          openDelay: 400,
          withArrow: true,
          transitionProps: { ...transition, duration: duration.feedback },
        },
      }),
      Menu: Menu.extend({
        defaultProps: {
          transitionProps: {
            transition: "pop-top-left",
            ...transition,
            duration: duration.feedback,
          },
        },
      }),
      Modal: Modal.extend({
        defaultProps: {
          zIndex: 300,
          centered: true,
          transitionProps: { transition: "fade-up", ...transition },
          closeButtonProps: { "aria-label": t("Close") },
        },
      }),
      Drawer: Drawer.extend({
        defaultProps: {
          zIndex: 300,
          position: "right",
          size: 540,
          transitionProps: { ...transition, duration: duration.layout },
          closeButtonProps: { "aria-label": t("Close") },
        },
      }),
      NavLink: NavLink.extend({
        defaultProps: { variant: "light" },
        styles: {
          root: { borderRadius: 8 },
          label: { fontSize: 13, fontWeight: 500 },
        },
      }),
      SegmentedControl: SegmentedControl.extend({
        defaultProps: {
          size: "xs",
          transitionDuration: duration.reveal,
          transitionTimingFunction: easing,
        },
      }),
      Switch: Switch.extend({ defaultProps: { withThumbIndicator: false } }),
      TextInput: TextInput.extend({ defaultProps: { size: "sm" } }),
    },
  });
};

// A single contrast scale for dimmed text and light-variant status badges.
export const dashboardColors = (theme) => ({
  variables: motionVars,
  light: {
    "--mantine-color-dimmed": "#696b71",
    "--mantine-color-default-border": "#e2e2e4",
    "--mantine-color-body": "#ffffff",
    "--mantine-color-placeholder": "#727478",
    "--mantine-color-text": "#212125",
    "--mantine-color-orange-light-color": "#ad400c",
    "--mantine-color-teal-light-color": "#087253",
    "--mantine-color-blue-light-color": theme.colors.blue[9],
    "--mantine-color-red-light-color": theme.colors.red[9],
  },
  dark: {
    "--mantine-color-dimmed": "#afb0b5",
    "--mantine-color-placeholder": "#a6aeb9",
    "--mantine-color-text": "#efefef",
    "--mantine-color-body": "#202022",
  },
});
